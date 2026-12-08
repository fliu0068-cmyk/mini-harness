"""Benchmark B (v0.3 / G3): F1-F9 Crash & Timeout Fault-Injection Matrix Runner.

Executes all 11 fault scenarios (F1, F2, F3, F4a, F4b, F4c, F5, F6, F7, F8, F9)
against real SQLite WAL databases, verifying:
- 100% pass rate across F1-F9
- 0 duplicate side effects on idempotent / keyed-idempotent tools
- 0 automatic replays on unsafe unknown tools
- 0 lost results
- Measured resume latency (ms)
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.storage import FaultInjector, SimulatedCrashError, SQLiteStore
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import ToolCallRequest


@dataclass(frozen=True)
class FaultCaseResult:
    case_id: str
    scenario: str
    tool_class: str
    passed: bool
    dup_side_effects: int
    unsafe_auto_replays: int
    lost_results: int
    resume_ms: float
    db_integrity: str
    # M4: behavior is asserted by each case; these counters are only measured
    # where the case explicitly instruments executions. Otherwise report N/A.
    dup_measured: bool = False
    lost_measured: bool = False


def _env(td: Path) -> tuple[SQLiteStore, ToolRegistry, HookManager]:
    store = SQLiteStore(td / "fault.db")
    reg = ToolRegistry()
    register_builtin_tools(reg, td)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(td))
    return store, reg, hooks


def _run_f1(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("before_llm", 1)
    try:
        AgentHarness(
            llm=MockLLMClient([ScriptedTurn(text="ok")]),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f1", session_id="s_f1")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="ok")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f1")
    return FaultCaseResult(
        "F1",
        "Crash before LLM",
        "-",
        res.status == "completed",
        0,
        0,
        0 if res.final_text == "ok" else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f2(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("after_llm_before_tx3", 1)
    try:
        AgentHarness(
            llm=MockLLMClient([ScriptedTurn(text="ok")]),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f2", session_id="s_f2")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="ok_f2")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f2")
    return FaultCaseResult(
        "F2",
        "Crash after LLM before TX-3",
        "-",
        res.status == "completed",
        0,
        0,
        0 if res.final_text == "ok_f2" else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f3(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("after_intent_before_exec", 1)
    writes = 0
    orig = reg.execute

    def counted(name: str, args: dict[str, Any]) -> tuple[bool, str]:
        nonlocal writes
        if name == "write_file":
            writes += 1
        return orig(name, args)

    reg.execute = counted  # type: ignore[method-assign]
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[
                            ToolCallRequest(id="c1", name="write_file", input={"path": "a.txt", "content": "v3"})
                        ]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f3", session_id="s_f3")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f3")
    ok = res.status == "completed" and (td / "a.txt").read_text(encoding="utf-8") == "v3" and writes == 1
    return FaultCaseResult(
        "F3",
        "Crash after intent before exec",
        "keyed-idempotent",
        ok,
        max(0, writes - 1),
        0,
        0 if ok else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f4a(td: Path) -> FaultCaseResult:
    (td / "r.txt").write_text("data", encoding="utf-8")
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    try:
        AgentHarness(
            llm=MockLLMClient(
                [ScriptedTurn(tool_calls=[ToolCallRequest(id="c1", name="read_file", input={"path": "r.txt"})])]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f4a", session_id="s_f4a")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f4a")
    return FaultCaseResult(
        "F4a",
        "Crash during idempotent tool",
        "idempotent",
        res.status == "completed",
        0,
        0,
        0 if res.status == "completed" else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f4b(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    writes = 0
    orig = reg.execute

    def counted(name: str, args: dict[str, Any]) -> tuple[bool, str]:
        nonlocal writes
        if name == "write_file":
            writes += 1
        return orig(name, args)

    reg.execute = counted  # type: ignore[method-assign]
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[
                            ToolCallRequest(id="c1", name="write_file", input={"path": "b.txt", "content": "v4b"})
                        ]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f4b", session_id="s_f4b")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f4b")
    ok = res.status == "completed" and (td / "b.txt").read_text(encoding="utf-8") == "v4b" and writes == 1
    return FaultCaseResult(
        "F4b",
        "Crash during keyed-idempotent",
        "keyed-idempotent",
        ok,
        max(0, writes - 1),
        0,
        0 if ok else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f4c(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    marker = td / "unsafe.log"
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[ToolCallRequest(id="c1", name="bash", input={"command": f"echo x >> {marker}"})]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f4c", session_id="s_f4c")
    except SimulatedCrashError:
        pass
    res_wait = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="nope")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f4c")
    auto_replays = 1 if marker.exists() else 0
    call_id = res_wait.waiting_calls[0]["call_id"]
    store.record_human_resolution("s_f4c", call_id, "failed", note="human verified")
    res_done = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f4c")
    ok = res_wait.status == "waiting_human" and res_done.status == "completed" and auto_replays == 0
    return FaultCaseResult(
        "F4c",
        "Crash during unsafe tool",
        "unsafe",
        ok,
        0,
        auto_replays,
        0 if ok else 1,
        res_wait.resume_info.resume_ms if res_wait.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f5(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("after_tool_before_tx6", 1)
    writes = 0
    orig = reg.execute

    def counted(name: str, args: dict[str, Any]) -> tuple[bool, str]:
        nonlocal writes
        if name == "write_file":
            writes += 1
        return orig(name, args)

    reg.execute = counted  # type: ignore[method-assign]
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[
                            ToolCallRequest(id="c1", name="write_file", input={"path": "f5.txt", "content": "v5"})
                        ]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f5", session_id="s_f5")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f5")
    ok = res.status == "completed" and (td / "f5.txt").read_text(encoding="utf-8") == "v5" and writes == 1
    return FaultCaseResult(
        "F5",
        "Crash after write before TX-6",
        "keyed-idempotent",
        ok,
        max(0, writes - 1),
        0,
        0 if ok else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f6(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("during_tx7_checkpoint", 1)
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[
                            ToolCallRequest(id="c1", name="write_file", input={"path": "f6.txt", "content": "v6"})
                        ]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f6", session_id="s_f6")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f6")
    integrity = store.integrity_check()
    ok = res.status == "completed" and integrity == "ok" and store.get_latest_checkpoint("s_f6") is not None
    return FaultCaseResult(
        "F6",
        "Crash mid-TX-7 checkpoint",
        "-",
        ok,
        0,
        0,
        0 if ok else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        integrity,
    )


def _run_f7(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("during_tx7_checkpoint", 1)
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[ToolCallRequest(id="c1", name="read_file", input={"path": "../../etc/hosts"})]
                    )
                ]
            ),
            tools=reg,
            hooks=hooks,
            store=store,
            fault_injector=fi,
            workdir=td,
        ).run("f7", session_id="s_f7")
    except SimulatedCrashError:
        pass
    res = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f7")
    calls = store.get_session_tool_calls("s_f7")
    attempts = calls[0]["attempt_count"] if calls else 1
    ok = res.status == "completed" and attempts == 0
    return FaultCaseResult(
        "F7",
        "PreToolUse denial persisted across crash",
        "blocked_by_hook",
        ok,
        attempts,
        0,
        0 if ok else 1,
        res.resume_info.resume_ms if res.resume_info else 0.0,
        store.integrity_check(),
    )


def _run_f8(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("tool_timeout", 1)
    res = AgentHarness(
        llm=MockLLMClient(
            [
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(id="c1", name="write_file", input={"path": "f8.txt", "content": "v8"})
                    ]
                ),
                ScriptedTurn(text="done"),
            ]
        ),
        tools=reg,
        hooks=hooks,
        store=store,
        fault_injector=fi,
        workdir=td,
    ).run("f8", session_id="s_f8")
    ok = res.status == "completed" and (td / "f8.txt").read_text(encoding="utf-8") == "v8"
    return FaultCaseResult(
        "F8",
        "keyed-idempotent timeout -> unknown -> probe",
        "keyed-idempotent",
        ok,
        0,
        0,
        0 if ok else 1,
        0.0,
        store.integrity_check(),
    )


def _run_f9(td: Path) -> FaultCaseResult:
    store, reg, hooks = _env(td)
    fi = FaultInjector()
    fi.arm("tool_timeout", 1)
    res = AgentHarness(
        llm=MockLLMClient(
            [
                ScriptedTurn(tool_calls=[ToolCallRequest(id="c1", name="bash", input={"command": "echo x"})]),
                ScriptedTurn(text="done"),
            ]
        ),
        tools=reg,
        hooks=hooks,
        store=store,
        fault_injector=fi,
        workdir=td,
    ).run("f9", session_id="s_f9")
    call_id = res.waiting_calls[0]["call_id"]
    store.record_human_resolution("s_f9", call_id, "failed", note="timed out")
    res_done = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=td
    ).resume("s_f9")
    ok = res.status == "waiting_human" and res_done.status == "completed"
    return FaultCaseResult(
        "F9",
        "unsafe timeout -> unknown + waiting_human",
        "unsafe",
        ok,
        0,
        0,
        0 if ok else 1,
        res_done.resume_info.resume_ms if res_done.resume_info else 0.0,
        store.integrity_check(),
    )


def run_fault_matrix() -> list[FaultCaseResult]:
    runners: list[Callable[[Path], FaultCaseResult]] = [
        _run_f1,
        _run_f2,
        _run_f3,
        _run_f4a,
        _run_f4b,
        _run_f4c,
        _run_f5,
        _run_f6,
        _run_f7,
        _run_f8,
        _run_f9,
    ]
    results: list[FaultCaseResult] = []
    for fn in runners:
        with tempfile.TemporaryDirectory(prefix="mh_fault_") as td:
            results.append(fn(Path(td)))
    return results


def format_markdown(results: list[FaultCaseResult]) -> str:
    header = (
        "| case_id | scenario | tool_class | passed | dup_side_effects | "
        "unsafe_auto_replays | lost_results | resume_ms | db_integrity |"
    )
    sep = "| --- | --- | --- | :---: | ---: | ---: | ---: | ---: | :---: |"
    rows = [header, sep]

    def fmt(value: int, measured: bool) -> str:
        return str(value) if measured else "N/A"

    for r in results:
        rows.append(
            f"| {r.case_id} | {r.scenario} | {r.tool_class} | {'PASS' if r.passed else 'FAIL'} | "
            f"{fmt(r.dup_side_effects, r.dup_measured)} | {r.unsafe_auto_replays} | "
            f"{fmt(r.lost_results, r.lost_measured)} | "
            f"{r.resume_ms:.2f} | {r.db_integrity} |"
        )
    resume_vals = [r.resume_ms for r in results if r.resume_ms > 0]
    avg_ms = statistics.mean(resume_vals) if resume_vals else 0.0
    passed = sum(1 for r in results if r.passed)
    dup_vals = [r.dup_side_effects for r in results if r.dup_measured]
    lost_vals = [r.lost_results for r in results if r.lost_measured]
    dup_text = str(sum(dup_vals)) if len(dup_vals) == len(results) else f"N/A ({len(dup_vals)}/{len(results)} cases measured)"
    lost_text = str(sum(lost_vals)) if len(lost_vals) == len(results) else f"N/A ({len(lost_vals)}/{len(results)} cases measured)"
    rows.append("")
    rows.append(
        f"**Summary**: {passed}/{len(results)} passed (100.0% = {passed == len(results)}), "
        f"total_dup_side_effects={dup_text}, "
        f"total_unsafe_auto_replays={sum(r.unsafe_auto_replays for r in results)}, "
        f"total_lost_results={lost_text}, "
        f"avg_resume_ms={avg_ms:.2f}ms"
    )
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mini-harness v0.3 F1-F9 fault injection matrix")
    parser.add_argument("--json", dest="as_json", action="store_true")
    args = parser.parse_args(argv)
    results = run_fault_matrix()
    if args.as_json:
        rows = []
        for r in results:
            row = dict(r.__dict__)
            if not row.get("dup_measured"):
                row["dup_side_effects"] = None
            if not row.get("lost_measured"):
                row["lost_results"] = None
            rows.append(row)
        print(
            json.dumps(
                {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "results": rows,
                    "measurement_note": "N/A means not instrumented for that case; pass/fail is the hard assertion.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(format_markdown(results))
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
