"""Milestone 2+3 exit criteria as tests: a real video goes in through a
presigned URL and comes out the other end as downloadable assets; a corrupt
file fails cleanly at probe with downstream tasks cancelled.

Requires ffmpeg on the host (the Celery worker subprocess runs here); CI
installs it, and the tests skip with a clear message when it is missing.
"""

import json
import shutil
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sample.mp4"

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH (worker subprocess runs on the host)",
)


def register_and_login(client) -> dict[str, str]:
    email = f"user-{uuid4().hex[:10]}@example.com"
    client.post("/v1/auth/register", json={"email": email, "password": "s3cure-pass-123"})
    token = client.post(
        "/v1/auth/login", json={"email": email, "password": "s3cure-pass-123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def initiate_and_put(client, headers: dict[str, str], payload: bytes) -> str:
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


def complete_and_wait(client, headers: dict[str, str], video_id: str, timeout: float = 180.0):
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    deadline = time.monotonic() + timeout
    job = None
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.5)
    raise AssertionError(f"job never settled: {job}")


def test_complete_before_upload_is_rejected(client) -> None:
    headers = register_and_login(client)
    r = client.post(
        "/v1/uploads",
        json={"filename": "demo.mp4", "size_bytes": 123, "content_type": "video/mp4"},
        headers=headers,
    )
    video_id = r.json()["video_id"]
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 422
    assert "no object found" in r.json()["error"]["message"]


@requires_ffmpeg
def test_real_video_produces_downloadable_assets(client, worker) -> None:
    headers = register_and_login(client)
    video_id = initiate_and_put(client, headers, FIXTURE.read_bytes())

    job = complete_and_wait(client, headers, video_id)
    assert job["status"] == "succeeded", job
    assert all(t["status"] == "succeeded" for t in job["tasks"])

    # Probe persisted the real duration.
    video = client.get(f"/v1/videos/{video_id}", headers=headers).json()
    assert video["status"] == "ready"
    assert video["duration_seconds"] == pytest.approx(3.0, abs=0.5)

    # The full asset set: ffmpeg outputs (M3) plus AI outputs (M4).
    assets = client.get(f"/v1/videos/{video_id}/assets", headers=headers).json()
    kinds = {a["kind"] for a in assets}
    assert kinds == {
        "compressed_video",
        "thumbnail",
        "audio",
        "transcript",
        "captions",
        "highlights",
    }
    assert all(a["size_bytes"] > 0 for a in assets)

    # And each asset is actually downloadable via its presigned URL.
    downloaded: dict[str, bytes] = {}
    for asset in assets:
        r = client.get(f"/v1/assets/{asset['id']}/download", headers=headers)
        assert r.status_code == 200
        blob = httpx.get(r.json()["download_url"], timeout=60)
        assert blob.status_code == 200
        assert len(blob.content) == asset["size_bytes"]
        downloaded[asset["kind"]] = blob.content

    # AI outputs are structurally sound. The fixture's audio is a sine tone,
    # so the transcript is expected to be empty — the pipeline must treat
    # speechless audio as success, not failure.
    transcript = json.loads(downloaded["transcript"])
    assert set(transcript) >= {"language", "text", "segments", "duration_seconds"}
    assert isinstance(transcript["segments"], list)
    assert downloaded["captions"].decode("utf-8").startswith("WEBVTT")
    assert isinstance(json.loads(downloaded["highlights"]), list)


@requires_ffmpeg
def test_corrupt_upload_fails_cleanly_at_probe(client, worker) -> None:
    headers = register_and_login(client)
    video_id = initiate_and_put(client, headers, b"\x00" * 4096)  # not a video

    job = complete_and_wait(client, headers, video_id)
    assert job["status"] == "failed"
    by_name = {t["name"]: t for t in job["tasks"]}
    assert by_name["probe"]["status"] == "failed"
    assert by_name["probe"]["error"]  # ffprobe's complaint is preserved
    # Everything downstream was cancelled, not left dangling.
    assert all(t["status"] == "cancelled" for name, t in by_name.items() if name != "probe")
    video = client.get(f"/v1/videos/{video_id}", headers=headers).json()
    assert video["status"] == "failed"

    # A failed video can be re-processed once fixed — but not while nothing
    # changed: completing again is still a 409 (upload already completed).
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 409


def test_video_listing_pagination(client) -> None:
    headers = register_and_login(client)
    for _ in range(3):
        initiate_and_put(client, headers, b"\x00" * 1024)

    r = client.get("/v1/videos?limit=2", headers=headers)
    assert r.status_code == 200
    page = r.json()
    assert len(page["items"]) == 2 and page["next_cursor"]

    r2 = client.get(f"/v1/videos?limit=2&cursor={page['next_cursor']}", headers=headers)
    ids_page1 = {v["id"] for v in page["items"]}
    ids_page2 = {v["id"] for v in r2.json()["items"]}
    assert ids_page1.isdisjoint(ids_page2)
    assert len(ids_page2) == 1


def test_cannot_read_foreign_job(client, worker) -> None:
    owner = register_and_login(client)
    video_id = initiate_and_put(client, owner, b"\x00" * 1024)
    job_id = client.post(f"/v1/videos/{video_id}/complete", headers=owner).json()["job_id"]

    intruder = register_and_login(client)
    r = client.get(f"/v1/jobs/{job_id}", headers=intruder)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"
