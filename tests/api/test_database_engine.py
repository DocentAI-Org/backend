"""The engine's pool is explicit, and its errors never quote personal data."""

import traceback

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.db import get_engine


@pytest.fixture
def app_engine():
    get_engine.cache_clear()
    yield get_engine()
    get_engine().dispose()
    get_engine.cache_clear()


def test_the_pool_follows_the_settings(monkeypatch, app_engine) -> None:
    settings = get_settings()
    # Two deployments overlap for a moment within the 15 sessions of Supabase's pooler.
    assert 2 * (settings.db_pool_size + settings.db_max_overflow) < 15
    monkeypatch.setattr(settings, "db_pool_size", 2)
    monkeypatch.setattr(settings, "db_max_overflow", 1)
    monkeypatch.setattr(settings, "db_pool_timeout_seconds", 0.5)
    get_engine.cache_clear()

    pool = get_engine().pool

    assert pool.size() == 2  # type: ignore[attr-defined]
    assert (pool._max_overflow, pool._timeout) == (1, 0.5)  # type: ignore[attr-defined]


def test_database_errors_do_not_quote_what_was_stored(app_engine) -> None:
    # Apart from the statement: a traceback prints the source lines of the call.
    note = {"body": "Soy Lucas, lucas@example.org"}
    with app_engine.connect() as connection:
        connection.execute(
            text("create temp table notes (body text check (body = '')) on commit drop")
        )
        with pytest.raises(IntegrityError) as caught:
            connection.execute(text("insert into notes values (:body)"), note)

    printed = "".join(traceback.format_exception(caught.value))
    # Neither SQLAlchemy's parameters nor PostgreSQL's "Failing row contains (...)".
    assert "Lucas" not in printed and "example.org" not in printed
    assert "notes_body_check" in printed
