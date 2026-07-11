"""Kill-a-worker demo: proof of fault tolerance, live.

    1. Upload a ~60s video and start the pipeline.
    2. The moment a media task is RUNNING, `docker compose kill` its worker.
    3. Restart the worker. The unacked message is redelivered after the Redis
       visibility timeout; JobService treats the redelivery as a takeover
       (attempt #2) because the row is still RUNNING.
    4. The job finishes successfully. Nothing was lost.

Requires: the compose stack running with a short visibility timeout
(CELERY_VISIBILITY_TIMEOUT_SECONDS=60, the docker-compose.yml dev default)
and ffmpeg on the host to synthesize the demo video.

Usage: python scripts/chaos_demo.py [--api http://localhost:8000]
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]


def sh(*cmd: str) -> None:
    print(f"$ {' '.join(cmd)}")
    subprocess.run(cmd, check=True, cwd=REPO)  # noqa: S603


def make_demo_video(dest: Path) -> None:
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is required on the host to synthesize the demo video")
    subprocess.run(  # noqa: S603
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=duration=60:size=1280x720:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=60",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(dest),
        ],
        check=True,
    )  # fmt: skip


def main() -> int:  # noqa: PLR0915
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument(
        "--kill-command",
        default="docker compose kill worker-media",
        help="how to kill the media worker (e.g. kubectl -n media-platform "
        "delete pod -l app=worker-media --wait=false)",
    )
    parser.add_argument(
        "--revive-command",
        default="docker compose up -d worker-media",
        help="how to bring it back; pass '' when the orchestrator does it "
        "automatically (Kubernetes recreates deleted pods)",
    )
    args = parser.parse_args()
    client = httpx.Client(base_url=args.api, timeout=30)

    with tempfile.TemporaryDirectory() as tmp:
        video_path = Path(tmp) / "long.mp4"
        print("synthesizing 60s demo video...")
        make_demo_video(video_path)
        payload = video_path.read_bytes()

        email = f"chaos-{uuid.uuid4().hex[:8]}@example.com"
        client.post("/v1/auth/register", json={"email": email, "password": "chaos-demo-pass-1"})
        token = client.post(
            "/v1/auth/login", json={"email": email, "password": "chaos-demo-pass-1"}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        r = client.post(
            "/v1/uploads",
            json={"filename": "long.mp4", "size_bytes": len(payload), "content_type": "video/mp4"},
            headers=headers,
        )
        body = r.json()
        httpx.put(
            body["upload_url"], content=payload, headers={"Content-Type": "video/mp4"}, timeout=300
        )
        video_id = body["video_id"]
        job_id = client.post(f"/v1/videos/{video_id}/complete", headers=headers).json()["job_id"]
        print(f"job {job_id} started")

    # Wait for a media-queue task to be mid-flight, then pull the plug.
    victim = None
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and victim is None:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        for t in job["tasks"]:
            if t["status"] == "running" and t["name"] in ("transcode", "thumbnail", "extract_audio"):
                victim = t["name"]
                break
        time.sleep(0.2)
    if victim is None:
        sys.exit("never caught a media task running — try again")

    print(f"\n>>> '{victim}' is RUNNING on worker-media. Killing the worker NOW. <<<")
    sh(*args.kill_command.split())
    time.sleep(2)
    if args.revive_command.strip():
        print(">>> reviving worker-media; redelivery arrives after the visibility timeout <<<\n")
        sh(*args.revive_command.split())
    else:
        print(">>> orchestrator will recreate the worker on its own <<<\n")

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        line = " ".join(
            f"{t['name']}={t['status']}(a{t['attempts']})" for t in job["tasks"]
        )
        print(f"  {job['status']:<9} {line}")
        if job["status"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(5)

    if job["status"] != "succeeded":
        print(f"\nDEMO FAILED: {job}")
        return 1

    retried = [t["name"] for t in job["tasks"] if t["attempts"] > 1]
    print("\nCHAOS DEMO PASSED")
    if retried:
        print(f"worker was killed mid-'{victim}'; task(s) {retried} recovered on attempt 2;")
        print("job completed with zero data loss. This is acks_late + idempotent tasks +")
        print("DB-backed state (ADR-0002/0004) doing their job.")
    else:
        print(f"worker received SIGTERM mid-'{victim}' and its warm shutdown finished the")
        print("in-flight work before exiting — graceful shutdown did its job; no retry was")
        print("even needed. Use a hard kill (SIGKILL / --grace-period=0) to see takeover.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
