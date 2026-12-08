"""v0.5 / G5: regression tests for the G4 Should items hardened in v0.5.

Covers:
- S1 ``submit`` vs ``shutdown`` TOCTOU: an accepted task can never be stranded PENDING.
- S3 ``bash_cancel`` returns the settled terminal status (not a stale ``running``).
- S4 backpressure-rejected tasks are terminal *and* visible to ``wait_for_any``.
- S6 bounded retention: ``_tasks`` / ``_completions`` cannot grow without bound.
- C1 CLI argument validation for the v0.4 knobs.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from mini_harness.tools import (
    BackgroundTaskManager,
    BackpressureError,
    TaskState,
    ToolRegistry,
    register_builtin_tools,
)
from mini_harness.tools.background import BackgroundTask


def _wait_until(predicate: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# --------------------------------------------------------------------------- S1
def test_submit_shutdown_race_never_strands_pending_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=2, workdir=tmp_path)
    original_put = manager._queue.put
    submit_entered = threading.Event()
    release_submit = threading.Event()

    def blocking_put(item: Any, block: bool = True, timeout: float | None = None) -> Any:
        if isinstance(item, BackgroundTask):
            submit_entered.set()
            assert release_submit.wait(5.0), "test failed to release the blocked submit"
        return original_put(item, block=block, timeout=timeout)

    monkeypatch.setattr(manager._queue, "put", blocking_put)
    submitted: dict[str, BackgroundTask] = {}

    def do_submit() -> None:
        submitted["task"] = manager.submit("echo race")

    submit_thread = threading.Thread(target=do_submit)
    submit_thread.start()
    assert submit_entered.wait(5.0), "submit never reached queue.put"
    shutdown_thread = threading.Thread(target=manager.shutdown, kwargs={"wait": True})
    shutdown_thread.start()
    # Deterministically let shutdown observe the in-flight submit, then release it.
    time.sleep(0.1)
    release_submit.set()
    submit_thread.join(timeout=10.0)
    shutdown_thread.join(timeout=10.0)

    assert not submit_thread.is_alive() and not shutdown_thread.is_alive()
    task = submitted["task"]
    # The regression: without the in-flight counter, shutdown drains the (empty)
    # queue and stops workers first, leaving this task PENDING forever.
    assert task.is_terminal, f"task stranded in {task.state.value!r}"
    assert task.state is TaskState.SUCCEEDED, task.state
    assert manager.active_count == 0


def test_shutdown_is_idempotent_and_rejects_late_submit(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=2, workdir=tmp_path)
    manager.shutdown()
    manager.shutdown()  # idempotent
    with pytest.raises(RuntimeError):
        manager.submit("echo late")


# --------------------------------------------------------------------------- S3
def test_bash_cancel_returns_settled_terminal_status(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=4, workdir=tmp_path)
    try:
        registry = ToolRegistry()
        register_builtin_tools(registry, tmp_path, background_manager=manager)
        ok, submitted = registry.execute("bash_background", {"command": "sleep 60"})
        assert ok and "task_id=" in submitted
        task_id = submitted.split("task_id=")[1].split()[0]
        assert _wait_until(
            lambda: manager.get(task_id) is not None
            and manager.get(task_id).state is TaskState.RUNNING  # type: ignore[union-attr]
        )

        ok, cancelled = registry.execute("bash_cancel", {"task_id": task_id})
        assert ok
        # Before the fix this returned ``status=running`` while the worker had not
        # yet published the terminal state; the tool now waits (bounded) to settle.
        assert "status=cancelled" in cancelled
        assert "cancel_requested=true" in cancelled
        assert manager.get(task_id).state is TaskState.CANCELLED  # type: ignore[union-attr]
        assert manager.active_count == 0
    finally:
        manager.shutdown()


# --------------------------------------------------------------------------- S4
def test_backpressure_rejection_is_notified_and_retrievable(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=1, workdir=tmp_path)
    try:
        first = manager.submit("sleep 0.6")
        assert _wait_until(lambda: first.state is TaskState.RUNNING)
        second = manager.submit("sleep 0.1")  # fills the single pending slot
        with pytest.raises(BackpressureError):
            manager.submit("echo rejected", block=False)

        rejected = [
            task
            for task in manager.results()
            if task.error == "background queue full (backpressure)"
        ]
        assert len(rejected) == 1
        assert rejected[0].is_terminal
        assert rejected[0]._event.is_set()  # consumers can wait on it
        # S4: the rejected task is published to the completion queue (not silent).
        notified = manager.wait_for_any(timeout=1.0)
        assert notified is not None and notified.task_id == rejected[0].task_id

        manager.cancel_all()
        manager.collect_all(timeout=10)
        assert second.is_terminal
    finally:
        manager.shutdown()


# --------------------------------------------------------------------------- S6
def test_retained_tasks_and_completions_are_bounded(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(
        max_concurrency=2, max_pending=4, workdir=tmp_path, max_retained_tasks=3
    )
    try:
        for idx in range(6):
            task = manager.submit(f"echo bounded_{idx}")
            manager.collect(task, timeout=10.0)
            assert task.state is TaskState.SUCCEEDED

        assert manager.completed_count == 6
        assert manager.stats()["retained_tasks"] <= 3
        assert len(manager.results()) <= 3
        stats = manager.stats()
        assert stats["completion_queue_depth"] <= 3
        assert stats["max_retained_tasks"] == 3

        drained = manager.drain_completions()
        assert len(drained) <= 3
        assert all(task.is_terminal for task in drained)
        assert manager.stats()["completion_queue_depth"] == 0
    finally:
        manager.shutdown()


def test_default_retention_keeps_completed_tasks(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=2, max_pending=4, workdir=tmp_path)
    try:
        tasks = [manager.submit(f"echo keep_{idx}") for idx in range(4)]
        manager.collect_all(timeout=10)
        assert all(task.state is TaskState.SUCCEEDED for task in tasks)
        assert len(manager.results()) == 4
        assert manager.get(tasks[0].task_id) is tasks[0]
        assert len(manager.drain_completions()) == 4
    finally:
        manager.shutdown()


# --------------------------------------------------------------------------- C1
def test_cli_rejects_invalid_v04_arguments() -> None:
    from mini_harness.cli import build_parser

    parser = build_parser()
    invalid_argv = [
        ["run", "task", "--max-concurrency", "0"],
        ["run", "task", "--max-pending", "0"],
        ["run", "task", "--llm-max-retries", "-1"],
        ["run", "task", "--llm-base-delay", "0"],
        ["run", "task", "--llm-max-delay", "-2"],
        ["run", "task", "--llm-jitter-ratio", "1.5"],
    ]
    for argv in invalid_argv:
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(argv)
        assert exc_info.value.code == 2, argv
