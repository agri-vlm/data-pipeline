"""Blind audit: draw a sample, assign items to graders, and evaluate the error rate."""

import math
import random
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4

from src.audits.schema import (
    AuditAssignment,
    AuditGrade,
    AuditItem,
    AuditItemView,
    AuditPair,
    AuditProgress,
    AuditSample,
    AuditSettings,
    OpenAudit,
)
from src.audits.store import AuditRepository
from src.reviews.service import ReviewService
from src.runs.policy import hash_json
from src.runs.store import RunConflict
from src.statistics import calculate_agreement, calculate_hypergeometric_bound
from src.validation.rules import find_image
from src.validation.schema import AUDIT_CHECKS, AuditAgreement, GateFinding, GateResult


@dataclass(frozen=True)
class AuditEvaluation:
    """The two audit gate results and the grader agreement of one evaluation."""

    results: list[GateResult]
    agreement: AuditAgreement | None


class AuditService:
    """Run the blind audit workflow: draw, assign, grade and evaluate."""

    def __init__(
        self,
        repository: AuditRepository,
        reviews: ReviewService,
        settings: AuditSettings | None,
        images_root: Path | None,
    ) -> None:
        self._repository = repository
        self._reviews = reviews
        self._settings = settings
        self._images_root = images_root
        self._ready = False
        self._startup = Lock()

    def ensure_ready(self) -> None:
        with self._startup:
            if not self._ready:
                self._reviews.ensure_ready()
                self._repository.initialize()
                self._ready = True

    def evaluate(self, run_id: str, batch_id: str, mode: str, pairs: list[AuditPair]) -> AuditEvaluation:
        """Evaluate the audit of one run. Draw a sample when the run has none."""
        self.ensure_ready()
        sample = self._repository.get_sample(run_id)
        items = self._repository.list_items(run_id) if sample else []

        if sample is None and self._settings is None:
            return self._build_evaluation("Add the audit section to the pipeline YAML file.", None)

        settings = sample.settings if sample else self._settings

        if self._sample_cannot_start(items, batch_id, mode, run_id, settings):
            reason = f"The sample limit of {settings.max_samples} for this batch and mode is reached."
            return self._build_evaluation(reason, False)

        if sample is None:
            sample, items = self._draw_sample(run_id, batch_id, mode, pairs, settings)

        # The hash detects pairs that changed after the sample was drawn.
        if self._hash_pairs(pairs) != sample.pairs_sha256:
            return self._build_evaluation("The pairs changed after the sample was drawn. Start a new run.", False)

        open_count = sum(1 for item in items if item.grader_key is None)
        if open_count:
            graded = len(items) - open_count
            reason = f"{graded} of {len(items)} grades are saved. Grade the rest, then run the gate again."
            return self._build_evaluation(reason, None, sample.settings)

        results = [
            self._compute_group_result(sample, items, group=group, gate_id=gate_id)
            for group, gate_id in zip((1, 2), AUDIT_CHECKS, strict=True)
        ]
        agreement = self._compute_agreement(items)
        return AuditEvaluation(results=results, agreement=agreement)

    def list_open(self) -> list[OpenAudit]:
        self.ensure_ready()
        return self._repository.list_open()

    def assign(self, run_id: str, grader: str, skip: list[UUID] | None = None) -> AuditAssignment:
        """Offer the next open item that this grader can take."""
        self.ensure_ready()
        sample = self._repository.get_sample(run_id)
        if sample is None:
            raise KeyError(run_id)
        items = self._repository.list_items(run_id)
        key = self._normalize_grader_name(grader)

        if self._sample_cannot_start(items, sample.batch_id, sample.mode, run_id, sample.settings):
            raise RunConflict("The sample limit for this batch and mode is reached.")

        open_items = [item for item in items if item.grader_key is None]
        reviewed = self._find_reviewed_pair_ids([item.pair_id for item in items], key)
        graded_pair_ids = {item.pair_id for item in items if item.grader_key == key}
        takeable = [item for item in open_items if item.pair_id not in reviewed and item.pair_id not in graded_pair_ids]
        # A skip hides the whole pair. Its other item would show the grader that the pair needs two grades.
        skipped_pair_ids = {item.pair_id for item in items if item.item_id in (skip or [])}
        offered = [item for item in takeable if item.pair_id not in skipped_pair_ids]
        offered.sort(key=lambda item: hash_json([str(item.item_id), key]))

        graded = len(items) - len(open_items)
        progress = AuditProgress(graded=graded, total=len(items))
        if not offered:
            waiting_for_others = len(open_items) - len(takeable)
            return AuditAssignment(item=None, progress=progress, waiting_for_others=waiting_for_others)
        item = offered[0]
        view = AuditItemView(
            item_id=item.item_id,
            question_english=item.question_english,
            answer_english=item.answer_english,
            question_vietnamese=item.question_vietnamese,
            answer_vietnamese=item.answer_vietnamese,
        )
        return AuditAssignment(item=view, progress=progress, waiting_for_others=None)

    def save_grade(self, item_id: UUID, grade: AuditGrade) -> AuditProgress:
        """Save one grade. A repeated identical grade succeeds; any other second grade fails."""
        self.ensure_ready()
        item = self._repository.get_item(item_id)
        if item is None:
            raise KeyError(str(item_id))
        key = self._normalize_grader_name(grade.grader)

        if item.grader_key is not None:
            if item.grader_key == key and item.has_error == grade.has_error and item.note == grade.note:
                return self._load_progress(item.run_id)
            # Do not say if the other grade differs, because that can influence a second grade of the same pair.
            raise RunConflict("This item already has a grade. Saved grades are final.")

        if item.pair_id in self._find_reviewed_pair_ids([item.pair_id], key):
            raise RunConflict("This grader already reviewed the pair.")

        self._repository.save_grade(item_id, grade, key)
        return self._load_progress(item.run_id)

    def get_image(self, item_id: UUID) -> tuple[Path, str] | None:
        self.ensure_ready()
        item = self._repository.get_item(item_id)
        if item is None:
            raise KeyError(str(item_id))
        if self._images_root is None:
            return None
        return find_image(self._images_root, item.image_reference, item.image_id)

    def _sample_cannot_start(
        self, items: list[AuditItem], batch_id: str, mode: str, run_id: str, settings: AuditSettings
    ) -> bool:
        """Check whether the sample limit blocks this run from starting its first grade."""
        if any(item.grader_key is not None for item in items):
            return False
        started = self._repository.count_started_samples(batch_id, mode, run_id)
        return started >= settings.max_samples

    def _draw_sample(
        self, run_id: str, batch_id: str, mode: str, pairs: list[AuditPair], settings: AuditSettings
    ) -> tuple[AuditSample, list[AuditItem]]:
        """Draw a random sample per group, save it with its items, and return both."""
        generator = random.SystemRandom()
        group_pairs = {
            1: [pair for pair in pairs if pair.group == 1],
            2: [pair for pair in pairs if pair.group == 2],
        }

        sampled_by_group: dict[int, list[AuditPair]] = {}
        for group, group_settings in ((1, settings.group_1), (2, settings.group_2)):
            population = group_pairs[group]
            sampled_by_group[group] = generator.sample(population, min(group_settings.sample_size, len(population)))

        # Only the sampled pairs need reviewer lookups for double-grade eligibility.
        sampled_ids = [pair.pair_id for sampled in sampled_by_group.values() for pair in sampled]
        reviewers = self._reviews.repository.list_reviewers(sampled_ids)

        items: list[AuditItem] = []
        for group in (1, 2):
            sampled = sampled_by_group[group]
            # Double-grade pairs that no one reviewed and that were not accepted.
            eligible = [pair for pair in sampled if not pair.accepted and not reviewers.get(pair.pair_id)]
            double_count = math.ceil(settings.double_graded_share * len(sampled))
            double_ids = {pair.pair_id for pair in generator.sample(eligible, min(double_count, len(eligible)))}
            for pair in sampled:
                for _ in range(2 if pair.pair_id in double_ids else 1):
                    items.append(
                        AuditItem(
                            item_id=uuid4(),
                            run_id=run_id,
                            pair_id=pair.pair_id,
                            group=group,
                            question_english=pair.question_english,
                            answer_english=pair.answer_english,
                            question_vietnamese=pair.question_vietnamese,
                            answer_vietnamese=pair.answer_vietnamese,
                            image_id=pair.image_id,
                            image_reference=pair.image_reference,
                        )
                    )

        sample = AuditSample(
            run_id=run_id,
            batch_id=batch_id,
            mode=mode,
            settings=settings,
            group_1_size=len(group_pairs[1]),
            group_2_size=len(group_pairs[2]),
            pairs_sha256=self._hash_pairs(pairs),
            created_at=datetime.now(UTC),
        )
        self._repository.create_sample(sample, items)
        # Another machine may have saved a sample first. Read back what the database kept.
        saved = self._repository.get_sample(run_id)
        if saved is None:
            raise RunConflict("The sample disappeared after drawing. Run the gate again.")
        return saved, self._repository.list_items(run_id)

    def _compute_group_result(
        self, sample: AuditSample, items: list[AuditItem], *, group: int, gate_id: str
    ) -> GateResult:
        """Compute the error-rate result of one group from the saved settings."""
        group_settings = sample.settings.group_1 if group == 1 else sample.settings.group_2
        group_size = sample.group_1_size if group == 1 else sample.group_2_size
        group_items = [item for item in items if item.group == group]
        sampled_ids = {item.pair_id for item in group_items}
        denominator = len(sampled_ids)

        if denominator == 0:
            return GateResult(
                gate_id=gate_id,
                numerator=0,
                denominator=0,
                passed=True,
                reason="The group has no pairs.",
                upper_bound=None,
                ceiling=group_settings.ceiling,
            )

        error_ids = {item.pair_id for item in group_items if item.has_error}
        numerator = len(error_ids)
        upper_bound = calculate_hypergeometric_bound(numerator, denominator, group_size, sample.settings.confidence)
        notes_by_pair: dict[str, list[str]] = {}
        for item in group_items:
            if item.note:
                notes_by_pair.setdefault(item.pair_id, []).append(item.note)
        findings = [
            GateFinding(pair_id=pair_id, reason="; ".join(notes_by_pair.get(pair_id, ["Error found."])))
            for pair_id in sorted(error_ids)
        ]
        # Graders report a wrong source or image as a note on a pair without an error.
        notes = [
            GateFinding(pair_id=pair_id, reason="; ".join(pair_notes))
            for pair_id, pair_notes in sorted(notes_by_pair.items())
            if pair_id not in error_ids
        ]
        return GateResult(
            gate_id=gate_id,
            numerator=numerator,
            denominator=denominator,
            passed=upper_bound <= group_settings.ceiling,
            reason=f"Sampled {denominator} of {group_size} pairs.",
            findings=findings,
            notes=notes,
            upper_bound=upper_bound,
            ceiling=group_settings.ceiling,
        )

    @staticmethod
    def _compute_agreement(items: list[AuditItem]) -> AuditAgreement:
        """Compute the agreement over pairs that have two grades."""
        grades_by_pair: dict[str, list[bool]] = {}
        for item in items:
            if item.has_error is not None:
                grades_by_pair.setdefault(item.pair_id, []).append(item.has_error)
        double_graded = [votes for votes in grades_by_pair.values() if len(votes) == 2]
        if not double_graded:
            return AuditAgreement(double_graded=0, raw_agreement=None, kappa=None)
        agreement = calculate_agreement(double_graded)
        return AuditAgreement(
            double_graded=len(double_graded),
            raw_agreement=agreement.raw_agreement,
            kappa=agreement.kappa,
        )

    def _find_reviewed_pair_ids(self, pair_ids: list[str], key: str) -> set[str]:
        """Return the pair IDs that this grader reviewed in any run."""
        reviewers = self._reviews.repository.list_reviewers(pair_ids)
        return {
            pair_id
            for pair_id, names in reviewers.items()
            if any(self._normalize_grader_name(name) == key for name in names)
        }

    def _load_progress(self, run_id: str) -> AuditProgress:
        items = self._repository.list_items(run_id)
        graded = sum(1 for item in items if item.grader_key is not None)
        return AuditProgress(graded=graded, total=len(items))

    @staticmethod
    def _normalize_grader_name(name: str) -> str:
        """Normalize a grader or reviewer name for comparison."""
        return " ".join(unicodedata.normalize("NFKC", name).casefold().split())

    @staticmethod
    def _hash_pairs(pairs: list[AuditPair]) -> str:
        """Hash every pair so the result does not depend on the input order."""
        entries = sorted(
            [
                pair.pair_id,
                pair.group,
                pair.question_english,
                pair.answer_english,
                pair.question_vietnamese,
                pair.answer_vietnamese,
            ]
            for pair in pairs
        )
        return hash_json(entries)

    @staticmethod
    def _build_evaluation(reason: str, passed: bool | None, settings: AuditSettings | None = None) -> AuditEvaluation:
        """Build two results without an error rate. Give the settings when a sample waits for grades."""
        ceilings = (settings.group_1.ceiling, settings.group_2.ceiling) if settings else (None, None)
        results = [
            GateResult(gate_id=gate_id, numerator=None, denominator=None, passed=passed, reason=reason, ceiling=ceiling)
            for gate_id, ceiling in zip(AUDIT_CHECKS, ceilings, strict=True)
        ]
        return AuditEvaluation(results=results, agreement=None)
