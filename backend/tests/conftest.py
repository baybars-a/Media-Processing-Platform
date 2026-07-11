"""Shared unit-test fixtures: in-memory SQLite, no I/O, no Docker.

SQLite differs from Postgres (no FOR UPDATE, no native enums) — acceptable for
service-logic tests because correctness under real Postgres is covered by the
integration suite (tests/integration, `pytest -m integration`).
"""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from media_platform.core.config import get_settings
from media_platform.db.base import Base
from media_platform.models.enums import VideoStatus
from media_platform.models.user import User
from media_platform.models.video import Video

# Settings are read inside services (e.g. back-pressure caps); the only
# required field is the JWT secret, so provide one before any test runs.
os.environ.setdefault("JWT_SECRET", "unit-test-secret-0123456789abcdef012345")
get_settings.cache_clear()


@pytest.fixture
def settings_override(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Set env vars through this, then get_settings() reflects them for the
    duration of the test (cache cleared on both sides)."""
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def user(session: Session) -> User:
    u = User(email="owner@example.com", password_hash="x")
    session.add(u)
    session.flush()
    return u


@pytest.fixture
def uploaded_video(session: Session, user: User) -> Video:
    video = Video(
        owner_id=user.id,
        original_filename="demo.mp4",
        storage_key="raw/test/original.mp4",
        size_bytes=1024,
        content_type="video/mp4",
        status=VideoStatus.UPLOADED,
    )
    session.add(video)
    session.flush()
    return video
