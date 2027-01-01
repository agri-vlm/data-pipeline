"""Validate a translated batch and request at most one repair per pair."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping
from typing import TextIO

from pydantic_ai.models import Model

from src.inference.wave import run_wave
from src.runs.policy import describe_rules, hash_json
from src.runs.store import RunStore
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.service import TranslationService
from src.validation.decision import decide
from src.validation.judges import JudgePanel
from src.validation.rules import TranslationRuleSettings, check_pair
from src.validation.schema import (
    PairVerdict,
    PersistedRuleFlag,
    ValidationRequest,
    ValidationSettings,
    ValidationSummary,
    VerdictRoute,
    VerdictStatus,
)


class ValidationService:
    """Apply rules and judge votes to each translation and its optional repair."""

    def __init__(
        self,
        settings: ValidationSettings,
        rule_settings: TranslationRuleSettings,
        runs: RunStore,
        judges: JudgePanel,
        translator: TranslationService | None = None,
        *,
        together: bool = False,
    ) -> None:
        self._settings = settings
        self._rule_settings = rule_settings
        self._runs = runs
        self._judges = judges
        self._translator = translator
        self._together = together

    @classmethod
    def build(
        cls,
        settings: ValidationSettings,
        rule_settings: TranslationRuleSettings,
        models: Mapping[str, Model],
        runs: RunStore,
        translator: TranslationService | None = None,
        *,
        together: bool = False,
    ) -> ValidationService | None:
        """Enable validation only when all judge roles have compatible models."""
        judge_models = {role: models[role] for role in settings.judge_roles if role in models}
        translation_model = models.get("translation")
        if not settings.allow_same_model_as_translation and translation_model is not None:
            translation_key = (translation_model.system, translation_model.model_name)
            for role, judge_model in judge_models.items():
                if (judge_model.system, judge_model.model_name) == translation_key:
                    raise ValueError(f"Judge role '{role}' cannot use the same model as translation")
        if len(judge_models) != len(settings.judge_roles):
            return None

        panel = JudgePanel(judge_models, settings.judge_prompt)
        return cls(settings, rule_settings, runs, panel, translator, together=together)

    async def validate(self, request: ValidationRequest) -> ValidationSummary:
        """Resume saved verdicts and count each pair by its latest attempt."""
        run_id = request.run_id
        glossary = self._runs.glossary.load()
        with self._runs.open_artifact(run_id, "validation") as artifact:
            # The validation lock comes first so a second validation never touches the translation lock of a repair.
            translations, policy_hash = await asyncio.to_thread(self._runs.load_translations, run_id)
            selected_ids = self._select_pair_ids(request, translations)
            saved = await asyncio.to_thread(self._runs.read_verdicts, artifact, run_id, translations)
            policy = {
                "policy_version": self._settings.policy_version,
                "translation_policy_sha256": policy_hash,
                "judge_roles": list(self._settings.judge_roles),
                "judge_models_metadata": self._judges.metadata,
                "judge_prompt": self._settings.judge_prompt,
                "min_pass_votes": self._settings.min_pass_votes,
                "images_root": str(self._settings.images_root) if self._settings.images_root is not None else None,
                "rules_sha256": hash_json(describe_rules(self._rule_settings)),
            }
            self._runs.pin_policy(run_id, "validation", policy, glossary, has_rows=bool(saved))

            first = await self._judge_wave(
                artifact, [(pair_id, translations[(pair_id, 1)]) for pair_id in selected_ids], 1, saved, glossary
            )
            await self._send_repairs(request, selected_ids, first, translations)
            second_ids = [
                pair_id
                for pair_id in selected_ids
                if first[pair_id].route is VerdictRoute.REPAIR and (pair_id, 2) in translations
            ]
            second = await self._judge_wave(
                artifact, [(pair_id, translations[(pair_id, 2)]) for pair_id in second_ids], 2, saved, glossary
            )

            verdicts = []
            counts: Counter[VerdictStatus] = Counter()
            for pair_id in selected_ids:
                verdicts.append(first[pair_id])
                latest = first[pair_id]
                if pair_id in second:
                    verdicts.append(second[pair_id])
                    latest = second[pair_id]
                counts[latest.status] += 1

        return ValidationSummary(
            run_id=run_id,
            batch_id=request.batch_id,
            total_pairs=len(selected_ids),
            counts_by_status=dict(counts),
            verdicts=verdicts,
        )

    async def _judge_wave(
        self,
        artifact: TextIO,
        pairs: list[tuple[str, TranslatedPair]],
        attempt: int,
        saved: Mapping[tuple[str, int], PairVerdict],
        glossary: Mapping[str, str],
    ) -> dict[str, PairVerdict]:
        """Judge one attempt of every pair, appending each verdict when it is ready."""
        verdicts: dict[str, PairVerdict] = {}

        async def evaluate(pair_id: str, pair: TranslatedPair) -> None:
            verdict = saved.get((pair_id, attempt))
            if verdict is None:
                verdict = await self._evaluate(pair, glossary)
                self._runs.append(artifact, verdict)
            verdicts[pair_id] = verdict

        await run_wave([evaluate(pair_id, pair) for pair_id, pair in pairs], together=self._together)
        return verdicts

    async def _send_repairs(
        self,
        request: ValidationRequest,
        selected_ids: list[str],
        first: Mapping[str, PairVerdict],
        translations: dict[tuple[str, int], TranslatedPair],
    ) -> None:
        """Send one repair wave for the pairs whose first verdict routes to repair."""
        if not (request.auto_repair and self._translator):
            return
        repairs = [
            TranslationRequest(
                run_id=request.run_id,
                batch_id=request.batch_id,
                pair_ids=[pair_id],
                repair_feedback=first[pair_id].validation_feedback,
            )
            for pair_id in selected_ids
            if first[pair_id].route is VerdictRoute.REPAIR
            and first[pair_id].validation_feedback
            and (pair_id, 2) not in translations
        ]
        if not repairs:
            return
        for pair in await self._translator.repair(repairs):
            translations[(pair.pair_id, pair.attempt)] = pair

    @staticmethod
    def _select_pair_ids(
        request: ValidationRequest, translations: Mapping[tuple[str, int], TranslatedPair]
    ) -> list[str]:
        batch_pair_ids = [
            pair.pair_id for pair in translations.values() if pair.batch_id == request.batch_id and pair.attempt == 1
        ]
        if not batch_pair_ids:
            raise ValueError(f"No translated pairs found for batch {request.batch_id}")
        if request.pair_ids is None:
            return batch_pair_ids
        batch_set = set(batch_pair_ids)
        for pair_id in request.pair_ids:
            if pair_id not in batch_set:
                raise ValueError(f"Unknown pair ID in batch {request.batch_id}: {pair_id}")
        return request.pair_ids

    async def _evaluate(self, pair: TranslatedPair, glossary: Mapping[str, str]) -> PairVerdict:
        flags = check_pair(pair, self._rule_settings, glossary, images_root=self._settings.images_root)
        rule_flags = [PersistedRuleFlag.model_validate(flag, from_attributes=True) for flag in flags]
        judges_skipped = any(flag.severity == "blocking" for flag in rule_flags)
        judge_votes = [] if judges_skipped else await self._judges.evaluate(pair, glossary, rule_flags)

        outcome = decide(
            pair.attempt,
            rule_flags,
            judge_votes,
            expected_judges=len(self._settings.judge_roles),
            min_pass_votes=self._settings.min_pass_votes,
        )
        return PairVerdict(
            **pair.model_dump(),
            policy_version=self._settings.policy_version,
            rule_flags=rule_flags,
            judges_skipped=judges_skipped,
            judge_votes=judge_votes,
            route=outcome.route,
            status=outcome.status,
            validation_feedback=outcome.feedback,
        )
