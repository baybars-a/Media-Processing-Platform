"""Integration fixtures: real Postgres/Redis/MinIO via testcontainers, real
Alembic migrations, and a real Celery worker subprocess for end-to-end tests.

Import discipline: nothing from media_platform.api/worker is imported at
module level — settings are cached at first use, so the container URLs must be
in the environment first.
"""

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.integration


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def infra() -> Iterator[dict[str, str]]:
    from testcontainers.minio import MinioContainer
    from testcontainers.postgres import PostgresContainer
    from testcontainers.redis import RedisContainer

    with (
        PostgresContainer("postgres:16-alpine", driver="psycopg") as pg,
        RedisContainer("redis:7-alpine") as rd,
        MinioContainer("minio/minio:latest") as mn,
    ):
        minio_url = f"http://{mn.get_container_host_ip()}:{mn.get_exposed_port(9000)}"
        env = {
            "DATABASE_URL": pg.get_connection_url(),
            "REDIS_URL": f"redis://{rd.get_container_host_ip()}:{rd.get_exposed_port(6379)}/0",
            "OBJECT_STORAGE_ENDPOINT": minio_url,
            "OBJECT_STORAGE_PUBLIC_ENDPOINT": minio_url,
            "OBJECT_STORAGE_ACCESS_KEY": mn.access_key,
            "OBJECT_STORAGE_SECRET_KEY": mn.secret_key,
            "OBJECT_STORAGE_BUCKET": "media",
            "OBJECT_STORAGE_CREATE_BUCKET": "true",
            "JWT_SECRET": "integration-test-secret-0123456789abcdef",
            "ENVIRONMENT": "test",
            "LOG_JSON": "false",
            # tiny keeps the Whisper download/inference fast in tests and CI.
            "WHISPER_MODEL_SIZE": "tiny",
            # No per-worker HTTP metrics server in tests (port collisions).
            "WORKER_METRICS_PORT": "0",
            # The whole suite authenticates from one address, so the production
            # limit would throttle the tests rather than the thing it guards.
            # The limiter's policy is unit-tested; test_rate_limit_flow.py
            # covers its Redis mechanics against a real server.
            "AUTH_RATE_LIMIT_PER_MINUTE": "10000",
        }
        os.environ.update(env)

        from media_platform.core.config import get_settings
        from media_platform.db.session import dispose_engine

        get_settings.cache_clear()
        dispose_engine()

        from alembic import command
        from alembic.config import Config

        command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")

        yield env


@pytest.fixture
def client(infra: dict[str, str]):
    from fastapi.testclient import TestClient

    from media_platform.api.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def worker(infra: dict[str, str]) -> Iterator[None]:
    """A real `celery worker` subprocess consuming every queue.

    Threads pool with concurrency=4 on purpose: parallel sibling tasks are
    what exposed the derived-job-status lost update, so the end-to-end test
    must keep running concurrently. (Also the only pool besides solo that
    works on Windows.)"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_DIR / "src")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "media_platform.worker.celery_app:celery_app",
            "worker",
            "-Q",
            "media,transcription,analysis,default",
            "--pool=threads",
            "--concurrency=4",
            "--loglevel=WARNING",
        ],
        cwd=BACKEND_DIR,
        env=env,
    )

    from media_platform.worker.celery_app import celery_app

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"celery worker exited early with {proc.returncode}")
        if celery_app.control.ping(timeout=1.0):
            break
    else:
        proc.terminate()
        raise RuntimeError("celery worker never became ready")

    yield
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
