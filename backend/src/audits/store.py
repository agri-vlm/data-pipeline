"""Persist audit samples and grades in PostgreSQL."""

from datetime import UTC, datetime
from uuid import UUID

import psycopg
import psycopg_pool
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.audits.schema import AuditGrade, AuditItem, AuditSample, AuditSettings, OpenAudit
from src.runs.store import RunConflict


class AuditRepository:
    """Store audit samples and their grades using an injected PostgreSQL connection pool."""

    def __init__(self, pool: psycopg_pool.ConnectionPool) -> None:
        self._pool = pool

    def initialize(self) -> None:
        """Create the audit sample and item tables if they do not exist."""
        with self._pool.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_samples (
                    run_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    settings JSONB NOT NULL,
                    group_1_size INTEGER NOT NULL,
                    group_2_size INTEGER NOT NULL,
                    pairs_sha256 TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_items (
                    item_id UUID PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES audit_samples (run_id) ON DELETE CASCADE,
                    pair_id TEXT NOT NULL,
                    group_number INTEGER NOT NULL,
                    question_english TEXT NOT NULL,
                    answer_english TEXT NOT NULL,
                    question_vietnamese TEXT NOT NULL,
                    answer_vietnamese TEXT NOT NULL,
                    image_id TEXT NOT NULL,
                    image_reference TEXT NOT NULL,
                    grader TEXT,
                    grader_key TEXT,
                    has_error BOOLEAN,
                    note TEXT,
                    graded_at TIMESTAMPTZ,
                    UNIQUE (run_id, pair_id, grader_key),
                    CHECK (
                        (grader IS NULL AND grader_key IS NULL AND has_error IS NULL AND graded_at IS NULL)
                        OR (grader IS NOT NULL AND grader_key IS NOT NULL AND has_error IS NOT NULL
                            AND graded_at IS NOT NULL)
                    )
                )
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_audit_items_run
                ON audit_items (run_id)
                """
            )

    def get_sample(self, run_id: str) -> AuditSample | None:
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM audit_samples WHERE run_id = %s", (run_id,))
            row = cursor.fetchone()
        return self._to_sample(row) if row else None

    def list_items(self, run_id: str) -> list[AuditItem]:
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM audit_items WHERE run_id = %s", (run_id,))
            return [self._to_item(row) for row in cursor]

    def get_item(self, item_id: UUID) -> AuditItem | None:
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM audit_items WHERE item_id = %s", (item_id,))
            row = cursor.fetchone()
        return self._to_item(row) if row else None

    def create_sample(self, sample: AuditSample, items: list[AuditItem]) -> None:
        """Insert the sample and its items in one transaction. Keep an existing sample."""
        with self._pool.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit_samples
                    (run_id, batch_id, mode, settings, group_1_size, group_2_size, pairs_sha256, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id) DO NOTHING
                RETURNING run_id
                """,
                (
                    sample.run_id,
                    sample.batch_id,
                    sample.mode,
                    Jsonb(sample.settings.model_dump(mode="json")),
                    sample.group_1_size,
                    sample.group_2_size,
                    sample.pairs_sha256,
                    sample.created_at,
                ),
            )
            if cursor.fetchone() is None:
                return
            cursor.executemany(
                """
                INSERT INTO audit_items
                    (item_id, run_id, pair_id, group_number, question_english, answer_english,
                     question_vietnamese, answer_vietnamese, image_id, image_reference)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        item.item_id,
                        item.run_id,
                        item.pair_id,
                        item.group,
                        item.question_english,
                        item.answer_english,
                        item.question_vietnamese,
                        item.answer_vietnamese,
                        item.image_id,
                        item.image_reference,
                    )
                    for item in items
                ],
            )

    def count_started_samples(self, batch_id: str, mode: str, excluding_run_id: str) -> int:
        """Count samples of this batch and mode that have at least one saved grade."""
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            return self._count_started_with_cursor(cursor, batch_id, mode, excluding_run_id)

    @staticmethod
    def _count_started_with_cursor(cursor: psycopg.Cursor, batch_id: str, mode: str, excluding_run_id: str) -> int:
        cursor.execute(
            """
            SELECT COUNT(DISTINCT s.run_id) AS count
            FROM audit_samples s
            WHERE s.batch_id = %s AND s.mode = %s AND s.run_id != %s
              AND EXISTS (
                  SELECT 1 FROM audit_items i
                  WHERE i.run_id = s.run_id AND i.grader_key IS NOT NULL
              )
            """,
            (batch_id, mode, excluding_run_id),
        )
        return cursor.fetchone()["count"]

    def list_open(self) -> list[OpenAudit]:
        """List samples with an open grade, oldest first. Omit samples that can no longer start."""
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT s.*,
                    (SELECT COUNT(*) FROM audit_items i
                     WHERE i.run_id = s.run_id AND i.grader_key IS NOT NULL) AS graded,
                    (SELECT COUNT(*) FROM audit_items i
                     WHERE i.run_id = s.run_id) AS total
                FROM audit_samples s
                WHERE EXISTS (
                    SELECT 1 FROM audit_items i
                    WHERE i.run_id = s.run_id AND i.grader_key IS NULL
                )
                ORDER BY s.created_at
                """
            )
            rows = cursor.fetchall()

        result = []
        for row in rows:
            sample = self._to_sample(row)
            graded = row["graded"]
            total = row["total"]
            if graded == 0:
                # A sample with no grade can no longer start when the limit is reached.
                started = self.count_started_samples(sample.batch_id, sample.mode, sample.run_id)
                if started >= sample.settings.max_samples:
                    continue
            result.append(
                OpenAudit(
                    run_id=sample.run_id,
                    batch_id=sample.batch_id,
                    mode=sample.mode,
                    created_at=sample.created_at,
                    progress={"graded": graded, "total": total},
                )
            )
        return result

    def save_grade(self, item_id: UUID, grade: AuditGrade, grader_key: str) -> None:
        """Save one grade in a transaction that enforces the sample limit and grade uniqueness."""
        with self._pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                "SELECT s.* FROM audit_samples s JOIN audit_items i ON i.run_id = s.run_id WHERE i.item_id = %s",
                (item_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise RunConflict("Unknown audit item.")
            sample = self._to_sample(row)

            # Lock on batch and mode so two machines cannot both start the last allowed sample.
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{sample.batch_id}:{sample.mode}",),
            )
            cursor.execute(
                "SELECT COUNT(*) AS count FROM audit_items WHERE run_id = %s AND grader_key IS NOT NULL",
                (sample.run_id,),
            )
            if cursor.fetchone()["count"] == 0:
                started = self._count_started_with_cursor(cursor, sample.batch_id, sample.mode, sample.run_id)
                if started >= sample.settings.max_samples:
                    raise RunConflict("The sample limit for this batch and mode is reached.")

            try:
                cursor.execute(
                    """
                    UPDATE audit_items
                    SET grader = %s, grader_key = %s, has_error = %s, note = %s, graded_at = %s
                    WHERE item_id = %s AND grader_key IS NULL
                    """,
                    (grade.grader, grader_key, grade.has_error, grade.note, datetime.now(UTC), item_id),
                )
            except psycopg.errors.UniqueViolation as error:
                raise RunConflict("This grader already graded the pair.") from error
            if cursor.rowcount == 0:
                raise RunConflict("This item already has a grade. Saved grades are final.")

    @staticmethod
    def _to_sample(row: dict) -> AuditSample:
        return AuditSample(
            run_id=row["run_id"],
            batch_id=row["batch_id"],
            mode=row["mode"],
            settings=AuditSettings.model_validate(row["settings"]),
            group_1_size=row["group_1_size"],
            group_2_size=row["group_2_size"],
            pairs_sha256=row["pairs_sha256"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _to_item(row: dict) -> AuditItem:
        return AuditItem(
            item_id=row["item_id"],
            run_id=row["run_id"],
            pair_id=row["pair_id"],
            group=row["group_number"],
            question_english=row["question_english"],
            answer_english=row["answer_english"],
            question_vietnamese=row["question_vietnamese"],
            answer_vietnamese=row["answer_vietnamese"],
            image_id=row["image_id"],
            image_reference=row["image_reference"],
            grader=row["grader"],
            grader_key=row["grader_key"],
            has_error=row["has_error"],
            note=row["note"],
            graded_at=row["graded_at"],
        )
