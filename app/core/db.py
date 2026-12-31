from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Annotated

import psycopg
from fastapi import Depends
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

SessionFactory = Callable[[], Session]


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        # Errors reach the logs: never with what a student wrote (AGENTS.md VI).
        hide_parameters=True,
    )
    event.listen(engine, "handle_error", _keep_only_the_primary_message)
    return engine


def _keep_only_the_primary_message(context: ExceptionContext) -> None:
    """PostgreSQL adds the row to its message ("Failing row contains (...)"), which
    `hide_parameters` does not hide."""
    error = context.original_exception
    primary = error.diag.message_primary if isinstance(error, psycopg.Error) else None
    if not primary:
        return
    full = str(error)
    error.args = (primary,)
    if context.sqlalchemy_exception is not None:
        [message] = context.sqlalchemy_exception.args
        context.sqlalchemy_exception.args = (message.replace(full, primary),)


@lru_cache
def _default_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_session_factory() -> SessionFactory:
    """Factory for sessions outside the request (background processing, allowance).

    Overridden in tests so background work sees the test transaction.
    """
    return _default_session_factory()


def get_session(
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# scope="function" commits before the response is sent, not after.
DbSession = Annotated[Session, Depends(get_session, scope="function")]
SessionFactoryDep = Annotated[SessionFactory, Depends(get_session_factory)]


def database_is_reachable() -> bool:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("select 1"))
        return True
    except Exception:
        return False
