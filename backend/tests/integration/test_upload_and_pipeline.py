"""The Milestone 2 exit criterion, as a test: upload bytes to a presigned URL,
complete, and watch the job run queued -> running -> succeeded through a real
API, broker, worker, database, and object store."""

import time
from uuid import uuid4

import httpx

FAKE_VIDEO = b"\x00" * 4096  # placeholder pipeline never parses content


def register_and_login(client) -> dict[str, str]:
    email = f"user-{uuid4().hex[:10]}@example.com"
    client.post("/v1/auth/register", json={"email": email, "password": "s3cure-pass-123"})
    token = client.post(
        "/v1/auth/login", json={"email": email, "password": "s3cure-pass-123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def initiate_and_put(client, headers: dict[str, str]) -> str:
    r = client.post(
        "/v1/uploads",
        json={"filename": "demo.mp4", "size_bytes": len(FAKE_VIDEO), "content_type": "video/mp4"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    put = httpx.put(
        body["upload_url"], content=FAKE_VIDEO, headers={"Content-Type": "video/mp4"}, timeout=30
    )
    assert put.status_code == 200, put.text
    return str(body["video_id"])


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


def test_presigned_upload_then_full_pipeline(client, worker) -> None:
    headers = register_and_login(client)
    video_id = initiate_and_put(client, headers)

    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]

    # Poll like a real client until the job settles.
    deadline = time.monotonic() + 120
    job = None
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.5)

    assert job is not None and job["status"] == "succeeded", f"job never succeeded: {job}"
    assert job["progress"] == {"total_tasks": 7, "succeeded": 7, "failed": 0}
    assert all(t["status"] == "succeeded" and t["attempts"] == 1 for t in job["tasks"])

    video = client.get(f"/v1/videos/{video_id}", headers=headers).json()
    assert video["status"] == "ready"

    # Double-complete is a state conflict, not a crash.
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 409


def test_video_listing_pagination(client) -> None:
    headers = register_and_login(client)
    for _ in range(3):
        initiate_and_put(client, headers)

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
    video_id = initiate_and_put(client, owner)
    job_id = client.post(f"/v1/videos/{video_id}/complete", headers=owner).json()["job_id"]

    intruder = register_and_login(client)
    r = client.get(f"/v1/jobs/{job_id}", headers=intruder)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"
