"""Batch-level release gate: deterministic checks, blind audit, and the persisted batch report."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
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
from src.translation.schema import TranslatedPair, VietnamesePair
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
TEXT_CHECKS: tuple[GateCheckId, ...] = ("checked_text_unchanged", "no_incorrect_merges")
AUDIT_SKIPPED_REASON = "The deterministic checks must pass first."


@dataclass(frozen=True, slots=True)
class FinalPair:
    """One expected pair with its last verdict and the human decision on it."""

    verdict: PairVerdict
    decision: ReviewItem | None

    @property
    def status(self) -> VerdictStatus:
        """A human decision wins over the verdict."""
        return VerdictStatus(self.decision.label) if self.decision else self.verdict.status

    @property
    def text(self) -> VietnamesePair:
        """The human edit when there is one, otherwise the text that validation checked."""
        edited = self.decision.edited_pair if self.decision else None
        return edited or self.verdict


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
            final = {
                pair_id: FinalPair(latest[pair_id], decisions.get((pair_id, latest[pair_id].attempt)))
                for pair_id in checkpoint.pair_ids
                if pair_id in latest
            }
            counts = Counter(pair.status for pair in final.values())

            completeness = self._check_completeness(checkpoint, final, curated_by_id, verdicts_error)
            if not completeness.passed:
                results = [
                    completeness,
                    *self._skip_results(("same_english_source", *TEXT_CHECKS), SKIPPED_REASON),
                    *self._skip_results(AUDIT_CHECKS, AUDIT_SKIPPED_REASON),
                ]
                return self._save(summary, counts, results)

            results = [
                completeness,
                self._check_english_source(checkpoint, selection, source_error, latest, curated_by_id),
            ]
            surviving = [pair for pair in final.values() if pair.status in (VerdictStatus.PASS, VerdictStatus.ACCEPTED)]
            if surviving:
                results += [self._check_checked_text(summary, surviving), self._check_no_incorrect_merges(surviving)]
            else:
                results += self._skip_results(TEXT_CHECKS, "No surviving pairs to check.", count=0)

            audit_results, agreement = self._evaluate_audit(summary, surviving, results)
            return self._save(summary, counts, results + audit_results, agreement)

    def list_reports(self, run_id: str) -> list[BatchGateReport]:
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            raise KeyError(run_id)
        return self._checkpoints.read_gate_reports(summary)

    @staticmethod
    def _latest_verdicts(verdicts: list[PairVerdict]) -> dict[str, PairVerdict]:
        """Keep the verdict of the highest attempt for each pair."""
        latest: dict[str, PairVerdict] = {}
        for verdict in verdicts:
            current = latest.get(verdict.pair_id)
            if current is None or verdict.attempt > current.attempt:
                latest[verdict.pair_id] = verdict
        return latest

    def _check_completeness(
        self,
        checkpoint: RunCheckpoint,
        final: dict[str, FinalPair],
        curated_by_id: dict[str, CuratedPair],
        verdicts_error: str | None,
    ) -> GateResult:
        """Check that every expected pair has exactly one final, trustworthy result."""
        total = len(checkpoint.pair_ids)
        if verdicts_error is not None:
            return self._batch_failure("one_result_per_pair", total, verdicts_error)
        findings = []
        for pair_id in checkpoint.pair_ids:
            pair = final.get(pair_id)
            if pair is None:
                reason = "Missing validation verdict"
            elif pair.status is VerdictStatus.PENDING:
                reason = "Pair is still pending human review"
            elif pair.status is VerdictStatus.REPAIR:
                reason = "Pair is waiting for repair; start a new run with auto_repair enabled"
            elif pair.status is VerdictStatus.REJECTED and pair.decision is None:
                # Validation never writes a human status, so a rejection without a decision is tampering.
                # A rejected pair leaves every later check, so the completeness check must verify it.
                reason = "Verdict has a human status but no matching review decision"
            else:
                continue
            source = pair.verdict if pair else curated_by_id.get(pair_id)
            findings.append(GateFinding(pair_id=pair_id, group_id=source.group_id if source else None, reason=reason))
        return self._conclude("one_result_per_pair", total, findings)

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
        reason = source_error
        if reason is None and selection is not None:
            if selection.dataset_id != checkpoint.dataset_id:
                reason = "The selection names a different dataset than the run checkpoint"
            elif selection.pair_ids != pair_ids:
                reason = "The selection pairs changed after the run started"
        if reason is not None:
            return self._batch_failure("same_english_source", len(pair_ids), reason)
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
        return self._conclude("same_english_source", len(pair_ids) + len(extra_ids), findings)

    def _check_checked_text(self, summary: RunSummary, surviving: list[FinalPair]) -> GateResult:
        """Check that the text validation checked is still the saved text, under the same policies."""
        total = len(surviving)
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
        for pair in surviving:
            raw = pair.verdict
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
            if pair.status is VerdictStatus.ACCEPTED:
                if pair.decision is None:
                    problems.append("accepted verdict has no matching review decision")
                elif pair.decision.evidence.pair != raw:
                    problems.append("the reviewed verdict changed after the human decision")
            if problems:
                findings.append(GateFinding(pair_id=raw.pair_id, group_id=raw.group_id, reason="; ".join(problems)))
        return self._conclude("checked_text_unchanged", total, findings)

    def _check_no_incorrect_merges(self, surviving: list[FinalPair]) -> GateResult:
        """Check that no Vietnamese question gained conflicting answers and no labels merged incorrectly."""
        # Sub-rule A: one Vietnamese question on one image must not have conflicting answers.
        by_question: dict[tuple[str, str], list[tuple[PairVerdict, str]]] = defaultdict(list)
        # Sub-rule B: distinct closed label answers must not collapse into one Vietnamese answer.
        by_answer: dict[str, list[tuple[PairVerdict, str]]] = defaultdict(list)
        for pair in surviving:
            raw = pair.verdict
            answer = self._normalize(pair.text.answer_vietnamese)
            by_question[(raw.image_id, self._normalize(pair.text.question_vietnamese))].append((raw, answer))
            label = self._normalize(raw.answer_english)
            if raw.answer_type == "closed" and label in map(self._normalize, raw.labels.model_dump().values()):
                by_answer[answer].append((raw, label))
        findings = [
            *self._find_conflicts(by_question, "Conflicting Vietnamese answers for the same question on this image"),
            *self._find_conflicts(by_answer, "Distinct closed label answers merged into one Vietnamese answer"),
        ]
        return self._conclude("no_incorrect_merges", len(surviving), findings)

    @staticmethod
    def _find_conflicts(groups: Mapping[object, list[tuple[PairVerdict, str]]], reason: str) -> list[GateFinding]:
        """Name every pair of a group whose answers differ."""
        return [
            GateFinding(pair_id=raw.pair_id, group_id=raw.group_id, reason=reason)
            for members in groups.values()
            if len({answer for _, answer in members}) > 1
            for raw, _ in members
        ]

    def _evaluate_audit(
        self, summary: RunSummary, surviving: list[FinalPair], deterministic_results: list[GateResult]
    ) -> tuple[list[GateResult], AuditAgreement | None]:
        """Run the blind audit when the deterministic checks pass, or skip it."""
        if not all(result.passed for result in deterministic_results):
            return self._skip_results(AUDIT_CHECKS, AUDIT_SKIPPED_REASON), None

        if self._audits is None:
            return self._skip_results(AUDIT_CHECKS, "Set REVIEW_DATABASE_URL to enable the blind audit."), None

        audit_pairs = self._build_audit_pairs(surviving)
        evaluation = self._audits.evaluate(summary.run_id, summary.selection_id, summary.mode, audit_pairs)
        # Fill group_id of audit findings and notes from the verdict.
        group_ids = {pair.verdict.pair_id: pair.verdict.group_id for pair in surviving}
        for result in evaluation.results:
            for finding in [*result.findings, *result.notes]:
                finding.group_id = group_ids.get(finding.pair_id)
        return evaluation.results, evaluation.agreement

    @staticmethod
    def _build_audit_pairs(surviving: list[FinalPair]) -> list[AuditPair]:
        """Map surviving pairs to audit pairs. Group 1: pass at attempt 1. Group 2: pass at attempt 2 or accepted."""
        return [
            AuditPair(
                pair_id=pair.verdict.pair_id,
                group=1 if pair.status is VerdictStatus.PASS and pair.verdict.attempt == 1 else 2,
                accepted=pair.status is VerdictStatus.ACCEPTED,
                question_english=pair.verdict.question_english,
                answer_english=pair.verdict.answer_english,
                question_vietnamese=pair.text.question_vietnamese,
                answer_vietnamese=pair.text.answer_vietnamese,
                image_id=pair.verdict.image_id,
                image_reference=pair.verdict.image_reference,
            )
            for pair in surviving
        ]

    @staticmethod
    def _conclude(gate_id: GateCheckId, total: int, findings: list[GateFinding]) -> GateResult:
        """Pass a check without findings. A pair that two sub-rules name counts once."""
        offending = {finding.pair_id for finding in findings}
        return GateResult(
            gate_id=gate_id, numerator=len(offending), denominator=total, passed=not findings, findings=findings
        )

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
    def _skip_results(gate_ids: tuple[GateCheckId, ...], reason: str, count: int | None = None) -> list[GateResult]:
        return [
            GateResult(gate_id=gate_id, numerator=count, denominator=count, passed=None, reason=reason)
            for gate_id in gate_ids
        ]

    @staticmethod
    def _normalize(text: str) -> str:
        return normalize_text(text).rstrip(".,!?;: ")

    @staticmethod
    def _compute_status(results: list[GateResult]) -> BatchGateStatus:
        """Compute the report status from the deterministic and audit results."""
        deterministic = [result.passed for result in results if result.gate_id not in AUDIT_CHECKS]
        audit = [result.passed for result in results if result.gate_id in AUDIT_CHECKS]
        if not all(deterministic) or False in audit:
            return "blocked"
        return "ready_for_audit" if None in audit else "passed"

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
