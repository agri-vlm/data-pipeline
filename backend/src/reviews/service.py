"""Queue saved verdicts and check reviewer decisions without model calls."""

import csv
import logging
from collections.abc import Iterable
from pathlib import Path
from threading import Lock

import psycopg

from src.app_config import PipelineConfig
from src.reviews.schema import Priority, ReviewDecision, ReviewEvidence, ReviewItem
from src.reviews.store import ReviewRepository
from src.runs.checkpoints import Checkpoints
from src.runs.policy import describe_rules, hash_json
from src.runs.schema import RunSummary
from src.runs.store import RunConflict
from src.translation.glossary import match_glossary_terms
from src.translation.schema import VietnamesePair
from src.validation.rules import check_pair, image_media_type, resolve_image_path
from src.validation.schema import PairVerdict, PersistedRuleFlag, VerdictRoute, VerdictStatus


class InvalidReview(ValueError):
    def __init__(self, detail: str | list[PersistedRuleFlag]):
        self.detail = detail


class ReviewService:
    def __init__(self, config: PipelineConfig, repository: ReviewRepository, checkpoints: Checkpoints):
        self._config = config
        self.repository = repository
        self._checkpoints = checkpoints
        self._ready = False
        self._startup = Lock()

    def start(self) -> None:
        try:
            self.ensure_ready()
        except psycopg.OperationalError:
            logging.getLogger(__name__).warning("Review database unavailable. The next review request will retry.")

    def ensure_ready(self) -> None:
        with self._startup:
            if not self._ready:
                self._recover()
                self._ready = True

    def _recover(self) -> None:
        """Recover work missed between the run checkpoint and the PostgreSQL commit."""
        self.repository.initialize()
        for summary in self._checkpoints.list_runs():
            pending = summary.counts_by_status.get("pending", 0)
            if pending and pending > self.repository.count_items(summary.run_id):
                self._enqueue(summary, self._checkpoints.read_checkpointed_verdicts(summary))

    def enqueue(self, summary: RunSummary, verdicts: Iterable[PairVerdict]) -> None:
        self.ensure_ready()
        try:
            self._enqueue(summary, verdicts)
        except psycopg.Error:
            # The checkpoint already includes this chunk. Reconcile before the next read.
            with self._startup:
                self._ready = False
            raise

    def _enqueue(self, summary: RunSummary, verdicts: Iterable[PairVerdict]) -> None:
        attempts = {}
        pending = []
        for pair in verdicts:
            if pair.route == VerdictRoute.REPAIR:
                attempts[pair.pair_id] = pair
            elif pair.route == VerdictRoute.HUMAN and pair.status == VerdictStatus.PENDING:
                pending.append(pair)
        if not pending:
            return
        try:
            glossary = self._load_glossary(self._checkpoints.read_policy(summary))
        except (RunConflict, OSError):
            # Historical runs remain reviewable even if their glossary is no longer installed.
            glossary = {}
        items = []
        for pair in pending:
            matches = match_glossary_terms(pair, glossary)
            evidence = ReviewEvidence(
                pair=pair,
                previous_pair=attempts.get(pair.pair_id),
                terms={term: value for field in matches.values() for term, value in field.items()},
            )
            items.append(
                ReviewItem(
                    run_id=pair.run_id, target_ids=[pair.pair_id], priority=self._priority(pair), evidence=evidence
                )
            )
        self.repository.enqueue(items)

    def _load_glossary(self, policy: dict) -> dict[str, str]:
        settings = self._config.glossary
        if not settings:
            raise OSError("Glossary unavailable")
        try:
            terms = settings.load()
        except (csv.Error, ValueError) as error:
            raise OSError("Invalid glossary") from error
        if policy.get("glossary_version") != settings.version or policy.get("glossary_sha256") != hash_json(
            sorted(terms.items())
        ):
            raise RunConflict("Restore the original glossary before reviewing this run.")
        return terms

    def _priority(self, pair: PairVerdict) -> Priority:
        priorities = self._config.review_priorities
        candidates = []
        if any(flag.severity == "blocking" for flag in pair.rule_flags):
            candidates.append(priorities.blocking)
        if pair.attempt == 2:
            candidates.append(priorities.failed_repair)
        if pair.judge_votes:
            candidates.append(priorities.judge)
        return min(candidates, default=priorities.judge)

    def get_image(self, item: ReviewItem) -> tuple[Path, str] | None:
        validation = self._config.validation
        if not validation or not validation.images_root:
            return None
        pair = item.evidence.pair
        path = resolve_image_path(validation.images_root, pair.image_reference, pair.image_id)
        if path and (media_type := image_media_type(path)):
            return path, media_type
        return None

    def decide(self, item: ReviewItem, decision: ReviewDecision) -> ReviewItem:
        if item.label is not None:
            raise RunConflict("Another decision already closed this review.")
        pair = item.evidence.pair
        summary = self._checkpoints.get_summary(item.run_id)
        if not summary or not self._is_current(summary, pair):
            raise RunConflict("The saved verdict changed. Refresh the queue.")
        if decision.action == "reject":
            return self.repository.resolve(item.review_id, decision, None, [])

        edited = None
        if decision.action == "edit":
            edited = VietnamesePair.model_validate(decision, from_attributes=True)
            if edited.model_dump() == pair.model_dump(include=set(VietnamesePair.model_fields)):
                raise InvalidReview("Change the Vietnamese question or answer before saving.")
            pair = pair.model_copy(update=edited.model_dump())
        flags = self._validate(summary, pair)
        if any(flag.severity == "blocking" for flag in flags):
            raise InvalidReview(flags)
        return self.repository.resolve(item.review_id, decision, edited, flags)

    def _is_current(self, summary: RunSummary, pair: PairVerdict) -> bool:
        current = None
        for verdict in self._checkpoints.read_verdicts(summary):
            if verdict.pair_id == pair.pair_id:
                current = verdict
        return current == pair

    def _validate(self, summary: RunSummary, pair: PairVerdict) -> list[PersistedRuleFlag]:
        settings = self._config.validation
        rules = self._config.translation_rules
        if not settings or not rules:
            raise OSError("Validation settings unavailable")
        policy = self._checkpoints.read_policy(summary)
        if (
            policy.get("policy_version") != pair.policy_version
            or settings.policy_version != pair.policy_version
            or policy.get("rules_sha256") != hash_json(describe_rules(rules))
            or policy.get("images_root") != (str(settings.images_root) if settings.images_root else None)
        ):
            raise RunConflict("Restore the original validation policy before reviewing this run.")
        flags = check_pair(pair, rules, self._load_glossary(policy), images_root=settings.images_root)
        return [PersistedRuleFlag.model_validate(flag, from_attributes=True) for flag in flags]

    def apply_counts(self, summaries: list[RunSummary]) -> None:
        pending = {summary.run_id: summary for summary in summaries if summary.counts_by_status.get("pending")}
        if not pending:
            return
        self.ensure_ready()
        for run_id, label, count in self.repository.count_decisions(list(pending)):
            counts = pending[run_id].counts_by_status
            counts[label] = count
            counts["pending"] -= count
            if not counts["pending"]:
                del counts["pending"]

    def load_decisions(self, run_id: str) -> dict[tuple[str, int], ReviewItem]:
        """Return the resolved review items of a run, keyed by pair ID and attempt."""
        self.ensure_ready()
        return {(item.target_ids[0], item.evidence.pair.attempt): item for item in self.repository.resolved(run_id)}

    def apply_decisions(self, summary: RunSummary, pairs: list[PairVerdict]) -> list[PairVerdict]:
        """Overlay decisions using raw checkpoint counts; adjusted counts can omit pending."""
        if not summary.counts_by_status.get("pending"):
            return pairs
        decisions = self.load_decisions(summary.run_id)
        for index, pair in enumerate(pairs):
            item = decisions.get((pair.pair_id, pair.attempt))
            if not item or item.evidence.pair != pair:
                continue
            changes = {"status": VerdictStatus(item.label)}
            if item.edited_pair:
                changes.update(item.edited_pair.model_dump(), rule_flags=item.rule_flags)
            pairs[index] = pair.model_copy(update=changes)
        return pairs
