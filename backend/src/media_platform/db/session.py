"""Engine and session factory, created lazily.

Lazy for two reasons: importing any module must not connect to a database
(tests configure their own engine), and Celery's prefork workers must not
inherit a connection pool across fork — each process builds its own engine on
first use (see worker/celery_app.py signal handling).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.orm import Session, sessionmaker

from media_platform.core.config import Settings, get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def _connect_args(settings: Settings) -> dict[str, Any]:
    """A connect deadline, expressed in the driver's own dialect.

    Without this, libpq waits forever when the server's host accepts the route
    but never answers the SYN — the failure mode a refused connection hides.
    SQLite (unit tests) has no such parameter and needs none.
    """
    if not make_url(settings.database_url).drivername.startswith("postgresql"):
        return {}
    return {"connect_timeout": settings.database_connect_timeout_seconds}


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args=_connect_args(settings),
        )
    return _engine


@contextmanager
def probe_connection() -> Iterator[Connection]:
    """A connection for health checks and metric scrapes, bounded end to end.

    `connect_timeout` bounds establishing the connection; `SET LOCAL
    statement_timeout` bounds the queries run over it. LOCAL (not SESSION) is
    deliberate: the setting reverts when this transaction ends, so returning
    the connection to the shared pool cannot leak a short timeout onto the next
    borrower — which would silently abort legitimate application queries.
    """
    timeout_ms = int(get_settings().database_probe_timeout_ms)
    with get_engine().connect() as conn:
        if conn.dialect.name == "postgresql":
            # Interpolated, not bound: SET does not accept bind parameters. The
            # value is an int from settings, never client input.
            conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
        yield conn


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _session_factory


def dispose_engine() -> None:
    """Drop the pool (post-fork in Celery workers, or on shutdown)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


@contextmanager
def session_scope() -> Iterator[Session]:
    """Unit-of-work: commit on success, rollback on any exception."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
