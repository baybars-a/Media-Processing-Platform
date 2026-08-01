"""Listing semantics: keyset pagination and the status filter.

The route handler is called directly rather than over HTTP. It is a plain
function of (user, session, limit, cursor, status), so calling it exercises the
real query construction — cursor encoding, ordering, filtering — without
needing a live server, while FastAPI's own layer (validation, serialisation) is
covered by the integration suite.
"""

from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from media_platform.api.v1.videos import list_videos
from media_platform.db.base import utcnow
from media_platform.models.enums import VideoStatus
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.services.exceptions import InvalidCursorError


@pytest.fixture
def library(session: Session, user: User) -> list[Video]:
    """Five videos, distinct creation times, mixed states."""
    base = utcnow()
    states = [
        VideoStatus.READY,
        VideoStatus.FAILED,
        VideoStatus.READY,
        VideoStatus.PROCESSING,
        VideoStatus.UPLOADED,
    ]
    videos = []
    for index, status in enumerate(states):
        video = Video(
            owner_id=user.id,
            original_filename=f"clip-{index}.mp4",
            storage_key=f"raw/clip-{index}/original.mp4",
            size_bytes=1024,
            content_type="video/mp4",
            status=status,
            created_at=base - timedelta(minutes=index),
        )
        session.add(video)
        videos.append(video)
    session.flush()
    return videos


def _list(session: Session, user: User, **kwargs: object) -> object:
    defaults: dict[str, object] = {"limit": 20, "cursor": None, "status_filter": None}
    return list_videos(user=user, db=session, **{**defaults, **kwargs})  # type: ignore[arg-type]


def test_lists_newest_first(session: Session, user: User, library: list[Video]) -> None:
    page = _list(session, user)

    assert [item.original_filename for item in page.items] == [  # type: ignore[attr-defined]
        f"clip-{i}.mp4" for i in range(5)
    ]
    assert page.next_cursor is None  # type: ignore[attr-defined]


def test_status_filter_narrows_the_result(
    session: Session, user: User, library: list[Video]
) -> None:
    page = _list(session, user, status_filter=VideoStatus.READY)

    assert {item.status for item in page.items} == {VideoStatus.READY}  # type: ignore[attr-defined]
    assert len(page.items) == 2  # type: ignore[attr-defined]


def test_status_filter_matching_nothing_returns_an_empty_page(
    session: Session, user: User, library: list[Video]
) -> None:
    page = _list(session, user, status_filter=VideoStatus.PENDING_UPLOAD)

    assert page.items == []  # type: ignore[attr-defined]
    assert page.next_cursor is None  # type: ignore[attr-defined]


def test_soft_deleted_videos_are_never_listed(
    session: Session, user: User, library: list[Video]
) -> None:
    library[0].deleted_at = utcnow()
    session.flush()

    page = _list(session, user)

    assert len(page.items) == 4  # type: ignore[attr-defined]
    assert all(item.id != library[0].id for item in page.items)  # type: ignore[attr-defined]


def test_another_users_library_is_not_visible(session: Session, library: list[Video]) -> None:
    intruder = User(email="intruder@example.com", password_hash="x")
    session.add(intruder)
    session.flush()

    assert _list(session, intruder).items == []  # type: ignore[attr-defined]


class TestPagination:
    def test_cursor_walks_every_row_exactly_once(
        self, session: Session, user: User, library: list[Video]
    ) -> None:
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(len(library)):
            page = _list(session, user, limit=2, cursor=cursor)
            seen.extend(item.original_filename for item in page.items)  # type: ignore[attr-defined]
            cursor = page.next_cursor  # type: ignore[attr-defined]
            if cursor is None:
                break

        assert seen == [f"clip-{i}.mp4" for i in range(5)]
        assert len(seen) == len(set(seen))  # no row served twice
        assert cursor is None

    def test_the_filter_carries_across_pages(
        self, session: Session, user: User, library: list[Video]
    ) -> None:
        """A cursor is a position, not a query: the caller must resend the
        filter, and doing so must keep the paging consistent."""
        first = _list(session, user, limit=1, status_filter=VideoStatus.READY)
        assert first.next_cursor is not None  # type: ignore[attr-defined]

        second = _list(
            session,
            user,
            limit=1,
            cursor=first.next_cursor,  # type: ignore[attr-defined]
            status_filter=VideoStatus.READY,
        )

        assert second.items[0].id != first.items[0].id  # type: ignore[attr-defined]
        assert second.items[0].status is VideoStatus.READY  # type: ignore[attr-defined]

    def test_a_malformed_cursor_is_rejected_as_a_cursor_problem(
        self, session: Session, user: User
    ) -> None:
        """Regression: this used to raise UploadValidationError, telling a
        paging client that its upload was invalid."""
        with pytest.raises(InvalidCursorError):
            _list(session, user, cursor="not-base64-at-all!!")
