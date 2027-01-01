"""Persist human review queue items and edit revisions in PostgreSQL."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg_pool
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.reviews.schema import ReviewDecision, ReviewItem, ReviewPage
from src.runs.store import RunConflict
from src.translation.schema import VietnamesePair
from src.validation.schema import PersistedRuleFlag

_SELECT_ITEMS = """
    SELECT q.*, r.edited_pair, r.rule_flags
    FROM review_queue q LEFT JOIN review_revisions r USING (review_id)
"""
_STATUS_CLAUSES = {
    "pending": "q.label IS NULL",
    "resolved": "q.label IS NOT NULL",
    "accepted": "q.label = 'accepted'",
    "rejected": "q.label = 'rejected'",
}


class ReviewRepository:
    """Store and resolve review queue items using an injected PostgreSQL connection pool."""

    def __init__(self, pool: psycopg_pool.ConnectionPool) -> None:
        self._pool = pool

    def initialize(self) -> None:
        """Create the review queue and revision tables if they do not exist."""
        with self._pool.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS review_queue (
                    review_id UUID PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    target_ids TEXT[] NOT NULL,
                    priority TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    label TEXT CHECK (label IN ('accepted', 'rejected')),
                    reviewer TEXT,
                    note TEXT,
                    labeled_at TIMESTAMPTZ,
                    evidence JSONB NOT NULL,
                    UNIQUE (run_id, kind, target_ids, attempt)
                )
                """
            )
            cursor.execute(
                """
                ALTER TABLE review_queue
                ADD COLUMN IF NOT EXISTS seq BIGINT GENERATED ALWAYS AS IDENTITY
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS review_revisions (
                    review_id UUID PRIMARY KEY REFERENCES review_queue (review_id) ON DELETE CASCADE,
                    edited_pair JSONB NOT NULL,
                    rule_flags JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_review_queue_run_label
                ON review_queue (run_id, label)
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_review_queue_pending_priority
                ON review_queue (priority, created_at)
                WHERE label IS NULL
                """
            )

    def enqueue(self, items: list[ReviewItem]) -> None:
        """Insert review items in bulk, ignoring duplicates by review_id or (run_id, pair_id, attempt)."""
        if not items:
            return
        with self._pool.connection() as connection, connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO review_queue (review_id, run_id, kind, target_ids, attempt, priority, created_at, evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, kind, target_ids, attempt) DO NOTHING
                """,
                (
                    (
                        item.review_id,
                        item.run_id,
                        item.kind,
                        item.target_ids,
                        item.evidence.pair.attempt,
                        item.priority,
                        item.created_at,
                        Jsonb(item.evidence.model_dump(mode="json")),
                    )
                    for item in items
                ),
            )

    def get(self, review_id: UUID) -> ReviewItem | None:
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(_SELECT_ITEMS + " WHERE q.review_id = %s", (review_id,))
            row = cursor.fetchone()
        return ReviewItem.model_validate(row) if row else None

    def list_reviews(
        self,
        *,
        run_id: str | None = None,
        kind: str | None = None,
        priority: str | None = None,
        status: str = "pending",
        limit: int = 50,
        offset: int = 0,
    ) -> ReviewPage:
        """List filtered review items with total count and pending counts grouped by kind."""
        conditions = []
        parameters: list[Any] = []
        for column, value in (("run_id", run_id), ("priority", priority)):
            if value is not None:
                conditions.append(f"q.{column} = %s")
                parameters.append(value)
        pending_filter = " AND ".join([*conditions, "q.label IS NULL"])
        order = "q.priority, q.created_at" if status == "pending" else "q.labeled_at DESC"
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute(
                f"SELECT kind, count(*) AS count FROM review_queue q WHERE {pending_filter} GROUP BY kind",
                parameters,
            )
            counts = {row["kind"]: row["count"] for row in cursor}
            if kind:
                conditions.append("q.kind = %s")
                parameters.append(kind)
            filters = " AND ".join([*conditions, _STATUS_CLAUSES[status]])
            cursor.execute(f"SELECT count(*) AS total FROM review_queue q WHERE {filters}", parameters)
            total = cursor.fetchone()["total"]
            cursor.execute(
                _SELECT_ITEMS + f" WHERE {filters} ORDER BY {order}, q.review_id LIMIT %s OFFSET %s",
                [*parameters, limit, offset],
            )
            items = [ReviewItem.model_validate(row) for row in cursor]
        return ReviewPage(items=items, total=total, counts_by_kind=counts)

    def resolve(
        self,
        review_id: UUID,
        decision: ReviewDecision,
        edited_pair: VietnamesePair | None,
        rule_flags: list[PersistedRuleFlag],
    ) -> ReviewItem:
        """Only the first reviewer can update the pending row. A failed edit rolls back the decision."""
        label = "rejected" if decision.action == "reject" else "accepted"
        labeled_at = datetime.now(UTC)
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                UPDATE review_queue SET label = %s, reviewer = %s, note = %s, labeled_at = %s
                WHERE review_id = %s AND label IS NULL RETURNING *
                """,
                (label, decision.reviewer, decision.note, labeled_at, review_id),
            )
            row = cursor.fetchone()
            if not row:
                raise RunConflict("Another decision already closed this review.")
            if edited_pair:
                cursor.execute(
                    """
                    INSERT INTO review_revisions (review_id, edited_pair, rule_flags, created_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        review_id,
                        Jsonb(edited_pair.model_dump()),
                        Jsonb([flag.model_dump() for flag in rule_flags]),
                        labeled_at,
                    ),
                )
                row.update(edited_pair=edited_pair, rule_flags=rule_flags)
            return ReviewItem.model_validate(row)

    def resolved(self, run_id: str) -> list[ReviewItem]:
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(_SELECT_ITEMS + " WHERE q.run_id = %s AND q.label IS NOT NULL", (run_id,))
            return [ReviewItem.model_validate(row) for row in cursor]

    def count_items(self, run_id: str) -> int:
        with self._pool.connection() as connection:
            return connection.execute("SELECT count(*) FROM review_queue WHERE run_id = %s", (run_id,)).fetchone()[0]

    def count_decisions(self, run_ids: list[str]) -> list[tuple[str, str, int]]:
        with self._pool.connection() as connection:
            return connection.execute(
                """SELECT run_id, label, count(*) FROM review_queue
                   WHERE run_id = ANY(%s) AND label IS NOT NULL GROUP BY run_id, label""",
                (run_ids,),
            ).fetchall()

    def list_reviewers(self, pair_ids: list[str]) -> dict[str, set[str]]:
        """Map each pair ID to the names that saved a decision on it, in any run."""
        if not pair_ids:
            return {}
        wanted = set(pair_ids)
        with self._pool.connection() as connection:
            rows = connection.execute(
                """SELECT target_ids, reviewer FROM review_queue
                   WHERE label IS NOT NULL AND target_ids && %s""",
                (pair_ids,),
            ).fetchall()
        reviewers: dict[str, set[str]] = {}
        for target_ids, reviewer in rows:
            for pair_id in target_ids:
                if pair_id in wanted:
                    reviewers.setdefault(pair_id, set()).add(reviewer)
        return reviewers
