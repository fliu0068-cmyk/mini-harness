#!/usr/bin/env python3
"""Real-crash worker for v0.6 P0-1 (benchmarks/bench_v06_real_sigkill.py only).

This script is **test scaffolding, not production code**. It runs a real
``AgentHarness`` in its own OS process and pauses at a deterministic transaction
boundary so the parent benchmark can send a genuine ``SIGKILL``:

- ``r1``: after the ``write_file`` handler executed on disk, immediately before
  ``TX-6`` commits the tool result (F5-real).
- ``r2``: while the ``unsafe`` ``bash`` tool is running (side effect already
  appended, process still alive -> F4c-real).
- ``r3``: after ``TX-3`` committed the LLM response, immediately before ``TX-7``
  commits the checkpoint (F6-real).

The pause points are implemented by a **worker-local ``SQLiteStore`` subclass**
that writes a READY file and sleeps *before* delegating to the real transaction
method. ``src/mini_harness/`` is not modified; production recovery semantics are
untouched.

Usage (normally launched by the parent benchmark, not by hand)::

    python benchmarks/v06_crash_worker.py \
        --scenario r1 --db /tmp/case/session.db --workdir /tmp/case/workspace \
        --ready /tmp/case/READY --exec-log /tmp/case/executions.log \
        --session-id rk_r1_0
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from mini_harness.hooks import HookManager, make_workspace_permission_hook  # noqa: E402
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn  # noqa: E402
from mini_harness.storage import SQLiteStore  # noqa: E402
from mini_harness.tools import ToolRegistry, register_builtin_tools  # noqa: E402
from mini_harness.types import ToolCallRequest  # noqa: E402

R1_PAYLOAD = "REAL_KILL_PAYLOAD_V06"
R1_FILE = "r1_written.txt"
R2_SIDE_EFFECT_LOG = "r2_side_effect.log"
R2_SHELL_PID_FILE = "r2_shell.pid"
R3_FINAL_TEXT = "R3_FINAL_ANSWER_BEFORE_CRASH"


def _write_marker(path: Path, text: str) -> None:
    """Durably write a handshake marker (parent polls for it)."""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


class PausingStore(SQLiteStore):
    """Worker-local test wrapper: pause before a chosen transaction commits.

    The pause happens *before* the real method body, so the transaction has not
    started when the parent sends SIGKILL. That is what makes the crash a real
    "mid-flight process death" rather than a rolled-back exception.
    """

    def __init__(
        self,
        db_path: Path | str,
        *,
        pause_point: str | None,
        ready_file: Path,
    ) -> None:
        super().__init__(db_path)
        self._pause_point = pause_point
        self._ready_file = ready_file
        self._paused = False

    def _pause_once(self) -> None:
        if self._paused:
            return
        self._paused = True
        _write_marker(self._ready_file, "READY\n")
        # Parent kills us well before this expires; the long sleep is only a
        # safety net so a missed kill cannot silently commit the transaction.
        time.sleep(30)

    def tx6_record_tool_result(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if self._pause_point == "tx6":
            self._pause_once()
        return super().tx6_record_tool_result(*args, **kwargs)

    def tx7_save_checkpoint(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if self._pause_point == "tx7":
            self._pause_once()
        return super().tx7_save_checkpoint(*args, **kwargs)


def _counting_registry(workdir: Path, exec_log: Path) -> ToolRegistry:
    """Register builtins and append an execution line *before* each tool handler runs.

    The log lives on disk, so it survives SIGKILL and lets the parent count real
    handler executions across the crash + resume (duplicate-side-effect metric).
    """
    registry = ToolRegistry()
    register_builtin_tools(registry, workdir)
    original = registry.execute

    def counted(name: str, args: dict) -> tuple[bool, str]:  # type: ignore[type-arg]
        with open(exec_log, "a", encoding="utf-8") as handle:
            handle.write(f"{name}\n")
            handle.flush()
            os.fsync(handle.fileno())
        return original(name, args)

    registry.execute = counted  # type: ignore[method-assign]
    return registry


def _build_script(scenario: str, workdir: Path) -> list[ScriptedTurn]:
    if scenario == "r1":
        return [
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(
                        id="call_r1",
                        name="write_file",
                        input={"path": R1_FILE, "content": R1_PAYLOAD},
                    )
                ]
            ),
            ScriptedTurn(text="R1_SECOND_TURN_DONE"),
        ]
    if scenario == "r2":
        side_log = workdir / R2_SIDE_EFFECT_LOG
        shell_pid = workdir / R2_SHELL_PID_FILE
        command = (
            f"echo $$ > {shlex.quote(str(shell_pid))}; "
            f"echo SIDE_EFFECT >> {shlex.quote(str(side_log))}; "
            "sleep 60"
        )
        return [
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(
                        id="call_r2",
                        name="bash",
                        input={"command": command, "timeout_s": 120},
                    )
                ]
            )
        ]
    if scenario == "r3":
        return [ScriptedTurn(text=R3_FINAL_TEXT)]
    raise ValueError(f"unknown scenario: {scenario}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v0.6 real-SIGKILL worker (test scaffolding)")
    parser.add_argument("--scenario", required=True, choices=["r1", "r2", "r3"])
    parser.add_argument("--db", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--ready", required=True)
    parser.add_argument("--exec-log", required=True)
    parser.add_argument("--session-id", required=True)
    args = parser.parse_args(argv)

    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    ready = Path(args.ready).resolve()
    exec_log = Path(args.exec_log).resolve()
    exec_log.touch()

    pause_point = {"r1": "tx6", "r3": "tx7"}.get(args.scenario)
    store = PausingStore(args.db, pause_point=pause_point, ready_file=ready)
    registry = _counting_registry(workdir, exec_log)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(workdir))

    harness = AgentHarness(
        llm=MockLLMClient(_build_script(args.scenario, workdir)),
        tools=registry,
        hooks=hooks,
        store=store,
        workdir=workdir,
    )
    _write_marker(Path(args.ready).with_suffix(".started"), "STARTED\n")
    harness.run(f"v0.6 real-kill scenario {args.scenario}", session_id=args.session_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
