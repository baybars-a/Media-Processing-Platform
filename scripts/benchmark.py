"""Load benchmark against a running stack: N concurrent 60-second 720p videos
through the full 7-stage pipeline, measured from the outside like a client.

Reports (markdown table, honest numbers only):
  - upload throughput over the presigned PUT path
  - queue wait (probe queued -> started: dispatch + broker + pickup latency)
  - per-stage processing durations (from the API's task timestamps)
  - end-to-end pipeline duration per video (avg / p95)
  - sustained throughput in jobs/min, measured under the DEFAULT back-pressure
    config (submissions respect the per-user active-job cap, as a real client
    must)

Usage: python scripts/benchmark.py [--api http://localhost:8000] [--jobs 10]
"""

import argparse
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import httpx

MAX_ACTIVE = 5  # default max_active_jobs_per_user; the client paces itself
TERMINAL = {"succeeded", "failed", "cancelled"}
STAGES = [
    "probe", "transcode", "thumbnail", "extract_audio",
    "transcribe", "generate_captions", "detect_highlights",
]  # fmt: skip


def make_video(dest: Path) -> None:
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is required on the host to synthesize the benchmark video")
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


def ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--jobs", type=int, default=10)
    args = parser.parse_args()
    client = httpx.Client(base_url=args.api, timeout=60)

    with tempfile.TemporaryDirectory() as tmp:
        video_path = Path(tmp) / "bench.mp4"
        print("synthesizing 60s 720p benchmark video...")
        make_video(video_path)
        payload = video_path.read_bytes()
    size_mb = len(payload) / (1 << 20)
    print(f"payload: {size_mb:.1f} MiB x {args.jobs} jobs\n")

    email = f"bench-{uuid.uuid4().hex[:8]}@example.com"
    client.post("/v1/auth/register", json={"email": email, "password": "bench-pass-12345"})
    token = client.post(
        "/v1/auth/login", json={"email": email, "password": "bench-pass-12345"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    job_ids: list[str] = []
    put_seconds: list[float] = []
    bench_start = time.monotonic()

    def active_jobs() -> int:
        done = sum(
            1
            for job_id in job_ids
            if client.get(f"/v1/jobs/{job_id}", headers=headers).json()["status"] in TERMINAL
        )
        return len(job_ids) - done

    for n in range(args.jobs):
        # Pace submissions like a real client must: the API enforces a
        # per-user active-job cap (429 otherwise).
        while active_jobs() >= MAX_ACTIVE:
            time.sleep(1.0)

        r = client.post(
            "/v1/uploads",
            json={"filename": f"bench-{n}.mp4", "size_bytes": len(payload), "content_type": "video/mp4"},
            headers=headers,
        )
        body = r.json()
        started = time.monotonic()
        put = httpx.put(
            body["upload_url"], content=payload, headers={"Content-Type": "video/mp4"}, timeout=300
        )
        assert put.status_code == 200, put.text
        put_seconds.append(time.monotonic() - started)

        r = client.post(f"/v1/videos/{body['video_id']}/complete", headers=headers)
        assert r.status_code == 202, r.text
        job_ids.append(r.json()["job_id"])
        print(f"  submitted job {n + 1}/{args.jobs}")

    print("\nwaiting for all jobs to settle...")
    jobs: dict[str, dict] = {}
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline and len(jobs) < len(job_ids):
        for job_id in job_ids:
            if job_id in jobs:
                continue
            job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
            if job["status"] in TERMINAL:
                jobs[job_id] = job
                print(f"  settled {len(jobs)}/{len(job_ids)} ({job['status']})")
        time.sleep(1.0)
    makespan = time.monotonic() - bench_start

    failed = [j for j in jobs.values() if j["status"] != "succeeded"]
    pipeline_secs: list[float] = []
    queue_waits: list[float] = []
    stage_secs: dict[str, list[float]] = {s: [] for s in STAGES}
    for job in jobs.values():
        created, finished = ts(job["created_at"]), ts(job["finished_at"])
        if created and finished:
            pipeline_secs.append((finished - created).total_seconds())
        for task in job["tasks"]:
            queued, started, done = ts(task["queued_at"]), ts(task["started_at"]), ts(task["finished_at"])
            if queued and started:
                queue_waits.append((started - queued).total_seconds())
            if started and done:
                stage_secs[task["name"]].append((done - started).total_seconds())

    def avg(xs: list[float]) -> float:
        return statistics.mean(xs) if xs else 0.0

    p95 = (
        sorted(pipeline_secs)[max(0, round(0.95 * len(pipeline_secs)) - 1)]
        if pipeline_secs
        else 0.0
    )

    print("\n## Benchmark results\n")
    print(f"{args.jobs} x {size_mb:.1f} MiB (60s 720p) videos, submissions paced by the")
    print(f"default per-user cap of {MAX_ACTIVE} active jobs; default compose stack.\n")
    print("| Metric | Result |")
    print("|---|---|")
    print(f"| Jobs succeeded | {len(jobs) - len(failed)}/{args.jobs} |")
    print(f"| Upload throughput (presigned PUT) | {size_mb / avg(put_seconds):.0f} MiB/s |")
    print(f"| Queue wait (dispatch -> worker pickup, avg) | {avg(queue_waits) * 1000:.0f} ms |")
    print(f"| End-to-end pipeline per video (avg / p95) | {avg(pipeline_secs):.1f} s / {p95:.1f} s |")
    print(f"| Sustained throughput | {len(jobs) * 60 / makespan:.1f} jobs/min |")
    print(f"| Total makespan for {args.jobs} jobs | {makespan:.0f} s |")
    for stage in STAGES:
        print(f"| Stage: {stage} (avg) | {avg(stage_secs[stage]):.2f} s |")
    if failed:
        print(f"\nFAILED JOBS: {[j['id'] for j in failed]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
