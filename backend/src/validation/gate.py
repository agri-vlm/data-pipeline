"""Batch-level release gate (7): deterministic checks, blind audit, and the persisted batch report."""

from collections import Counter, defaultdict
from datetime import UTC, datetime

from src.audits.schema import AuditPair
from src.audits.service import AuditService
from src.datasets.service import DatasetService
from src.datasets.store import DatasetConflict, Selection
from src.identifiers import generate_uuid7
from src.ingestion.curated_pair import CuratedPair
from src.reviews.schema import ReviewItem
from src.reviews.service import ReviewService
from src.runs.checkpoints import Checkpoints
from src.runs.schema import RunCheckpoint, RunSummary
from src.runs.store import RunConflict
from src.translation.glossary import normalize_text
from src.translation.schema import TranslatedPair
from src.validation.schema import (
    AUDIT_CHECKS,
    AuditAgreement,
    BatchGateReport,
    BatchGateStatus,
    GateCheckId,
    GateFinding,
    GateResult,
    PairVerdict,
    VerdictStatus,
)

SKIPPED_REASON = "Skipped because check one_result_per_pair failed."
REMAINING_CHECKS: tuple[GateCheckId, ...] = ("same_english_source", "checked_text_unchanged", "no_incorrect_merges")
AUDIT_SKIPPED_REASON = "The deterministic checks must pass first."


