"""Prompt versioning, separated calibration metrics and live production activation."""

import difflib
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import SecretStr

from src.app_config import PipelineConfig, load_pipeline_config
from src.calibration.run_directory import RunDirectory
from src.pipeline.runtime import PipelineRuntime, PipelineRuntimes
from src.prompts.resolve import resolve_active_config
from src.prompts.schema import (
    ActivateProductionInput,
    ActivatePromptsInput,
    CreatePromptInput,
    DiffLine,
    JudgeMetric,
    LockedPolicySummary,
    PlantedMetric,
    ProductionPolicyStatus,
    PromptDiffResponse,
    PromptFamily,
    PromptKind,
    PromptRunMetric,
    PromptsOverview,
    PromptVersionDetail,
    PromptVersionSummary,
    RateSummary,
    RunPromptLinks,
    RunPromptRef,
    TranslationEvaluationMetric,
    TranslationRefineMetric,
    ValidationEvaluationMetric,
    ValidationRefineMetric,
)
from src.prompts.store import PromptRegistry, PromptStore, SavedPromptState, SavedPromptVersion, hash_prompt
from src.reviews.service import ReviewService
from src.runs.checkpoints import Checkpoints
from src.runs.policy import hash_json
from src.runs.schema import RunSummary
from src.settings.service import SettingsService

OTHER_KIND: dict[PromptKind, PromptKind] = {"translation": "validation", "validation": "translation"}
PROMPT_FIELD: dict[PromptKind, str] = {"translation": "prompt", "validation": "judge_prompt"}
FAMILIES: tuple[PromptKind, PromptKind] = ("translation", "validation")


class PromptNotFound(Exception):
    """A request the API refuses with 404."""


class DuplicatePrompt(Exception):
    """A create refused with 409 because the exact prompt is already registered."""


class PromptConflict(Exception):
    """A switch refused with 409 because runs are active or a policy is ineligible."""


class InvalidPromptActivation(Exception):
    """A switch refused with 422 because a precondition is missing."""


