"""Isolate PostgreSQL tests from the developer's review queue."""

import os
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