class BatchGateService:
    """Run the deterministic checks and the blind audit under the run lock, and save one report per gate run."""

    def __init__(
        self,
        checkpoints: Checkpoints,
        datasets: DatasetService,
        reviews: ReviewService | None = None,
        audits: AuditService | None = None,
    ) -> None:
        self._checkpoints = checkpoints
        self._datasets = datasets
        self._reviews = reviews
        self._audits = audits

    def run_gate(self, run_id: str) -> BatchGateReport:
        # Load before the lock, so an unknown run leaves no orphan lock file behind.
        if self._checkpoints.load(run_id) is None:
            raise KeyError(run_id)
        with self._checkpoints.acquire(run_id):
            checkpoint = self._checkpoints.load(run_id)
            if checkpoint is None:
                raise KeyError(run_id)
            summary = checkpoint.summary
            # A database error travels to the 503 handler; file errors become report findings below.
            decisions = self._reviews.load_decisions(run_id) if self._reviews else {}

            curated_by_id: dict[str, CuratedPair] = {}
            selection: Selection | None = None
            source_error: str | None = None
            try:
                selection, pairs = self._datasets.load_selection_pairs(summary.selection_id)
                curated_by_id = {pair.pair_id: pair for pair in pairs}
            except (RunConflict, ValueError, DatasetConflict, OSError) as error:
                source_error = str(error)

            verdicts: list[PairVerdict] = []
            verdicts_error: str | None = None
            try:
                verdicts = self._checkpoints.read_verdicts_strict(summary)
            except (RunConflict, ValueError, OSError) as error:
                verdicts_error = str(error)

            latest = self._latest_verdicts(verdicts)
            effective = self._effective_statuses(checkpoint.pair_ids, latest, decisions)
            counts = Counter(effective.values())

            completeness = self._check_completeness(
                checkpoint, latest, effective, decisions, curated_by_id, verdicts_error
            )
            if not completeness.passed:
                results = [completeness, *self._skip_results(REMAINING_CHECKS, SKIPPED_REASON)]
                results.extend(self._skip_results(AUDIT_CHECKS, AUDIT_SKIPPED_REASON))
                return self._save(summary, counts, results)

            surviving = self._surviving_pairs(checkpoint.pair_ids, latest, effective, decisions)
            deterministic_results = [
                completeness,
                self._check_english_source(checkpoint, selection, source_error, latest, curated_by_id),
                self._check_checked_text(summary, surviving, effective),
                self._check_no_incorrect_merges(surviving, latest),
            ]

            audit_results, agreement = self._evaluate_audit(
                summary, surviving, effective, latest, deterministic_results
            )
            results = deterministic_results + audit_results
            return self._save(summary, counts, results, agreement)

    def list_reports(self, run_id: str) -> list[BatchGateReport]:
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            raise KeyError(run_id)
        return self._checkpoints.read_gate_reports(summary)

    def _evaluate_audit(
        self,
        summary: RunSummary,
        surviving: list[tuple[str, PairVerdict, ReviewItem | None]],
        effective: dict[str, VerdictStatus],
        latest: dict[str, PairVerdict],
        deterministic_results: list[GateResult],
    ) -> tuple[list[GateResult], AuditAgreement | None]:
        """Run the blind audit when the deterministic checks pass, or skip it."""
        if any(result.passed is not True for result in deterministic_results):
            return self._skip_results(AUDIT_CHECKS, AUDIT_SKIPPED_REASON), None

        if self._audits is None:
            return self._skip_results(AUDIT_CHECKS, "Set REVIEW_DATABASE_URL to enable the blind audit."), None

        audit_pairs = self._build_audit_pairs(surviving, effective)
        evaluation = self._audits.evaluate(summary.run_id, summary.selection_id, summary.mode, audit_pairs)
        # Fill group_id of audit findings and notes from the verdict.
        for result in evaluation.results:
            for finding in [*result.findings, *result.notes]:
                if finding.pair_id and finding.pair_id in latest:
                    finding.group_id = latest[finding.pair_id].group_id
        return evaluation.results, evaluation.agreement

    def _build_audit_pairs(
        self,
        surviving: list[tuple[str, PairVerdict, ReviewItem | None]],
        effective: dict[str, VerdictStatus],
    ) -> list[AuditPair]:
        """Map surviving pairs to audit pairs. Group 1: pass at attempt 1. Group 2: pass at attempt 2 or accepted."""
        texts = self._effective_vietnamese_texts(surviving)
        audit_pairs = []
        for pair_id, raw, _ in surviving:
            status = effective[pair_id]
            if status is VerdictStatus.PASS and raw.attempt == 1:
                group = 1
            else:
                # Pass at attempt 2, or accepted by a human reviewer.
                group = 2
            question_vietnamese, answer_vietnamese = texts[pair_id]
            audit_pairs.append(
                AuditPair(
                    pair_id=pair_id,
                    group=group,
                    accepted=status is VerdictStatus.ACCEPTED,
                    question_english=raw.question_english,
                    answer_english=raw.answer_english,
                    question_vietnamese=question_vietnamese,
                    answer_vietnamese=answer_vietnamese,
                    image_id=raw.image_id,
                    image_reference=raw.image_reference,
                )
            )
        return audit_pairs

    @staticmethod
    def _effective_vietnamese_texts(
        surviving: list[tuple[str, PairVerdict, ReviewItem | None]],
    ) -> dict[str, tuple[str, str]]:
        """Return the effective Vietnamese text of each surviving pair, including human edits."""
        texts = {}
        for pair_id, raw, decision in surviving:
            edited = decision.edited_pair if decision else None
            texts[pair_id] = (
                (edited.question_vietnamese, edited.answer_vietnamese)
                if edited
                else (raw.question_vietnamese, raw.answer_vietnamese)
            )
        return texts

    @staticmethod
    def _latest_verdicts(verdicts: list[PairVerdict]) -> dict[str, PairVerdict]:
        """Keep the verdict of the highest attempt for each pair."""
        latest: dict[str, PairVerdict] = {}
        for verdict in verdicts:
            current = latest.get(verdict.pair_id)
            if current is None or verdict.attempt > current.attempt:
                latest[verdict.pair_id] = verdict
        return latest

    @staticmethod
    def _effective_statuses(
        pair_ids: list[str],
        latest: dict[str, PairVerdict],
        decisions: dict[tuple[str, int], ReviewItem],
    ) -> dict[str, VerdictStatus]:
        """Resolve the final status of each expected pair. A human decision wins over the raw verdict."""
        effective = {}
        for pair_id in pair_ids:
            raw = latest.get(pair_id)
            if raw is None:
                continue
            decision = decisions.get((pair_id, raw.attempt))
            effective[pair_id] = VerdictStatus(decision.label) if decision else raw.status
        return effective

    def _check_completeness(
        self,
        checkpoint: RunCheckpoint,
        latest: dict[str, PairVerdict],
        effective: dict[str, VerdictStatus],
        decisions: dict[tuple[str, int], ReviewItem],
        curated_by_id: dict[str, CuratedPair],
        verdicts_error: str | None,
    ) -> GateResult:
        """Check that every expected pair has exactly one final, trustworthy result."""
        pair_ids = checkpoint.pair_ids
        total = len(pair_ids)
        if verdicts_error is not None:
            return self._batch_failure("one_result_per_pair", total, verdicts_error)
        findings = []
        for pair_id in pair_ids:
            raw = latest.get(pair_id)
            if raw is None:
                curated = curated_by_id.get(pair_id)
                findings.append(
                    GateFinding(
                        pair_id=pair_id,
                        group_id=curated.group_id if curated else None,
                        reason="Missing validation verdict",
                    )
                )
                continue
            status = effective[pair_id]
            if status is VerdictStatus.PENDING:
                findings.append(
                    GateFinding(pair_id=pair_id, group_id=raw.group_id, reason="Pair is still pending human review")
                )
            elif status is VerdictStatus.REPAIR:
                findings.append(
                    GateFinding(
                        pair_id=pair_id,
                        group_id=raw.group_id,
                        reason="Pair is waiting for repair; start a new run with auto_repair enabled",
                    )
                )
            elif status is VerdictStatus.REJECTED and (pair_id, raw.attempt) not in decisions:
                # Validation never writes a human status, so a rejection without a decision is tampering.
                # A rejected pair leaves every later check, so the completeness check must verify it.
                findings.append(
                    GateFinding(
                        pair_id=pair_id,
                        group_id=raw.group_id,
                        reason="Verdict has a human status but no matching review decision",
                    )
                )
        return GateResult(
            gate_id="one_result_per_pair",
            numerator=len(findings),
            denominator=total,
            passed=not findings,
            findings=findings,
        )

    def _check_english_source(
        self,
        checkpoint: RunCheckpoint,
        selection: Selection | None,
        source_error: str | None,
        latest: dict[str, PairVerdict],
        curated_by_id: dict[str, CuratedPair],
    ) -> GateResult:
        """Check that every verdict still matches its Curated English pair and the run selection."""
        pair_ids = checkpoint.pair_ids
        total = len(pair_ids)
        reason = source_error
        if reason is None and selection is not None:
            if selection.dataset_id != checkpoint.dataset_id:
                reason = "The selection names a different dataset than the run checkpoint"
            elif selection.pair_ids != pair_ids:
                reason = "The selection pairs changed after the run started"
        if reason is not None:
            return self._batch_failure("same_english_source", total, reason)
        extra_ids = sorted(set(latest) - set(pair_ids))
        findings = [
            GateFinding(
                pair_id=pair_id,
                group_id=latest[pair_id].group_id,
                reason="Verdict for a pair outside the run selection",
            )
            for pair_id in extra_ids
        ]
        # `_check_completeness` passed, so every expected pair has a verdict and a curated pair.
        for pair_id in pair_ids:
            raw = latest[pair_id]
            curated = curated_by_id[pair_id]
            differing = [field for field in CuratedPair.model_fields if getattr(raw, field) != getattr(curated, field)]
            if differing:
                findings.append(
                    GateFinding(
                        pair_id=pair_id,
                        group_id=raw.group_id,
                        reason=f"Differs from Curated English: {', '.join(differing)}",
                    )
                )
        return GateResult(
            gate_id="same_english_source",
            numerator=len(findings),
            denominator=total + len(extra_ids),
            passed=not findings,
            findings=findings,
        )

    def _check_checked_text(
        self,
        summary: RunSummary,
        surviving: list[tuple[str, PairVerdict, ReviewItem | None]],
        effective: dict[str, VerdictStatus],
    ) -> GateResult:
        """Check that the text validation checked is still the saved text, under the same policies."""
        total = len(surviving)
        if total == 0:
            return GateResult(
                gate_id="checked_text_unchanged",
                numerator=0,
                denominator=0,
                passed=None,
                reason="No surviving pairs to check.",
            )
        try:
            policy = self._checkpoints.read_policy(summary)
            translations, policy_sha256 = self._checkpoints.read_translations_strict(summary)
        except (RunConflict, ValueError, OSError) as error:
            return self._batch_failure("checked_text_unchanged", total, str(error))
        if policy.get("translation_policy_sha256") is None:
            return self._batch_failure(
                "checked_text_unchanged", total, "The validation policy does not record the translation policy hash"
            )
        if policy.get("translation_policy_sha256") != policy_sha256:
            return self._batch_failure(
                "checked_text_unchanged", total, "The translation policy changed after validation"
            )
        findings = []
        for pair_id, raw, decision in surviving:
            problems = []
            if raw.policy_version != policy.get("policy_version"):
                problems.append("policy_version differs from the validation policy")
            translated = translations.get((raw.pair_id, raw.attempt))
            if translated is None:
                problems.append("missing translation for the checked attempt")
            else:
                differing = [
                    field for field in TranslatedPair.model_fields if getattr(raw, field) != getattr(translated, field)
                ]
                if differing:
                    problems.append(f"translation changed after validation: {', '.join(differing)}")
            if effective[pair_id] is VerdictStatus.ACCEPTED:
                if decision is None:
                    problems.append("accepted verdict has no matching review decision")
                elif decision.evidence.pair != raw:
                    problems.append("the reviewed verdict changed after the human decision")
            if problems:
                findings.append(GateFinding(pair_id=pair_id, group_id=raw.group_id, reason="; ".join(problems)))
        return GateResult(
            gate_id="checked_text_unchanged",
            numerator=len(findings),
            denominator=total,
            passed=not findings,
            findings=findings,
        )

    def _check_no_incorrect_merges(
        self,
        surviving: list[tuple[str, PairVerdict, ReviewItem | None]],
        latest: dict[str, PairVerdict],
    ) -> GateResult:
        """Check that no Vietnamese question gained conflicting answers and no labels merged incorrectly."""
        total = len(surviving)
        if total == 0:
            return GateResult(
                gate_id="no_incorrect_merges",
                numerator=0,
                denominator=0,
                passed=None,
                reason="No surviving pairs to check.",
            )
        texts = self._effective_vietnamese_texts(surviving)
        findings: list[GateFinding] = []
        offending: set[str] = set()

        # Sub-rule A: one Vietnamese question on one image must not have conflicting answers.
        by_question: dict[tuple[str, str], list[str]] = defaultdict(list)
        for pair_id, raw, _ in surviving:
            by_question[(raw.image_id, self._normalize(texts[pair_id][0]))].append(pair_id)
        for members in by_question.values():
            if len({self._normalize(texts[pair_id][1]) for pair_id in members}) > 1:
                for pair_id in members:
                    offending.add(pair_id)
                    findings.append(
                        GateFinding(
                            pair_id=pair_id,
                            group_id=latest[pair_id].group_id,
                            reason="Conflicting Vietnamese answers for the same question on this image",
                        )
                    )

        # Sub-rule B: distinct closed label answers must not collapse into one Vietnamese answer.
        by_answer: dict[str, list[str]] = defaultdict(list)
        for pair_id, raw, _ in surviving:
            if raw.answer_type != "closed":
                continue
            labels = {self._normalize(value) for value in raw.labels.model_dump().values()}
            if self._normalize(raw.answer_english) in labels:
                by_answer[self._normalize(texts[pair_id][1])].append(pair_id)
        for members in by_answer.values():
            if len({self._normalize(latest[pair_id].answer_english) for pair_id in members}) > 1:
                for pair_id in members:
                    offending.add(pair_id)
                    findings.append(
                        GateFinding(
                            pair_id=pair_id,
                            group_id=latest[pair_id].group_id,
                            reason="Distinct closed label answers merged into one Vietnamese answer",
                        )
                    )
        return GateResult(
            gate_id="no_incorrect_merges",
            numerator=len(offending),
            denominator=total,
            passed=not offending,
            findings=findings,
        )

    @staticmethod
    def _surviving_pairs(
        pair_ids: list[str],
        latest: dict[str, PairVerdict],
        effective: dict[str, VerdictStatus],
        decisions: dict[tuple[str, int], ReviewItem],
    ) -> list[tuple[str, PairVerdict, ReviewItem | None]]:
        """Return the expected pairs whose effective status stays in the batch, with their decision."""
        surviving = []
        for pair_id in pair_ids:
            if effective.get(pair_id) not in (VerdictStatus.PASS, VerdictStatus.ACCEPTED):
                continue
            raw = latest[pair_id]
            surviving.append((pair_id, raw, decisions.get((pair_id, raw.attempt))))
        return surviving

    @staticmethod
    def _batch_failure(gate_id: GateCheckId, total: int, reason: str) -> GateResult:
        """Fail a whole check when its input artifact is missing, corrupt or inconsistent."""
        return GateResult(
            gate_id=gate_id,
            numerator=total,
            denominator=total,
            passed=False,
            reason=reason,
            findings=[GateFinding(reason=reason)],
        )

    @staticmethod
    def _skip_results(gate_ids: tuple[GateCheckId, ...], reason: str) -> list[GateResult]:
        return [
            GateResult(gate_id=gate_id, numerator=None, denominator=None, passed=None, reason=reason)
            for gate_id in gate_ids
        ]

    @staticmethod
    def _normalize(text: str) -> str:
        return normalize_text(text).rstrip(".,!?;: ")

    @staticmethod
    def _compute_status(results: list[GateResult]) -> BatchGateStatus:
        """Compute the report status from the deterministic and audit results."""
        audit_ids = set(AUDIT_CHECKS)
        deterministic = [result for result in results if result.gate_id not in audit_ids]
        audit = [result for result in results if result.gate_id in audit_ids]
        if any(result.passed is not True for result in deterministic):
            return "blocked"
        if any(result.passed is False for result in audit):
            return "blocked"
        if any(result.passed is None for result in audit):
            return "ready_for_audit"
        return "passed"

    def _save(
        self,
        summary: RunSummary,
        counts: Counter[VerdictStatus],
        results: list[GateResult],
        agreement: AuditAgreement | None = None,
    ) -> BatchGateReport:
        """Build the report and save it before the caller releases the run lock."""
        report = BatchGateReport(
            gate_run_id=f"gate_{generate_uuid7()}",
            run_id=summary.run_id,
            batch_id=summary.selection_id,
            created_at=datetime.now(UTC),
            status=self._compute_status(results),
            counts_by_status=dict(counts),
            results=results,
            agreement=agreement,
        )
        self._checkpoints.save_gate_report(summary, report)
        return report
