"""v0.4 / G4: background concurrency cap, process-group cancellation, backpressure."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.tools import (
    BackgroundTaskManager,
    BackpressureError,
    TaskState,
    ToolRegistry,
    register_builtin_tools,
)
from mini_harness.types import ToolCallRequest


def _wait_until(predicate, timeout_s: float = 5.0, interval_s: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return predicate()


def _log_peak(log_path: Path) -> tuple[int, int, int]:
    """Derive peak concurrent invocations from START/END markers written by children."""
    tokens = log_path.read_text(encoding="utf-8").split()
    active = 0
    peak = 0
    starts = 0
    ends = 0
    for token in tokens:
        if token == "START":
            starts += 1
            active += 1
            peak = max(peak, active)
        elif token == "END":
            ends += 1
            active -= 1
    return peak, starts, ends


def test_twenty_background_commands_never_exceed_max_concurrency(tmp_path: Path) -> None:
    log = tmp_path / "events.log"
    manager = BackgroundTaskManager(max_concurrency=4, max_pending=32, workdir=tmp_path)
    try:
        command = f"sh -c 'echo START >> {log}; sleep 0.2; echo END >> {log}'"
        tasks = [manager.submit(command) for _ in range(20)]
        assert len(tasks) == 20

        manager.collect_all(timeout=60)

        assert all(task.state is TaskState.SUCCEEDED for task in tasks), [t.state for t in tasks]
        assert manager.peak_active == 4, (
            "expected the manager to reach the configured concurrency cap, "
            f"got {manager.peak_active}"
        )
        peak, starts, ends = _log_peak(log)
        assert starts == 20 and ends == 20
        assert peak <= 4, f"observed {peak} concurrent child processes"
        # A serial implementation would also satisfy `<= 4`; require real overlap
        # at the configured cap so a concurrency regression fails loudly (S7).
        assert peak == 4, f"expected real overlap at max_concurrency=4, observed {peak}"
        assert manager.active_count == 0
        assert manager.completed_count == 20
    finally:
        manager.shutdown()


def test_cancel_terminates_whole_process_group_without_residue(tmp_path: Path) -> None:
    pids_file = tmp_path / "pids"
    manager = BackgroundTaskManager(max_concurrency=2, max_pending=8, workdir=tmp_path)
    try:
        command = f"sh -c 'echo $$ >> {pids_file}; sleep 60'"
        tasks = [manager.submit(command) for _ in range(2)]
        assert _wait_until(
            lambda: pids_file.exists() and len(pids_file.read_text().split()) >= 2
        ), "background process groups did not start in time"
        pids = [int(pid) for pid in pids_file.read_text().split()]

        assert manager.cancel_all() == 2
        manager.collect_all(timeout=10)
        assert [task.state for task in tasks] == [TaskState.CANCELLED, TaskState.CANCELLED]
        assert manager.active_count == 0

        # The shell and its `sleep` child shared the process group; neither may survive.
        def groups_gone() -> bool:
            for pid in pids:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    continue
                return False
            return True

        assert _wait_until(groups_gone, timeout_s=3.0), f"residual process groups: {pids}"
    finally:
        manager.shutdown()


def test_cancel_queued_task_never_starts(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=4, workdir=tmp_path)
    try:
        running = manager.submit("sleep 0.6")
        assert _wait_until(lambda: running.state is TaskState.RUNNING)
        queued = manager.submit("echo should_never_run > never.txt")
        assert queued.state is TaskState.PENDING

        assert manager.cancel(queued) is True
        assert queued.state is TaskState.CANCELLED
        assert queued.wait(timeout=1.0)

        manager.collect_all(timeout=10)
        assert running.state is TaskState.SUCCEEDED
        assert not (tmp_path / "never.txt").exists()
    finally:
        manager.shutdown()


def test_bounded_queue_provides_backpressure(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=1, max_pending=1, workdir=tmp_path)
    try:
        first = manager.submit("sleep 0.6")
        assert _wait_until(lambda: first.state is TaskState.RUNNING)
        second = manager.submit("sleep 0.1")  # fills the single pending slot

        with pytest.raises(BackpressureError):
            manager.submit("echo rejected", block=False)
        with pytest.raises(BackpressureError):
            manager.submit("echo rejected", submit_timeout_s=0.05)

        manager.cancel_all()
        manager.collect_all(timeout=10)
        assert first.state is TaskState.CANCELLED
        assert second.state is TaskState.CANCELLED
    finally:
        manager.shutdown()


def test_completion_notifications_and_collect(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=2, max_pending=8, workdir=tmp_path)
    try:
        tasks = [manager.submit(f"echo done_{idx}") for idx in range(2)]
        notified = {manager.wait_for_any(timeout=10).task_id for _ in range(2)}
        assert notified == {task.task_id for task in tasks}
        for task in tasks:
            collected = manager.collect(task, timeout=5)
            assert collected.state is TaskState.SUCCEEDED
            assert "done_" in collected.output
    finally:
        manager.shutdown()


def test_background_tool_contract_is_unsafe_and_never_autoreplayed(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=2, max_pending=8, workdir=tmp_path)
    try:
        registry = ToolRegistry()
        register_builtin_tools(registry, tmp_path, background_manager=manager)
        names = {schema["name"] for schema in registry.llm_schemas()}
        assert {"bash_background", "bash_collect", "bash_cancel"} <= names

        spec = registry.get_spec("bash_background")
        assert spec is not None
        assert spec.side_effect == "unsafe"
        assert spec.max_retries == 0
        assert spec.supports_idempotency_key is False

        ok, output = registry.execute(
            "bash_background", {"command": "echo bg_hello", "wait_s": 5.0}
        )
        assert ok and "bg_hello" in output

        ok, submitted = registry.execute("bash_background", {"command": "echo collected"})
        assert ok and "task_id=" in submitted
        task_id = submitted.split("task_id=")[1].split()[0]
        ok, collected = registry.execute(
            "bash_collect", {"task_id": task_id, "timeout_s": 5.0}
        )
        assert ok and "collected" in collected

        ok, cancelled = registry.execute("bash_cancel", {"task_id": task_id})
        assert ok and "status=" in cancelled

        # Permission policy applies to background commands exactly like `bash`.
        hooks = HookManager()
        hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))
        denied = hooks.fire_pre_tool(
            ToolCallRequest(id="tu_denied", name="bash_background", input={"command": "sudo ls"})
        )
        assert not denied.allowed and denied.decision == "deny_policy"

        # Legacy contract: no manager -> no background tools (v0.2/v0.3 schema preserved).
        legacy = ToolRegistry()
        register_builtin_tools(legacy, tmp_path)
        legacy_names = {schema["name"] for schema in legacy.llm_schemas()}
        assert "bash_background" not in legacy_names
    finally:
        manager.shutdown()


def test_harness_end_to_end_background_tool(tmp_path: Path) -> None:
    manager = BackgroundTaskManager(max_concurrency=2, max_pending=8, workdir=tmp_path)
    try:
        registry = ToolRegistry()
        register_builtin_tools(registry, tmp_path, background_manager=manager)

        def project_turn() -> ScriptedTurn:
            return ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(
                        id="tu_bg",
                        name="bash_background",
                        input={"command": "echo BG_FROM_HARNESS", "wait_s": 5.0},
                    )
                ]
            )

        llm = MockLLMClient([project_turn(), ScriptedTurn(text="BACKGROUND DONE")])
        harness = AgentHarness(
            llm=llm,
            tools=registry,
            hooks=HookManager(),
            workdir=tmp_path,
        )
        summary = harness.run("run a background command")

        assert summary.status == "completed"
        assert summary.final_text == "BACKGROUND DONE"
        assert summary.turn_metrics[0].tools_called == ["bash_background"]
        assert summary.pair_broken_count == 0
        # The tool result handed back to the model contains the command output.
        assert manager.completed_count == 1
        second_request = llm.recorded_requests[1]
        tool_result_text = second_request.messages[-1]["content"][0]["content"]
        assert "BG_FROM_HARNESS" in tool_result_text
    finally:
        manager.shutdown()
