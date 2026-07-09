from media_platform.models.enums import TaskName, TaskStatus
from media_platform.models.task import Task
from media_platform.services import pipeline


def tasks_with(**statuses: TaskStatus) -> list[Task]:
    return [
        Task(name=name, status=statuses.get(name.value, TaskStatus.PENDING)) for name in TaskName
    ]


def test_every_task_has_a_queue_and_route() -> None:
    assert set(pipeline.QUEUE_FOR_TASK) == set(TaskName)
    assert {"media", "transcription", "analysis"} == pipeline.QUEUES


def test_dag_is_acyclic_and_reaches_all_tasks() -> None:
    # Kahn's: if topological ordering consumes every node, there is no cycle.
    remaining = dict(pipeline.DEPENDENCIES)
    resolved: set[TaskName] = set()
    while remaining:
        ready = [n for n, deps in remaining.items() if deps <= resolved]
        assert ready, f"cycle detected among {set(remaining)}"
        for n in ready:
            resolved.add(n)
            del remaining[n]
    assert resolved == set(TaskName)


def test_initially_only_probe_is_ready() -> None:
    ready = pipeline.ready_tasks(tasks_with())
    assert [t.name for t in ready] == [TaskName.PROBE]


def test_probe_success_unblocks_three_tasks() -> None:
    ready = pipeline.ready_tasks(tasks_with(probe=TaskStatus.SUCCEEDED))
    assert {t.name for t in ready} == {
        TaskName.TRANSCODE,
        TaskName.THUMBNAIL,
        TaskName.EXTRACT_AUDIO,
    }


def test_transcribe_success_unblocks_analysis_pair() -> None:
    ready = pipeline.ready_tasks(
        tasks_with(
            probe=TaskStatus.SUCCEEDED,
            transcode=TaskStatus.SUCCEEDED,
            thumbnail=TaskStatus.SUCCEEDED,
            extract_audio=TaskStatus.SUCCEEDED,
            transcribe=TaskStatus.SUCCEEDED,
        )
    )
    assert {t.name for t in ready} == {TaskName.GENERATE_CAPTIONS, TaskName.DETECT_HIGHLIGHTS}


def test_queued_tasks_are_not_re_dispatched() -> None:
    ready = pipeline.ready_tasks(
        tasks_with(probe=TaskStatus.SUCCEEDED, transcode=TaskStatus.QUEUED)
    )
    assert TaskName.TRANSCODE not in {t.name for t in ready}


def test_transitive_dependents_of_extract_audio() -> None:
    assert pipeline.transitive_dependents(TaskName.EXTRACT_AUDIO) == {
        TaskName.TRANSCRIBE,
        TaskName.GENERATE_CAPTIONS,
        TaskName.DETECT_HIGHLIGHTS,
    }


def test_probe_failure_would_cancel_everything() -> None:
    assert pipeline.transitive_dependents(TaskName.PROBE) == set(TaskName) - {TaskName.PROBE}
