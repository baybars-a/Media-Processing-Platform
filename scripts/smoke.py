"""End-to-end smoke test against a running stack (docker compose up).

Two acts:
  1. A real video: register -> presigned upload -> pipeline -> downloadable
     compressed video, thumbnail, and extracted audio.
  2. A corrupt file: probe rejects it, downstream tasks are cancelled, the
     job fails cleanly with the ffprobe error preserved.

Usage: python scripts/smoke.py [--api http://localhost:8000]
"""

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

FIXTURE = Path(__file__).resolve().parents[1] / "backend" / "tests" / "fixtures" / "sample.mp4"


def login(client: httpx.Client) -> dict[str, str]:
    email = f"smoke-{uuid.uuid4().hex[:8]}@example.com"
    password = "smoke-test-password-1"
    r = client.post("/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    token = client.post("/v1/auth/login", json={"email": email, "password": password}).json()[
        "access_token"
    ]
    print(f"registered + logged in as {email}")
    return {"Authorization": f"Bearer {token}"}


def upload(client: httpx.Client, headers: dict[str, str], payload: bytes, name: str) -> str:
    r = client.post(
        "/v1/uploads",
        json={"filename": name, "size_bytes": len(payload), "content_type": "video/mp4"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    put = httpx.put(
        body["upload_url"], content=payload, headers={"Content-Type": "video/mp4"}, timeout=120
    )
    assert put.status_code == 200, f"presigned PUT failed: {put.status_code} {put.text}"
    return str(body["video_id"])


def run_job(client: httpx.Client, headers: dict[str, str], video_id: str, timeout: float) -> dict:
    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    print(f"job {job_id} accepted (202)")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        done, total = job["progress"]["succeeded"], job["progress"]["total_tasks"]
        print(f"  status={job['status']:<9} tasks {done}/{total}")
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(1.0)
    raise AssertionError("job never settled")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    client = httpx.Client(base_url=args.api, timeout=30)
    ready = client.get("/readyz").json()
    print(f"readyz: {ready}")
    assert ready["status"] == "ready", "stack is not ready"
    headers = login(client)

    print("\n--- act 1: a real video ---")
    video_id = upload(client, headers, FIXTURE.read_bytes(), "sample.mp4")
    job = run_job(client, headers, video_id, args.timeout)
    assert job["status"] == "succeeded", job

    video = client.get(f"/v1/videos/{video_id}", headers=headers).json()
    print(f"video ready, probed duration: {video['duration_seconds']}s")

    assets = client.get(f"/v1/videos/{video_id}/assets", headers=headers).json()
    blobs: dict[str, bytes] = {}
    for asset in assets:
        dl = client.get(f"/v1/assets/{asset['id']}/download", headers=headers).json()
        blob = httpx.get(dl["download_url"], timeout=60)
        assert blob.status_code == 200 and len(blob.content) == asset["size_bytes"]
        blobs[asset["kind"]] = blob.content
        print(f"  asset {asset['kind']:<17} {asset['size_bytes']:>9} bytes  downloaded OK")
    assert {a["kind"] for a in assets} == {
        "compressed_video", "thumbnail", "audio", "transcript", "captions", "highlights",
    }
    transcript = json.loads(blobs["transcript"])
    print(
        f"transcript: language={transcript['language']}, "
        f"{len(transcript['segments'])} segments "
        "(sine-tone fixture => empty speech is expected)"
    )
    print(f"captions head: {blobs['captions'].decode('utf-8').splitlines()[0]}")
    print(f"highlights: {len(json.loads(blobs['highlights']))} detected")

    print("\n--- act 2: a corrupt file ---")
    bad_id = upload(client, headers, b"\x00" * 4096, "garbage.mp4")
    job = run_job(client, headers, bad_id, args.timeout)
    assert job["status"] == "failed", job
    probe = next(t for t in job["tasks"] if t["name"] == "probe")
    cancelled = [t["name"] for t in job["tasks"] if t["status"] == "cancelled"]
    print(f"probe failed as designed: {probe['error'][:80]}...")
    print(f"downstream cancelled: {', '.join(sorted(cancelled))}")

    print("\nSMOKE TEST PASSED: real video processed, corrupt video rejected cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
