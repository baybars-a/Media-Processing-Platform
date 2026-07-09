"""End-to-end smoke test against a running stack (docker compose up).

Register -> login -> presigned upload -> complete -> poll job to a terminal
state. Exercises every service: API, Postgres, Redis, MinIO, and all three
worker queues.

Usage: python scripts/smoke.py [--api http://localhost:8000]
"""

import argparse
import sys
import time
import uuid

import httpx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--timeout", type=float, default=120.0)
    api = parser.parse_args()

    client = httpx.Client(base_url=api.api, timeout=30)
    email = f"smoke-{uuid.uuid4().hex[:8]}@example.com"
    password = "smoke-test-password-1"

    ready = client.get("/readyz").json()
    print(f"readyz: {ready}")
    assert ready["status"] == "ready", "stack is not ready"

    r = client.post("/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    token = client.post(
        "/v1/auth/login", json={"email": email, "password": password}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    print(f"registered + logged in as {email}")

    payload = b"\x00" * 65536
    r = client.post(
        "/v1/uploads",
        json={"filename": "smoke.mp4", "size_bytes": len(payload), "content_type": "video/mp4"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    upload = r.json()
    print(f"video_id={upload['video_id']}")

    put = httpx.put(
        upload["upload_url"],
        content=payload,
        headers={"Content-Type": "video/mp4"},
        timeout=60,
    )
    assert put.status_code == 200, f"presigned PUT failed: {put.status_code} {put.text}"
    print("uploaded bytes directly to object storage (API never saw them)")

    r = client.post(f"/v1/videos/{upload['video_id']}/complete", headers=headers)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    print(f"job {job_id} accepted (202)")

    deadline = time.monotonic() + api.timeout
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        done = job["progress"]["succeeded"]
        total = job["progress"]["total_tasks"]
        print(f"  status={job['status']:<9} tasks {done}/{total}")
        if job["status"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(1.0)

    if job["status"] != "succeeded":
        print(f"FAILED: {job}")
        return 1

    video = client.get(f"/v1/videos/{upload['video_id']}", headers=headers).json()
    assert video["status"] == "ready", video
    print(f"video status: {video['status']}")
    print("SMOKE TEST PASSED: upload -> queue -> workers -> succeeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