class PromptsService:
    """Own the prompt registry, separated metrics attribution and live runtime switches."""

    def __init__(
        self,
        yaml_config: PipelineConfig,
        prompt_store: PromptStore,
        settings: SettingsService,
        runtimes: PipelineRuntimes,
        checkpoints: Checkpoints,
        api_keys: Mapping[str, SecretStr | None],
        reviews: ReviewService | None = None,
    ) -> None:
        self._yaml_config = yaml_config
        self._store = prompt_store
        self._settings = settings
        self._runtimes = runtimes
        self._checkpoints = checkpoints
        self._api_keys = api_keys
        self._reviews = reviews
        self._calibration_root = yaml_config.app.data_dir / "calibration"

    # ---------- discovery ----------

    def sync(self) -> None:
        """Discover every prompt on disk and write registry.json only when new prompts appear."""
        with self._store.lock():
            self._discover()

    def _discover(self) -> tuple[PromptRegistry, list[LockedPolicySummary]]:
        """Scan every prompt source in deterministic order. Caller holds the store lock."""
        registry = self._store.load_registry()
        dirty = False
        for summary in self._checkpoints.list_summaries_readonly():
            for kind in FAMILIES:
                if content := self._read_run_policy(summary, kind):
                    _, changed = registry.register(kind, content, "run")
                    dirty |= changed
        for _, state, run_dir in self._calibration_states():
            for content, kind in self._state_prompts(run_dir, state):
                _, changed = registry.register(kind, content, "calibration")
                dirty |= changed
        locked_entries: list[tuple[LockedPolicySummary, list[tuple[str, PromptKind]]]] = []
        for run_dir in self._calibration_run_dirs():
            locked_path = run_dir / "locked.yaml"
            if not locked_path.is_file():
                continue
            summary, prompts = self._locked_policy(run_dir, locked_path)
            locked_entries.append((summary, prompts))
            for content, kind in prompts:
                _, changed = registry.register(kind, content, "locked")
                dirty |= changed
        for kind in FAMILIES:
            if content := self._config_prompt(self._yaml_config, kind):
                _, changed = registry.register(kind, content, "yaml")
                dirty |= changed
        current = getattr(self._runtimes, "current", None)
        if current is not None and current.active_locked_run_id is None:
            for kind in FAMILIES:
                content = self._config_prompt(current.config, kind)
                if content and content != self._config_prompt(self._yaml_config, kind):
                    _, changed = registry.register(kind, content, "console")
                    dirty |= changed
        if dirty:
            self._store.save_registry(registry)
        return registry, [
            self._attach_locked_versions(summary, prompts, registry) for summary, prompts in locked_entries
        ]

    def _calibration_run_dirs(self) -> list[Path]:
        if not self._calibration_root.is_dir():
            return []
        return sorted(path for path in self._calibration_root.glob("*/") if path.is_dir())

    def _calibration_states(self) -> Iterator[tuple[str, dict[str, Any], Path]]:
        for run_dir in self._calibration_run_dirs():
            try:
                state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(state, dict):
                yield run_dir.name, state, run_dir

    def _state_prompts(self, run_dir: Path, state: dict[str, Any]) -> Iterator[tuple[str, PromptKind]]:
        for number, round_ in enumerate(state.get("rounds") or [], start=1):
            if not isinstance(round_, dict):
                continue
            prompts = self._round_prompts(run_dir, number, round_)
            for kind in FAMILIES:
                if prompts[kind]:
                    yield prompts[kind], kind
        for kind in FAMILIES:
            content = state.get(f"grid_{kind}_prompt")
            if isinstance(content, str) and content.strip():
                yield content, kind

    def _round_prompts(self, run_dir: Path, number: int, round_: dict[str, Any]) -> dict[PromptKind, str | None]:
        """Round prompts: recorded fields, then refine policy files, then YAML only if prompts_sha256 matches."""
        prompts: dict[PromptKind, str | None] = {
            "translation": round_.get("translation_prompt"),
            "validation": round_.get("validation_prompt"),
        }
        if all(prompts.values()):
            return prompts
        policy_dir = run_dir / "runs" / "refine" / f"round{number}"
        for kind in FAMILIES:
            if not prompts[kind]:
                prompts[kind] = self._read_policy_field(policy_dir / f"{kind}-policy.json", PROMPT_FIELD[kind])
        if all(prompts.values()):
            return prompts
        candidates = {kind: prompts[kind] or self._config_prompt(self._yaml_config, kind) for kind in FAMILIES}
        expected_sha = round_.get("prompts_sha256")
        if expected_sha is None or (
            candidates["translation"] is not None
            and candidates["validation"] is not None
            and hash_json([candidates["translation"], candidates["validation"]]) == expected_sha
        ):
            return candidates
        return prompts

    def _round_models(self, run_dir: Path, number: int, round_: dict[str, Any]) -> dict[str, Any]:
        models = dict(round_.get("models") or {})
        if not models.get("translator"):
            policy = self._read_policy(run_dir / "runs" / "refine" / f"round{number}" / "translation-policy.json")
            if policy:
                models["translator"] = policy.get("model")
        return models

    def _locked_policy(self, run_dir: Path, path: Path) -> tuple[LockedPolicySummary, list[tuple[str, PromptKind]]]:
        """Verify one locked.yaml and collect its prompts without raising."""
        try:
            locked_config = load_pipeline_config(path)
        except (OSError, ValueError, yaml.YAMLError) as error:
            return (
                LockedPolicySummary(
                    calibration_run_id=run_dir.name,
                    eligible=False,
                    ineligible_reason=f"The locked config is unreadable: {error}",
                ),
                [],
            )
        policy, reason = RunDirectory.verify_active_policy(locked_config, path, data_dir=self._yaml_config.app.data_dir)
        prompts = [(content, kind) for kind in FAMILIES if (content := self._config_prompt(locked_config, kind))]
        final_metrics = None
        try:
            state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        final = state.get("final") if isinstance(state, dict) else None
        if isinstance(final, dict):
            final_metrics = {key: value for key, value in final.items() if key != "config_sha256"}
        return (
            LockedPolicySummary(
                calibration_run_id=run_dir.name,
                policy_version=locked_config.translation.policy_version if locked_config.translation else None,
                eligible=policy is not None,
                ineligible_reason=reason,
                final_metrics=final_metrics,
            ),
            prompts,
        )

    @staticmethod
    def _attach_locked_versions(
        summary: LockedPolicySummary, prompts: list[tuple[str, PromptKind]], registry: PromptRegistry
    ) -> LockedPolicySummary:
        versions = {kind: registry.find(kind, hash_prompt(content)) for content, kind in prompts}
        translation = versions.get("translation")
        validation = versions.get("validation")
        return summary.model_copy(
            update={
                "translation_version": translation.version if translation else None,
                "validation_version": validation.version if validation else None,
            }
        )

    # ---------- reads ----------

    def overview(self) -> PromptsOverview:
        with self._store.lock():
            registry, locked_summaries = self._discover()
        runtime = self._runtimes.current
        families = {}
        for kind in FAMILIES:
            versions = [self._version_summary(version, kind) for version in registry.versions(kind)]
            active = next((version.version for version in versions if version.is_active), None)
            families[kind] = PromptFamily(active_version=active, versions=versions)
        return PromptsOverview(
            translation=families["translation"],
            validation=families["validation"],
            production=ProductionPolicyStatus(
                active=runtime.active_policy is not None,
                policy_version=runtime.active_policy_version,
                calibration_run_id=runtime.active_locked_run_id,
                ineligible_reason=runtime.production_fallback_reason,
            ),
            locked_policies=locked_summaries,
        )

    def version_detail(self, kind: PromptKind, number: int) -> PromptVersionDetail:
        with self._store.lock():
            registry, _ = self._discover()
        prompt = registry.find_version(kind, number)
        if prompt is None:
            raise PromptNotFound(f"{kind} v{number} does not exist")
        other = OTHER_KIND[kind]
        translation_refines: list[TranslationRefineMetric] = []
        validation_refines: list[ValidationRefineMetric] = []
        translation_evaluations: list[TranslationEvaluationMetric] = []
        validation_evaluations: list[ValidationEvaluationMetric] = []
        for run_id, state, run_dir in self._calibration_states():
            for round_number, round_ in enumerate(state.get("rounds") or [], start=1):
                if not isinstance(round_, dict) or not isinstance(round_.get("result"), dict):
                    continue
                prompts = self._round_prompts(run_dir, round_number, round_)
                if not prompts[kind] or hash_prompt(prompts[kind]) != prompt.sha256:
                    continue
                result = round_["result"]
                paired = self._version_of(registry, other, prompts[other])
                models = self._round_models(run_dir, round_number, round_)
                if kind == "translation":
                    translation_refines.append(
                        TranslationRefineMetric(
                            run_id=run_id,
                            round=round_number,
                            error_rate=RateSummary.from_mapping(result.get("errors")),
                            reason=result.get("reason"),
                            pairs=len(round_.get("pair_ids") or []),
                            translator_model=models.get("translator"),
                            paired_validation_version=paired,
                            passed=bool(result.get("passed")),
                        )
                    )
                else:
                    validation_refines.append(
                        ValidationRefineMetric(
                            run_id=run_id,
                            round=round_number,
                            kappa=result.get("kappa"),
                            raw_agreement=result.get("raw_agreement"),
                            items=result.get("items"),
                            excluded_items=result.get("excluded_items"),
                            planted_caught=RateSummary.from_mapping(result.get("planted_caught")),
                            judge_models=list(models.get("judges") or []),
                            paired_translation_version=paired,
                            passed=bool(result.get("passed")),
                        )
                    )
            if kind == "translation":
                translation_evaluations.extend(
                    self._translation_evaluations(registry, run_id, state, run_dir, prompt.sha256)
                )
            else:
                validation_evaluations.extend(
                    self._validation_evaluations(registry, run_id, state, run_dir, prompt.sha256)
                )
        return PromptVersionDetail(
            **self._version_summary(prompt, kind).model_dump(),
            content=prompt.content,
            translation_refine_metrics=translation_refines,
            translation_evaluation_metrics=translation_evaluations,
            validation_refine_metrics=validation_refines,
            validation_evaluation_metrics=validation_evaluations,
            runs=self._run_metrics(registry, kind, prompt.sha256),
        )

    def _translation_evaluations(
        self, registry: PromptRegistry, run_id: str, state: dict[str, Any], run_dir: Path, sha256: str
    ) -> list[TranslationEvaluationMetric]:
        if self._grid_prompt_sha(state, "translation") != sha256:
            return []
        paired = self._version_of_sha(registry, "validation", self._grid_prompt_sha(state, "validation"))
        policy_version = self._locked_policy_version(run_dir, state)
        return [
            TranslationEvaluationMetric(
                run_id=run_id,
                phase=phase,
                name=str(row.get("name", "")),
                combination=row.get("combination"),
                is_baseline=bool(row.get("is_baseline")),
                rejection=row.get("rejection"),
                translation_errors=RateSummary.from_mapping(row.get("translation_errors")),
                repair_success=RateSummary.from_mapping(row.get("repair_success")),
                missed_errors=RateSummary.from_mapping(row.get("missed_errors")),
                human=RateSummary.from_mapping(row.get("human")),
                cost_per_pair=row.get("cost_per_pair"),
                latency_per_pair=row.get("latency_per_pair"),
                paired_validation_version=paired,
                policy_version=policy_version,
            )
            for phase, section in self._evaluation_sections(state)
            for row in section.get("rows") or []
            if isinstance(row, dict)
        ]

    def _validation_evaluations(
        self, registry: PromptRegistry, run_id: str, state: dict[str, Any], run_dir: Path, sha256: str
    ) -> list[ValidationEvaluationMetric]:
        if self._grid_prompt_sha(state, "validation") != sha256:
            return []
        paired = self._version_of_sha(registry, "translation", self._grid_prompt_sha(state, "translation"))
        policy_version = self._locked_policy_version(run_dir, state)
        metrics: list[ValidationEvaluationMetric] = []
        for phase, section in self._evaluation_sections(state):
            judges = (
                [
                    JudgeMetric(
                        judge=str(judge.get("judge", "")),
                        recall=RateSummary.from_mapping(judge.get("recall")),
                        precision=RateSummary.from_mapping(judge.get("precision")),
                    )
                    for judge in section.get("judges") or []
                    if isinstance(judge, dict)
                ]
                if phase == "grid"
                else []
            )
            planted = (
                [
                    PlantedMetric(
                        judge=str(entry.get("judge", "")),
                        kind=str(entry.get("kind", "")),
                        recall=RateSummary.from_mapping(entry.get("recall")),
                    )
                    for entry in section.get("planted") or []
                    if isinstance(entry, dict)
                ]
                if phase == "grid"
                else []
            )
            for row in section.get("rows") or []:
                if not isinstance(row, dict):
                    continue
                metrics.append(
                    ValidationEvaluationMetric(
                        run_id=run_id,
                        phase=phase,
                        name=str(row.get("name", "")),
                        combination=row.get("combination"),
                        is_baseline=bool(row.get("is_baseline")),
                        rejection=row.get("rejection"),
                        recall=RateSummary.from_mapping(row.get("recall")),
                        recall_bound=row.get("recall_bound"),
                        precision=RateSummary.from_mapping(row.get("precision")),
                        missed_errors=RateSummary.from_mapping(row.get("missed_errors")),
                        missed_bound=row.get("missed_bound"),
                        human=RateSummary.from_mapping(row.get("human")),
                        judges=judges,
                        planted=planted,
                        paired_translation_version=paired,
                        policy_version=policy_version,
                    )
                )
        return metrics

    @staticmethod
    def _evaluation_sections(state: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
        for phase in ("grid", "final"):
            section = state.get(phase)
            if isinstance(section, dict) and isinstance(section.get("rows"), list):
                yield phase, section

    @staticmethod
    def _grid_prompt_sha(state: dict[str, Any], kind: PromptKind) -> str | None:
        sha = state.get(f"grid_{kind}_prompt_sha256")
        if isinstance(sha, str) and sha:
            return sha
        content = state.get(f"grid_{kind}_prompt")
        return hash_prompt(content) if isinstance(content, str) and content.strip() else None

    def _run_metrics(self, registry: PromptRegistry, kind: PromptKind, sha256: str) -> list[PromptRunMetric]:
        """Every API run that used this prompt version, newest first."""
        summaries = list(reversed(self._checkpoints.list_summaries_readonly()))
        if self._reviews:
            self._reviews.apply_counts(summaries)
        other = OTHER_KIND[kind]
        runs = []
        for summary in summaries:
            content = self._read_run_policy(summary, kind)
            if content is None or hash_prompt(content) != sha256:
                continue
            policy = self._read_policy(self._run_policy_path(summary, kind))
            runs.append(
                PromptRunMetric(
                    run_id=summary.run_id,
                    mode=summary.mode,
                    status=summary.status,
                    started_at=summary.started_at,
                    dataset_id=summary.dataset_id,
                    selection_id=summary.selection_id,
                    total_pairs=summary.total_pairs,
                    validated=summary.validated,
                    policy_version=summary.policy_version,
                    counts_by_status=dict(summary.counts_by_status),
                    model=policy.get("model") if policy and kind == "translation" else None,
                    paired_version=self._version_of(registry, other, self._read_run_policy(summary, other)),
                )
            )
        return runs

    def diff(self, kind: PromptKind, from_version: int, to_version: int) -> PromptDiffResponse:
        with self._store.lock():
            registry, _ = self._discover()
        from_prompt = registry.find_version(kind, from_version)
        if from_prompt is None:
            raise PromptNotFound(f"{kind} v{from_version} does not exist")
        to_prompt = registry.find_version(kind, to_version)
        if to_prompt is None:
            raise PromptNotFound(f"{kind} v{to_version} does not exist")
        old_lines, new_lines = from_prompt.content.splitlines(), to_prompt.content.splitlines()
        lines: list[DiffLine] = []
        added = removed = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old_lines, b=new_lines).get_opcodes():
            if tag == "equal":
                lines.extend(DiffLine(op="equal", text=line) for line in old_lines[i1:i2])
                continue
            if tag in ("replace", "delete"):
                lines.extend(DiffLine(op="remove", text=line) for line in old_lines[i1:i2])
                removed += i2 - i1
            if tag in ("replace", "insert"):
                lines.extend(DiffLine(op="add", text=line) for line in new_lines[j1:j2])
                added += j2 - j1
        return PromptDiffResponse(lines=lines, added=added, removed=removed)

    def run_links(self, run_id: str) -> RunPromptLinks:
        with self._store.lock():
            registry, _ = self._discover()
        try:
            checkpoint = self._checkpoints.load(run_id)
        except (OSError, ValueError) as error:
            raise PromptNotFound(f"Run {run_id} is not readable") from error
        if checkpoint is None:
            raise PromptNotFound(f"Run {run_id} does not exist")
        refs = {}
        for kind in FAMILIES:
            content = self._read_run_policy(checkpoint.summary, kind)
            version = registry.find(kind, hash_prompt(content)) if content else None
            if version is None:
                raise PromptNotFound(f"Run {run_id} has no recorded {kind} prompt")
            refs[kind] = RunPromptRef(version=version.version, sha256=version.sha256)
        return RunPromptLinks(translation=refs["translation"], validation=refs["validation"])

    # ---------- runtime switches ----------

    async def activate_prompts(self, body: ActivatePromptsInput) -> PromptsOverview:
        """Activate one or both prompt families live. Changing a locked prompt turns production off."""
        async with self._runtimes.lock:
            with self._store.lock():
                registry, _ = self._discover()
            current = self._runtimes.current
            requested: dict[PromptKind, SavedPromptVersion] = {}
            for kind, number in (("translation", body.translation_version), ("validation", body.validation_version)):
                if number is None:
                    continue
                version = registry.find_version(kind, number)
                if version is None:
                    raise PromptNotFound(f"{kind} v{number} does not exist")
                if self._config_prompt(current.config, kind) is None:
                    raise InvalidPromptActivation(f"The config has no {kind} section")
                requested[kind] = version
            self._check_active_runs(current)
            state = self._next_prompt_state(
                current,
                {
                    kind: requested[kind].sha256 if kind in requested else self._config_prompt_sha(current.config, kind)
                    for kind in FAMILIES
                },
            )
            return await self._apply_state(state)

    async def create_version(self, kind: PromptKind, body: CreatePromptInput) -> PromptVersionSummary:
        """Register one new immutable version, optionally activating it in the same atomic step."""
        if not body.activate:
            with self._store.lock():
                registry, _ = self._discover()
                existing = registry.find(kind, hash_prompt(body.content))
                if existing is not None:
                    raise DuplicatePrompt(f"This prompt is already registered as {kind} v{existing.version}")
                version, _ = registry.register(kind, body.content, "console", note=body.note)
                self._store.save_registry(registry)
                return self._version_summary(version, kind)
        async with self._runtimes.lock:
            with self._store.lock():
                registry, _ = self._discover()
                existing = registry.find(kind, hash_prompt(body.content))
                if existing is not None:
                    raise DuplicatePrompt(f"This prompt is already registered as {kind} v{existing.version}")
                current = self._runtimes.current
                if self._config_prompt(current.config, kind) is None:
                    raise InvalidPromptActivation(f"The config has no {kind} section")
                self._check_active_runs(current)
                version, _ = registry.register(kind, body.content, "console", note=body.note)
            state = self._next_prompt_state(
                current,
                {
                    family: version.sha256 if family == kind else self._config_prompt_sha(current.config, family)
                    for family in FAMILIES
                },
            )
            await self._apply_state(state, pending_registry=registry)
            return self._version_summary(version, kind)

    async def activate_production(self, body: ActivateProductionInput) -> PromptsOverview:
        """Verify a locked calibration config and activate it for production live."""
        run_id = body.calibration_run_id
        async with self._runtimes.lock:
            with self._store.lock():
                self._discover()
            return await self._apply_state(SavedPromptState(active_locked_run_id=run_id), expected_locked_run_id=run_id)

    async def deactivate_production(self) -> PromptsOverview:
        """Turn console production off without reviving old overrides, or clear a pending failed lock."""
        async with self._runtimes.lock:
            current = self._runtimes.current
            saved = self._store.load_active()
            has_pending = saved.active_locked_run_id is not None
            if current.active_locked_run_id is None and not has_pending:
                if current.active_policy is not None:
                    raise PromptConflict(
                        "The startup YAML is itself a locked policy. Switch a prompt or model, "
                        "or restart with another config."
                    )
                return self.overview()
            self._check_active_runs(current)
            next_state = (
                saved.model_copy(update={"active_locked_run_id": None})
                if current.active_locked_run_id is None
                else SavedPromptState()
            )
            return await self._apply_state(next_state)

    async def _apply_state(
        self,
        state: SavedPromptState,
        *,
        expected_locked_run_id: str | None = None,
        pending_registry: PromptRegistry | None = None,
    ) -> PromptsOverview:
        """Build the next runtime, check active runs, persist prompt files and swap. Caller holds runtimes.lock."""
        resolved = resolve_active_config(
            self._yaml_config,
            self._settings.current_base_config(),
            self._store,
            self._api_keys,
            state_override=state,
            registry_override=pending_registry,
        )
        if expected_locked_run_id is not None and resolved.active_locked_run_id != expected_locked_run_id:
            reason = resolved.production_fallback_reason or f"Calibration run {expected_locked_run_id} cannot activate"
            if resolved.production_fallback_kind == "missing_key":
                raise InvalidPromptActivation(reason)
            raise PromptConflict(reason)
        try:
            runtime = await self._runtimes.build(
                resolved.config,
                active_policy=resolved.active_policy,
                active_locked_run_id=resolved.active_locked_run_id,
                production_fallback_reason=resolved.production_fallback_reason,
            )
        except ValueError as error:
            raise InvalidPromptActivation(str(error)) from error
        try:
            self._check_active_runs(self._runtimes.current)
            with self._store.lock():
                if pending_registry is not None:
                    self._store.save_registry(pending_registry)
                self._store.save_active(state)
            self._runtimes.adopt(runtime)
        except BaseException:
            await runtime.close()
            raise
        return self.overview()

    def _next_prompt_state(
        self, current: PipelineRuntime, resulting: Mapping[PromptKind, str | None]
    ) -> SavedPromptState:
        """Keep console production when prompts did not change; otherwise save prompt overrides."""
        unchanged = all(resulting[kind] == self._config_prompt_sha(current.config, kind) for kind in FAMILIES)
        if current.active_locked_run_id is not None and unchanged:
            return SavedPromptState(active_locked_run_id=current.active_locked_run_id)
        return SavedPromptState(
            translation_sha256=(
                None
                if resulting["translation"] == self._config_prompt_sha(self._yaml_config, "translation")
                else resulting["translation"]
            ),
            validation_sha256=(
                None
                if resulting["validation"] == self._config_prompt_sha(self._yaml_config, "validation")
                else resulting["validation"]
            ),
            active_locked_run_id=None,
        )

    @staticmethod
    def _check_active_runs(current: PipelineRuntime) -> None:
        active = current.run_service.active_run_ids()
        if active:
            raise PromptConflict(f"Wait for the active runs to finish: {', '.join(active)}")

    # ---------- helpers ----------

    def _version_summary(self, version: SavedPromptVersion, kind: PromptKind) -> PromptVersionSummary:
        runtime = self._runtimes.current
        active_sha = self._config_prompt_sha(runtime.config, kind)
        yaml_sha = self._config_prompt_sha(self._yaml_config, kind)
        return PromptVersionSummary(
            version=version.version,
            sha256=version.sha256,
            note=version.note,
            origins=version.origins,
            is_active=version.sha256 == active_sha,
            is_yaml=version.sha256 == yaml_sha,
            is_production=runtime.active_policy is not None and version.sha256 == active_sha,
        )

    def _version_of(self, registry: PromptRegistry, kind: PromptKind, content: str | None) -> int | None:
        return self._version_of_sha(registry, kind, hash_prompt(content)) if content else None

    @staticmethod
    def _version_of_sha(registry: PromptRegistry, kind: PromptKind, sha256: str | None) -> int | None:
        if not sha256:
            return None
        version = registry.find(kind, sha256)
        return version.version if version else None

    @staticmethod
    def _config_prompt(config: PipelineConfig, kind: PromptKind) -> str | None:
        if kind == "translation":
            return config.translation.prompt if config.translation else None
        return config.validation.judge_prompt if config.validation else None

    @staticmethod
    def _config_prompt_sha(config: PipelineConfig, kind: PromptKind) -> str | None:
        content = PromptsService._config_prompt(config, kind)
        return hash_prompt(content) if content is not None else None

    @staticmethod
    def _locked_policy_version(run_dir: Path, state: dict[str, Any]) -> str | None:
        final = state.get("final")
        if not isinstance(final, dict) or not isinstance(final.get("failures"), list) or final["failures"]:
            return None
        try:
            locked = yaml.safe_load((run_dir / "locked.yaml").read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            return None
        translation = locked.get("translation") if isinstance(locked, dict) else None
        return translation.get("policy_version") if isinstance(translation, dict) else None

    def _run_policy_path(self, summary: RunSummary, kind: PromptKind) -> Path:
        return self._checkpoints.root / summary.mode / summary.run_id / f"{kind}-policy.json"

    def _read_run_policy(self, summary: RunSummary, kind: PromptKind) -> str | None:
        return self._read_policy_field(self._run_policy_path(summary, kind), PROMPT_FIELD[kind])

    @staticmethod
    def _read_policy(path: Path) -> dict[str, Any] | None:
        try:
            policy = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return policy if isinstance(policy, dict) else None

    @staticmethod
    def _read_policy_field(path: Path, field: str) -> str | None:
        policy = PromptsService._read_policy(path)
        content = policy.get(field) if policy else None
        return content if isinstance(content, str) and content.strip() else None
