"""Validation workflow: loads translated pairs, runs rules/judges/decide, persists verdicts and resumes."""

import asyncio
import fcntl
import hashlib
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TextIO

from pydantic import ValidationError
from pydantic_ai.models import Model

from src.translation.glossary import GlossarySettings
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.service import RunConflict, TranslationService
from src.validation.decision import decide
from src.validation.judges import JudgePanel
from src.validation.rules import TranslationRuleSettings, check_pair
from src.validation.schema import (
    JudgeVote,
    PairVerdict,
    PersistedRuleFlag,
    ValidationRequest,
    ValidationSettings,
    ValidationSummary,
    VerdictRoute,
    VerdictStatus,
)


class ValidationConflict(Exception):
    """The request conflicts with the run's pinned policy, lock or saved artifacts."""


class RuleChecker(Protocol):
    def __call__(self, pair: TranslatedPair, glossary: Mapping[str, str]) -> Sequence[PersistedRuleFlag]: ...


class JudgeRunner(Protocol):
    def __call__(
        self,
        pair: TranslatedPair,
        glossary: Mapping[str, str],
        warning_flags: Sequence[PersistedRuleFlag],
    ) -> Awaitable[Sequence[JudgeVote]]: ...


RepairPair = Callable[[str, str, str, str], Awaitable[TranslatedPair]]


