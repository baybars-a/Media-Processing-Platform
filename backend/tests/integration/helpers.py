"""Shared helpers for integration flows (imported via namespace package —
pythonpath includes the backend root)."""

import shutil
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sample.mp4"

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH (worker subprocess runs on the host)",
)


def register_and_login(client: Any) -> dict[str, str]:
    email = f"user-{uuid4().hex[:10]}@example.com"
    client.post("/v1/auth/register", json={"email": email, "password": "s3cure-pass-123"})
    token = client.post(
        "/v1/auth/login", json={"email": email, "password": "s3cure-pass-123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def initiate_and_put(client: Any, headers: dict[str, str], payload: bytes) -> str:
    r = client.post(
        "/v1/uploads",
        json={"filename": "demo.mp4", "size_bytes": len(payload), "content_type": "video/mp4"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    put = httpx.put(
        body["upload_url"], content=payload, headers={"Content-Type": "video/mp4"}, timeout=60
    )
    assert put.status_code == 200, put.text
    return str(body["video_id"])


def wait_for_job(client: Any, headers: dict[str, str], job_id: str, timeout: float = 180.0) -> Any:
    deadline = time.monotonic() + timeout
    job = None
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.5)
    raise AssertionError(f"job never settled: {job}")


def complete_and_wait(
    client: Any, headers: dict[str, str], video_id: str, timeout: float = 180.0
) -> Any:
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 202, r.text
    return wait_for_job(client, headers, r.json()["job_id"], timeout)
