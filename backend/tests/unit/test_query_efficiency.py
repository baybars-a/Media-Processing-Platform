"""Query counts on the endpoints the dashboard polls.

Lazy loading is the right default for correctness and the wrong one on a
polling loop: cost becomes proportional to the rows returned, and nothing about
the code looks wrong. These tests assert the SHAPE of the access — a fixed
number of round trips — rather than a latency number, so they are deterministic
and never become flaky benchmarks.

The dashboard polls GET /v1/videos/{id}/jobs every 2s per open video, so one
extra query per job is one extra query per job, per two seconds, per viewer.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Select, event, select
from sqlalchemy.orm import Session, selectinload

from media_platform.models.enums import TaskStatus, VideoStatus
from media_platform.models.job import Job
from media_platform.models.user import User
from media_platform.models.video import Video
from media_platform.schemas.jobs import JobRead
from media_platform.services import access
from media_platform.services.job_service import JobService

JOB_COUNT = 4
TASKS_PER_JOB = 7


@contextmanager
def counted(session: Session) -> Iterator[list[str]]:
    """Record every statement the session issues inside the block."""
    statements: list[str] = []

    def before_cursor_execute(*args: Any) -> None:
        statements.append(args[2])

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def jobs_of(video_id: UUID) -> Select[tuple[Job]]:
    return select(Job).where(Job.video_id == video_id).order_by(Job.created_at.desc())


@pytest.fixture
def video_id(session: Session, user: User) -> UUID:
    """A video re-run several times — the shape where a per-job query costs
    something. Returns the id, not the instance: handing back an expired ORM
    object would make the test's own dereference show up in the count."""
    video = Video(
        owner_id=user.id,
        original_filename="demo.mp4",
        storage_key="raw/history/original.mp4",
        size_bytes=1024,
        content_type="video/mp4",
    )
    session.add(video)
    session.flush()

    service = JobService(session)
    for _ in range(JOB_COUNT):
        video.status = VideoStatus.UPLOADED
        job, _ = service.create_job_for_video(video)
        for task in job.tasks:
            task.status = TaskStatus.SUCCEEDED
        service.resync_job(job.id)

    session.flush()
    session.expire_all()
    return video.id


def test_listing_a_videos_jobs_does_not_scale_with_job_count(
    session: Session, video_id: UUID
) -> None:
    """Regression: reading `video.jobs` and letting each JobRead touch
    `job.tasks` is 1+N. selectinload collapses every job's tasks into one
    additional round trip, whatever the job count."""
    with counted(session) as statements:
        jobs = list(session.scalars(jobs_of(video_id).options(selectinload(Job.tasks))))
        rendered = [JobRead.from_job(job) for job in jobs]

    assert len(rendered) == JOB_COUNT
    assert all(len(view.tasks) == TASKS_PER_JOB for view in rendered)
    # One query for the jobs, one for all of their tasks. Not one per job.
    assert len(statements) == 2, statements


def test_lazy_loading_would_have_cost_one_query_per_job(session: Session, video_id: UUID) -> None:
    """The counter-example, kept so the number above means something: without
    eager loading the identical render issues a query per job."""
    with counted(session) as statements:
        jobs = list(session.scalars(jobs_of(video_id)))
        [JobRead.from_job(job) for job in jobs]

    assert len(jobs) == JOB_COUNT
    assert len(statements) == 1 + JOB_COUNT, statements


def test_fetching_one_job_eager_loads_its_tasks(
    session: Session, user: User, video_id: UUID
) -> None:
    """GET /v1/jobs/{id} is the job-polling endpoint; rendering its per-task
    breakdown must not cost an extra round trip."""
    job_id = session.scalars(jobs_of(video_id)).first().id  # type: ignore[union-attr]
    session.expire_all()
    owner = session.get(User, user.id)
    assert owner is not None

    with counted(session) as statements:
        job = access.owned_job(session, owner=owner, job_id=job_id)
        JobRead.from_job(job)

    # job, its tasks, and the ownership check's video read. Nothing per task.
    assert len(statements) == 3, statements