class ValidationService:
    """Owns validation policy pinning, artifact locking and pair-level evaluation."""

    def __init__(
        self,
        settings: ValidationSettings,
        rule_settings: TranslationRuleSettings,
        glossary: GlossarySettings,
        runs: Path,
        rule_checker: RuleChecker,
        judge_runner: JudgeRunner,
        judge_models_metadata: Mapping[str, Mapping[str, Any]],
        repair_pair: RepairPair | None = None,
    ) -> None:
        self._settings = settings
        self._rule_settings = rule_settings
        self._glossary = glossary
        self._runs = runs
        self._rule_checker = rule_checker
        self._judge_runner = judge_runner
        self._judge_models_metadata = dict(judge_models_metadata)
        self._repair_pair = repair_pair

    async def validate(self, request: ValidationRequest) -> ValidationSummary:
        """Validate selected pairs from a translated batch and resume any saved verdicts."""
        directory = self._runs / request.run_id
        translations_by_key, translation_policy_sha256 = await asyncio.to_thread(
            self._load_translation_inputs, directory
        )
        selected_ids = self._select_pair_ids(request, translations_by_key)
        glossary = self._glossary.load()

        with (directory / "validations.jsonl").open("a+", encoding="utf-8") as artifact:
            try:
                fcntl.flock(artifact, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValidationConflict("Validation is already running for this run") from error

            saved = await asyncio.to_thread(self._read_verdicts, artifact, request.run_id, translations_by_key)
            self._check_policy(directory, glossary, translation_policy_sha256, has_verdicts=bool(saved))

            verdicts: list[PairVerdict] = []
            counts: Counter[VerdictStatus] = Counter()
            for pair_id in selected_ids:
                first_pair = translations_by_key[(pair_id, 1)]
                first_verdict = await self._ensure_verdict(artifact, first_pair, glossary, saved)
                latest_verdict = first_verdict
                verdicts.append(first_verdict)

                if first_verdict.route is VerdictRoute.REPAIR:
                    second_pair = await self._resolve_attempt_two(request, pair_id, first_verdict, translations_by_key)
                    if second_pair is not None:
                        second_verdict = await self._ensure_verdict(artifact, second_pair, glossary, saved)
                        verdicts.append(second_verdict)
                        latest_verdict = second_verdict

                counts[latest_verdict.status] += 1

        return ValidationSummary(
            run_id=request.run_id,
            batch_id=request.batch_id,
            total_pairs=len(selected_ids),
            counts_by_status=dict(counts),
            verdicts=verdicts,
        )

    @staticmethod
    def _load_translation_inputs(directory: Path) -> tuple[dict[tuple[str, int], TranslatedPair], str]:
        policy_path = directory / "translation-policy.json"
        artifact_path = directory / "translations.jsonl"
        if not policy_path.is_file() or not artifact_path.is_file():
            raise ValidationConflict("Missing translation artifact or policy for this run")
        policy_bytes = policy_path.read_bytes()
        try:
            json.loads(policy_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValidationConflict("Invalid translation policy artifact") from error
        policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()

        translations: dict[tuple[str, int], TranslatedPair] = {}
        try:
            content = artifact_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ValidationConflict("Invalid translation artifact encoding") from error
        for line in content.splitlines(keepends=True):
            if not line.endswith("\n"):
                raise ValidationConflict("Invalid translation artifact. Check the run before validating.")
            try:
                pair = TranslatedPair.model_validate_json(line)
            except ValidationError as error:
                raise ValidationConflict("Invalid translation artifact line") from error
            key = (pair.pair_id, pair.attempt)
            if key in translations:
                raise ValidationConflict("Duplicate translation entry in artifact")
            translations[key] = pair
        return translations, policy_sha256

    @staticmethod
    def _select_pair_ids(
        request: ValidationRequest, translations_by_key: Mapping[tuple[str, int], TranslatedPair]
    ) -> list[str]:
        batch_pair_ids = list(
            dict.fromkeys(
                pair.pair_id
                for pair in translations_by_key.values()
                if pair.batch_id == request.batch_id and pair.attempt == 1
            )
        )
        if not batch_pair_ids:
            raise ValueError(f"No translated pairs found for batch {request.batch_id}")
        if request.pair_ids is None:
            return batch_pair_ids
        batch_set = set(batch_pair_ids)
        if missing := [pair_id for pair_id in request.pair_ids if pair_id not in batch_set]:
            raise ValueError(f"Unknown pair ID in batch {request.batch_id}: {missing[0]}")
        return list(request.pair_ids)

    @staticmethod
    def _read_verdicts(
        artifact: TextIO,
        run_id: str,
        translations_by_key: Mapping[tuple[str, int], TranslatedPair],
    ) -> dict[tuple[str, int], PairVerdict]:
        artifact.seek(0)
        saved: dict[tuple[str, int], PairVerdict] = {}
        translation_fields = set(TranslatedPair.model_fields)
        for line in artifact:
            if not line.endswith("\n"):
                raise ValidationConflict("Invalid validation artifact. Check the run before resuming.")
            try:
                verdict = PairVerdict.model_validate_json(line)
            except ValidationError as error:
                raise ValidationConflict("Invalid validation artifact line") from error
            key = (verdict.pair_id, verdict.attempt)
            if verdict.run_id != run_id or key in saved:
                raise ValidationConflict("Invalid validation artifact. Check the run before resuming.")
            current_pair = translations_by_key.get(key)
            if current_pair is not None and verdict.model_dump(include=translation_fields) != current_pair.model_dump():
                raise ValidationConflict(
                    f"Translation changed for saved verdict {verdict.pair_id} attempt {verdict.attempt}"
                )
            saved[key] = verdict
        return saved

    def _check_policy(
        self,
        directory: Path,
        glossary: Mapping[str, str],
        translation_policy_sha256: str,
        *,
        has_verdicts: bool,
    ) -> None:
        policy = {
            "policy_version": self._settings.policy_version,
            "translation_policy_sha256": translation_policy_sha256,
            "judge_roles": list(self._settings.judge_roles),
            "judge_models_metadata": self._judge_models_metadata,
            "judge_prompt": self._settings.judge_prompt,
            "min_pass_votes": self._settings.min_pass_votes,
            "images_root": str(self._settings.images_root) if self._settings.images_root is not None else None,
            "rules_sha256": hashlib.sha256(
                json.dumps(
                    {
                        "english_words": sorted(self._rule_settings.english_words),
                        "min_english_words": self._rule_settings.min_english_words,
                        "diagnosis_question_types": sorted(self._rule_settings.diagnosis_question_types),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest(),
            "glossary_version": self._glossary.version,
            "glossary_sha256": hashlib.sha256(json.dumps(sorted(glossary.items())).encode()).hexdigest(),
        }
        path = directory / "validation-policy.json"
        if not path.exists():
            if has_verdicts:
                raise ValidationConflict("Missing policy for existing verdicts. Start a new run.")
            path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
            return
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValidationConflict("Invalid validation policy artifact") from error
        if existing != policy:
            raise ValidationConflict("Validation policy changed. Start a new run.")

    async def _ensure_verdict(
        self,
        artifact: TextIO,
        pair: TranslatedPair,
        glossary: Mapping[str, str],
        saved: dict[tuple[str, int], PairVerdict],
    ) -> PairVerdict:
        key = (pair.pair_id, pair.attempt)
        if existing := saved.get(key):
            return existing

        rule_flags = [
            PersistedRuleFlag.from_rule_flag(flag) if not isinstance(flag, PersistedRuleFlag) else flag
            for flag in self._rule_checker(pair, glossary)
        ]
        has_blocking = any(flag.severity == "blocking" for flag in rule_flags)
        if has_blocking:
            judges_skipped = True
            judge_votes: list[JudgeVote] = []
        else:
            judges_skipped = False
            warning_flags = [flag for flag in rule_flags if flag.severity == "warning"]
            judge_votes = list(await self._judge_runner(pair, glossary, warning_flags))

        outcome = decide(
            pair.attempt,
            rule_flags,
            judge_votes,
            expected_judges=len(self._settings.judge_roles),
            min_pass_votes=self._settings.min_pass_votes,
        )
        verdict = PairVerdict(
            **pair.model_dump(),
            policy_version=self._settings.policy_version,
            rule_flags=rule_flags,
            judges_skipped=judges_skipped,
            judge_votes=judge_votes,
            route=outcome.route,
            status=outcome.status,
            validation_feedback=outcome.feedback,
        )
        artifact.write(verdict.model_dump_json(exclude_none=True) + "\n")
        artifact.flush()
        saved[key] = verdict
        return verdict

    async def _resolve_attempt_two(
        self,
        request: ValidationRequest,
        pair_id: str,
        first_verdict: PairVerdict,
        translations_by_key: dict[tuple[str, int], TranslatedPair],
    ) -> TranslatedPair | None:
        if existing := translations_by_key.get((pair_id, 2)):
            return existing
        if not request.auto_repair or self._repair_pair is None or first_verdict.validation_feedback is None:
            return None
        repaired = await self._repair_pair(
            request.run_id,
            request.batch_id,
            pair_id,
            first_verdict.validation_feedback,
        )
        translations_by_key[(pair_id, 2)] = repaired
        return repaired


def build_validation_service(
    settings: ValidationSettings,
    rule_settings: TranslationRuleSettings,
    glossary: GlossarySettings,
    models: Mapping[str, Model],
    runs: Path,
    *,
    translation_service: TranslationService | None = None,
) -> ValidationService | None:
    """Build a wired ValidationService when all configured judge roles exist in `models`."""
    judge_models = {role: models[role] for role in settings.judge_roles if role in models}
    if len(judge_models) != len(settings.judge_roles):
        return None
    translation_model = models.get("translation")
    if not settings.allow_same_model_as_translation and translation_model is not None:
        translation_key = (translation_model.system, translation_model.model_name)
        for role, judge_model in judge_models.items():
            if (judge_model.system, judge_model.model_name) == translation_key:
                raise ValueError(f"Judge role '{role}' cannot use the same model as translation")

    judge_metadata = {
        role: {
            "model": judge_model.model_name,
            "provider": judge_model.system,
            "settings_sha256": hashlib.sha256(json.dumps(judge_model.settings, sort_keys=True).encode()).hexdigest(),
        }
        for role, judge_model in judge_models.items()
    }
    panel = JudgePanel(judge_models, settings.judge_prompt)

    def check_rules(pair: TranslatedPair, loaded_glossary: Mapping[str, str]) -> list[PersistedRuleFlag]:
        return [
            PersistedRuleFlag.from_rule_flag(flag)
            for flag in check_pair(pair, rule_settings, loaded_glossary, images_root=settings.images_root)
        ]

    async def run_judges(
        pair: TranslatedPair,
        loaded_glossary: Mapping[str, str],
        warning_flags: Sequence[PersistedRuleFlag],
    ) -> list[JudgeVote]:
        return await panel.evaluate(pair, glossary=loaded_glossary, warning_flags=warning_flags)

    repair_pair: RepairPair | None = None
    if translation_service is not None:

        async def _repair(run_id: str, batch_id: str, pair_id: str, repair_feedback: str) -> TranslatedPair:
            request = TranslationRequest(
                run_id=run_id,
                batch_id=batch_id,
                pair_ids=[pair_id],
                repair_feedback=repair_feedback,
            )
            try:
                return (await translation_service.translate(request))[0]
            except RunConflict as error:
                raise ValidationConflict(str(error)) from error

        repair_pair = _repair

    return ValidationService(
        settings=settings,
        rule_settings=rule_settings,
        glossary=glossary,
        runs=runs,
        rule_checker=check_rules,
        judge_runner=run_judges,
        judge_models_metadata=judge_metadata,
        repair_pair=repair_pair,
    )
