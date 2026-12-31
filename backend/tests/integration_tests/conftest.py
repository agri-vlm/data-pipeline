"""Isolate PostgreSQL tests from the developer's review queue."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from src.app_config import app_config


@pytest.fixture(autouse=True)
def disable_local_reviews(monkeypatch):
    monkeypatch.setattr(app_config, "review_database_url", None)


@pytest.fixture
def review_database(monkeypatch, disable_local_reviews):
    database = os.environ.get("TEST_REVIEW_DATABASE_URL")
    if not database:
        pytest.skip("Set TEST_REVIEW_DATABASE_URL to run the PostgreSQL review tests.")
    schema = "test_reviews_" + uuid4().hex
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            isolated = make_conninfo(database, options=f"-c search_path={schema}")
            monkeypatch.setattr(app_config, "review_database_url", SecretStr(isolated))
            yield isolated
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@contextmanager
def interrupt_policy_write(run_dir: Path, stage: str) -> Iterator[None]:
    """Write half of the stage policy bytes to the target path, then raise an OSError.

    The filter matches the final policy file and a temporary file of the same stage,
    so it works for a direct write and for a write that is replaced later.
    """
    original_write_text = Path.write_text

    def stop_midway(path: Path, data: str, *args, **kwargs) -> int:
        if path.parent == run_dir and f"{stage}-policy" in path.name:
            original_write_text(path, data[: len(data) // 2], *args, **kwargs)
            raise OSError("No space left on device")
        return original_write_text(path, data, *args, **kwargs)

    with patch.object(Path, "write_text", stop_midway):
        yield
