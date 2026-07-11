"""Milestone 5 flows over the real stack: cancellation + re-run, and the
dead-letter view after a permanent failure."""

from tests.integration.helpers import (
    FIXTURE,
    complete_and_wait,
    initiate_and_put,
    register_and_login,
    requires_ffmpeg,
    wait_for_job,
)


@requires_ffmpeg
def test_cancel_then_rerun(client, worker) -> None:
    headers = register_and_login(client)
    video_id = initiate_and_put(client, headers, FIXTURE.read_bytes())

    r = client.post(f"/v1/videos/{video_id}/complete", headers=headers)
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    # Cancel immediately — depending on timing the job lands cancelled, or it
    # was already past the point of no return and succeeds. Both are valid;
    # what must NEVER happen is a stuck job or a dangling task.
    r = client.post(f"/v1/jobs/{job_id}/cancel", headers=headers)
    assert r.status_code in (200, 409), r.text

    job = wait_for_job(client, headers, job_id)
    assert job["status"] in ("succeeded", "cancelled"), job

    video = client.get(f"/v1/videos/{video_id}", headers=headers).json()
    if job["status"] == "cancelled":
        # A cancelled upload is re-runnable, and no task is left dangling.
        assert video["status"] == "uploaded"
        assert all(t["status"] in ("succeeded", "cancelled") for t in job["tasks"])
    else:
        assert video["status"] == "ready"

    # Replay path: a fresh job over the same upload runs to success.
    r = client.post(f"/v1/videos/{video_id}/jobs", headers=headers)
    assert r.status_code == 202, r.text
    rerun = wait_for_job(client, headers, r.json()["job_id"])
    assert rerun["status"] == "succeeded", rerun


@requires_ffmpeg
def test_dead_letters_lists_failed_probe(client, worker) -> None:
    headers = register_and_login(client)
    video_id = initiate_and_put(client, headers, b"\x00" * 2048)  # not a video

    job = complete_and_wait(client, headers, video_id)
    assert job["status"] == "failed"

    r = client.get("/v1/jobs/dead-letters", headers=headers)
    assert r.status_code == 200
    mine = [e for e in r.json() if e["video_id"] == video_id]
    assert len(mine) == 1
    assert mine[0]["task_name"] == "probe"
    assert mine[0]["error"]
    assert mine[0]["attempts"] == 1

    # Dead letters are ownership-scoped like everything else.
    intruder = register_and_login(client)
    r = client.get("/v1/jobs/dead-letters", headers=intruder)
    assert all(e["video_id"] != video_id for e in r.json())
