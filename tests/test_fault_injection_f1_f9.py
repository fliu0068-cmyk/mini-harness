"""Comprehensive G3 (v0.3) fault-injection, state-machine, idempotency, and CLI persistence tests (F1-F9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mini_harness.cli import main as cli_main
from mini_harness.context import CacheStableStrategy
from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.storage import (
    FaultInjector,
    InvalidStateTransitionError,
    SimulatedCrashError,
    SQLiteStore,
)
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.tools.base import ToolSpec
from mini_harness.types import ToolCallRequest


def _make_env(tmp_path: Path) -> tuple[Path, SQLiteStore, ToolRegistry, HookManager]:
    db_path = tmp_path / "harness.db"
    store = SQLiteStore(db_path)
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))
    return db_path, store, reg, hooks


def test_keyed_tool_without_probe_does_not_replay_after_crash(tmp_path: Path) -> None:
    """An old/custom keyed registration without a probe cannot prove a replay safe."""
    store = SQLiteStore(tmp_path / "legacy.db")
    registry = ToolRegistry()
    effects: list[str] = []
    registry.register(
        ToolSpec(name="custom", description="custom", input_schema={"type": "object"},
                 side_effect="keyed-idempotent", supports_idempotency_key=True,
                 compensatable=False, timeout_s=10, max_retries=0),
        lambda: effects.append("effect") or "done",
    )
    fault = FaultInjector()
    fault.arm("after_tool_before_tx6", 1)
    request = ToolCallRequest(id="custom_1", name="custom", input={})
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=registry,
                     hooks=HookManager(), store=store, fault_injector=fault,
                     workdir=tmp_path).run("run custom", session_id="legacy")
    result = AgentHarness(llm=MockLLMClient([]), tools=registry, hooks=HookManager(),
                          store=store, workdir=tmp_path).resume("legacy")
    assert result.status == "waiting_human"
    assert effects == ["effect"]
    assert "probe" in result.waiting_calls[0]["error_text"].lower()


@pytest.mark.parametrize("persistent", [False, True])
def test_tool_failure_and_denial_are_marked_is_error(tmp_path: Path, persistent: bool) -> None:
    _, store, registry, hooks = _make_env(tmp_path)
    llm = MockLLMClient([
        ScriptedTurn(tool_calls=[
            ToolCallRequest(id="missing", name="read_file", input={"path": "missing.txt"}),
            ToolCallRequest(id="denied", name="read_file", input={"path": "../outside.txt"}),
        ]),
        ScriptedTurn(text="done"),
    ])
    result = AgentHarness(llm=llm, tools=registry, hooks=hooks,
                          store=store if persistent else None, workdir=tmp_path).run("read")
    assert result.status == "completed"
    blocks = llm.recorded_requests[1].messages[-1]["content"]
    assert [(b["tool_use_id"], b.get("is_error")) for b in blocks] == [
        ("missing", True), ("denied", True)
    ]


def test_tool_failure_remains_is_error_after_crash_resume(tmp_path: Path) -> None:
    _, store, registry, hooks = _make_env(tmp_path)
    fault = FaultInjector()
    fault.arm("after_tool_before_tx6", 1)
    request = ToolCallRequest(id="missing", name="read_file", input={"path": "missing.txt"})
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=registry,
                     hooks=hooks, store=store, workdir=tmp_path, fault_injector=fault).run("read", session_id="fail-resume")
    llm = MockLLMClient([ScriptedTurn(text="done")])
    assert AgentHarness(llm=llm, tools=registry, hooks=hooks, store=store,
                        workdir=tmp_path).resume("fail-resume").status == "completed"
    block = llm.recorded_requests[0].messages[-1]["content"][0]
    assert block["tool_use_id"] == "missing" and block["is_error"] is True


def test_keyed_timeout_without_probe_waits_without_replay(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "timeout.db")
    registry = ToolRegistry()
    effects: list[str] = []
    def timeout_after_effect() -> str:
        effects.append("effect")
        raise TimeoutError("unknown outcome")
    registry.register(
        ToolSpec(name="custom", description="custom", input_schema={"type": "object"},
                 side_effect="keyed-idempotent", supports_idempotency_key=True,
                 compensatable=False, timeout_s=10, max_retries=0), timeout_after_effect,
    )
    request = ToolCallRequest(id="custom_1", name="custom", input={})
    result = AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]),
                          tools=registry, hooks=HookManager(), store=store,
                          workdir=tmp_path).run("run custom", session_id="timeout")
    assert result.status == "waiting_human" and effects == ["effect"]
    assert "probe" in result.waiting_calls[0]["error_text"].lower()
    store.record_human_resolution("timeout", result.waiting_calls[0]["call_id"], "succeeded", "verified externally")
    llm = MockLLMClient([ScriptedTurn(text="done")])
    assert AgentHarness(llm=llm, tools=registry, hooks=HookManager(), store=store,
                        workdir=tmp_path).resume("timeout").status == "completed"
    assert effects == ["effect"]


def test_f1_crash_before_llm_recovers_with_zero_side_effects(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("before_llm", 1)

    llm1 = MockLLMClient([ScriptedTurn(text="OK after retry")])
    h1 = AgentHarness(llm=llm1, tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Say OK", session_id="sess_f1")

    # Resume with fresh harness instance connected to same SQLite DB
    llm2 = MockLLMClient([ScriptedTurn(text="OK after retry")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f1")

    assert summary.status == "completed"
    assert summary.final_text == "OK after retry"
    assert store.integrity_check() == "ok"


def test_f2_crash_after_llm_before_tx3_retries_and_post_tx3_never_recalls_llm(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("after_llm_before_tx3", 1)

    llm1 = MockLLMClient([ScriptedTurn(text="Turn 1 text")])
    h1 = AgentHarness(llm=llm1, tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Test F2", session_id="sess_f2")

    # Resume retries because TX-3 never committed
    llm2 = MockLLMClient([ScriptedTurn(text="Turn 1 committed")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f2")
    assert summary.status == "completed"
    assert summary.final_text == "Turn 1 committed"
    assert len(llm2.recorded_requests) == 1


def test_f3_crash_after_intent_before_exec_executes_once_on_resume(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("after_intent_before_exec", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[
                ToolCallRequest(id="tu_f3", name="write_file", input={"path": "f3.txt", "content": "hello f3"})
            ]
        ),
        ScriptedTurn(text="Done F3"),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write f3.txt", session_id="sess_f3")

    assert not (tmp_path / "f3.txt").exists()
    turn = store.get_latest_turn("sess_f3")
    assert turn is not None
    calls = store.get_turn_tool_calls(turn["turn_id"])
    assert calls[0]["status"] == "intent"
    assert calls[0]["attempt_count"] == 0

    # Resume must NOT re-call Turn 1 LLM; it executes the persisted intent once, then calls Turn 2 LLM.
    llm2 = MockLLMClient([ScriptedTurn(text="Done F3")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f3")

    assert summary.status == "completed"
    assert summary.final_text == "Done F3"
    assert (tmp_path / "f3.txt").read_text(encoding="utf-8") == "hello f3"
    assert len(llm2.recorded_requests) == 1  # Turn 1 LLM was NOT re-called!


def test_f4a_crash_during_idempotent_tool_safely_replays(tmp_path: Path) -> None:
    (tmp_path / "readme.txt").write_text("content_f4a", encoding="utf-8")
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="tu_f4a", name="read_file", input={"path": "readme.txt"})]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Read readme.txt", session_id="sess_f4a")

    llm2 = MockLLMClient([ScriptedTurn(text="Read succeeded after crash")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f4a")

    assert summary.status == "completed"
    assert summary.final_text == "Read succeeded after crash"
    assert "content_f4a" in str(llm2.recorded_requests[0].messages)


def test_f4b_crash_during_keyed_idempotent_tool_probes_and_replays_once(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[
                ToolCallRequest(id="tu_f4b", name="write_file", input={"path": "f4b.txt", "content": "exact_f4b"})
            ]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write f4b.txt", session_id="sess_f4b")

    assert not (tmp_path / "f4b.txt").exists()

    llm2 = MockLLMClient([ScriptedTurn(text="F4b recovered cleanly")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f4b")

    assert summary.status == "completed"
    assert (tmp_path / "f4b.txt").read_text(encoding="utf-8") == "exact_f4b"


def test_f4c_crash_during_unsafe_tool_never_auto_replays_and_requires_resolve(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)

    marker = tmp_path / "unsafe_side_effect.log"
    script1 = [
        ScriptedTurn(
            tool_calls=[
                ToolCallRequest(id="tu_f4c", name="bash", input={"command": f"echo ran >> {marker}"})
            ]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Run unsafe bash", session_id="sess_f4c")

    # Resume MUST stop in waiting_human with 0 auto-replays!
    llm2 = MockLLMClient([ScriptedTurn(text="Should not run yet")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    res_wait = h2.resume("sess_f4c")
    assert res_wait.status == "waiting_human"
    assert not marker.exists()  # 0 auto-replays!
    assert len(res_wait.waiting_calls) == 1
    call_id = res_wait.waiting_calls[0]["call_id"]

    # Human resolves via audit record -> next resume completes cleanly
    outcome = store.record_human_resolution("sess_f4c", call_id, "failed", note="verified no side effect")
    assert outcome.new_status == "failed"
    assert outcome.audit_event_seq > 0

    llm3 = MockLLMClient([ScriptedTurn(text="Handled failed bash after human resolve")])
    h3 = AgentHarness(llm=llm3, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    res_done = h3.resume("sess_f4c")
    assert res_done.status == "completed"
    assert not marker.exists()


def test_f5_crash_after_write_before_tx6_probes_applied_with_zero_duplicate_writes(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)

    # Wrap write_file execution counter to prove 0 duplicate writes!
    exec_count = 0
    orig_execute = reg.execute

    def counted_execute(name: str, arguments: dict) -> tuple[bool, str]:
        nonlocal exec_count
        if name == "write_file":
            exec_count += 1
        return orig_execute(name, arguments)

    reg.execute = counted_execute  # type: ignore[method-assign]

    fi = FaultInjector()
    fi.arm("after_tool_before_tx6", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[
                ToolCallRequest(id="tu_f5", name="write_file", input={"path": "f5.txt", "content": "atomic_f5"})
            ]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write f5.txt", session_id="sess_f5")

    assert exec_count == 1
    assert (tmp_path / "f5.txt").read_text(encoding="utf-8") == "atomic_f5"

    # Resume probes file SHA-256 -> sees 'applied' -> marks succeeded WITHOUT executing write_file again!
    llm2 = MockLLMClient([ScriptedTurn(text="F5 completed with 0 duplicate writes")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f5")

    assert summary.status == "completed"
    assert exec_count == 1  # PROVEN: 0 duplicate writes!
    assert (tmp_path / "f5.txt").read_text(encoding="utf-8") == "atomic_f5"
    # The next model call receives the recovered result paired with the
    # original tool_use, not a new tool call or an unsupported success claim.
    requests = llm2.recorded_requests
    assert len(requests) == 1
    results = [block for msg in requests[0].messages if isinstance(msg.get("content"), list)
               for block in msg["content"] if block.get("type") == "tool_result"]
    recovered = next(block for block in results if block["tool_use_id"] == "tu_f5")
    assert "effect was verified as already applied" in recovered["content"]
    assert "not executed again during recovery" in recovered["content"]
    assert "Verify the current state and task requirements" in recovered["content"]


@pytest.mark.parametrize("fault", ["during_tool_exec", "after_tool_before_tx6"])
@pytest.mark.parametrize("before,external", [("original", "changed"), ("original", None), (None, "created")])
def test_write_recovery_does_not_overwrite_external_changes(tmp_path: Path, before: str | None, external: str | None, fault: str) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "conflict.txt"
    if before is not None:
        target.write_text(before, encoding="utf-8")
    fi = FaultInjector()
    fi.arm(fault, 1)
    request = ToolCallRequest(id="tu_write_conflict", name="write_file", input={"path": "conflict.txt", "content": "agent"})
    h1 = AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write the file", session_id="write_conflict")
    if external is None:
        target.unlink()
    else:
        target.write_text(external, encoding="utf-8")
    llm2 = MockLLMClient([ScriptedTurn(text="Should wait")])
    result = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("write_conflict")
    assert result.status == "waiting_human"
    assert not llm2.recorded_requests
    assert (target.read_text(encoding="utf-8") if target.exists() else None) == external
    assert result.waiting_calls[0]["call_id"]
    assert result.waiting_calls[0]["status"] == "unknown"
    assert "human review required" in result.waiting_calls[0]["error_text"]


@pytest.mark.parametrize("before", [None, "", "original"])
def test_write_recovery_replays_when_prior_state_unchanged(tmp_path: Path, before: str | None) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "safe.txt"
    if before is not None:
        target.write_text(before, encoding="utf-8")
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    request = ToolCallRequest(id="tu_safe", name="write_file", input={"path": "safe.txt", "content": "agent"})
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path).run("Write", session_id="safe")
    result = AgentHarness(llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("safe")
    assert result.status == "completed"
    assert target.read_text(encoding="utf-8") == "agent"


@pytest.mark.parametrize("preexisting", [False, True])
@pytest.mark.parametrize("crash_point", ["during_tool_exec", "after_tool_before_tx6"])
def test_edit_snapshot_tracks_prior_write_in_same_turn(tmp_path: Path, preexisting: bool, crash_point: str) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "batch.txt"
    if preexisting:
        target.write_text("original", encoding="utf-8")

    class SecondCallCrash:
        def __init__(self): self.count = 0
        def maybe_crash(self, point):
            if point == crash_point:
                self.count += 1
                if self.count == 2: raise SimulatedCrashError("second call")
        def maybe_timeout(self, point): pass

    calls = [
        ToolCallRequest(id="first", name="write_file", input={"path": "batch.txt", "content": "intermediate"}),
        ToolCallRequest(id="second", name="edit_file", input={"path": "batch.txt", "old_text": "intermediate", "new_text": "final"}),
    ]
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=calls)]), tools=reg, hooks=hooks, store=store, fault_injector=SecondCallCrash(), workdir=tmp_path).run("Update", session_id="batch_edit")
    llm = MockLLMClient([ScriptedTurn(text="done")])
    result = AgentHarness(llm=llm, tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("batch_edit")
    assert result.status == "completed"
    assert target.read_text(encoding="utf-8") == "final"
    row = next(r for r in store.get_session_tool_calls("batch_edit") if r["tool_use_id"] == "second")
    assert row["status"] == "succeeded"
    assert row["attempt_count"] == (1 if crash_point == "after_tool_before_tx6" else 2)


def test_edit_recovery_keeps_external_change_after_batched_write(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "batch.txt"
    target.write_text("original", encoding="utf-8")

    class SecondCallCrash:
        def __init__(self): self.count = 0
        def maybe_crash(self, point):
            if point == "after_tool_before_tx6":
                self.count += 1
                if self.count == 2: raise SimulatedCrashError("second call")
        def maybe_timeout(self, point): pass

    calls = [
        ToolCallRequest(id="first", name="write_file", input={"path": "batch.txt", "content": "intermediate"}),
        ToolCallRequest(id="second", name="edit_file", input={"path": "batch.txt", "old_text": "intermediate", "new_text": "final"}),
    ]
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=calls)]), tools=reg, hooks=hooks, store=store, fault_injector=SecondCallCrash(), workdir=tmp_path).run("Update", session_id="batch_conflict")
    target.write_text("external", encoding="utf-8")
    result = AgentHarness(llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("batch_conflict")
    row = next(r for r in store.get_session_tool_calls("batch_conflict") if r["tool_use_id"] == "second")
    assert result.status == "waiting_human"
    assert row["status"] == "unknown"
    assert "externally" in row["error_text"].lower()
    assert row["attempt_count"] == 1
    assert target.read_text(encoding="utf-8") == "external"


def test_write_snapshot_is_taken_after_earlier_call_in_same_turn(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    class SecondWriteCrash:
        def __init__(self): self.count = 0
        def maybe_crash(self, point):
            if point == "during_tool_exec":
                self.count += 1
                if self.count == 2: raise SimulatedCrashError("second write")
        def maybe_timeout(self, point): pass
    calls = [ToolCallRequest(id=f"tu_{i}", name="write_file", input={"path": "same.txt", "content": value}) for i, value in enumerate(["first", "second"])]
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=calls)]), tools=reg, hooks=hooks, store=store, fault_injector=SecondWriteCrash(), workdir=tmp_path).run("Write", session_id="batch")
    assert (tmp_path / "same.txt").read_text(encoding="utf-8") == "first"
    result = AgentHarness(llm=MockLLMClient([ScriptedTurn(text="done")]), tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("batch")
    assert result.status == "completed"
    assert (tmp_path / "same.txt").read_text(encoding="utf-8") == "second"


@pytest.mark.parametrize("legacy", [False, True])
def test_write_recovery_missing_prior_snapshot_requires_human(tmp_path: Path, legacy: bool) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "legacy.txt"
    target.write_text("before", encoding="utf-8")
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    request = ToolCallRequest(id="tu_legacy", name="write_file", input={"path": "legacy.txt", "content": "agent"})
    h1 = AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write", session_id="legacy")
    if legacy:
        import sqlite3
        with sqlite3.connect(tmp_path / "harness.db") as conn:
            conn.execute("UPDATE tool_calls SET probe_meta_json = ? WHERE tool_use_id = ?", ('{"expected_sha256":"legacy"}', "tu_legacy"))
    else:
        target.write_bytes(b"\xff")
    result = AgentHarness(llm=MockLLMClient([]), tools=reg, hooks=hooks, store=store, workdir=tmp_path).resume("legacy")
    assert result.status == "waiting_human"
    assert target.read_bytes() == (b"before" if legacy else b"\xff")


def test_cli_shows_write_recovery_conflict_reason(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    db_path, store, reg, hooks = _make_env(tmp_path)
    target = tmp_path / "conflict_cli.txt"
    target.write_text("before", encoding="utf-8")
    fi = FaultInjector()
    fi.arm("during_tool_exec", 1)
    request = ToolCallRequest(id="tu_cli", name="write_file", input={"path": "conflict_cli.txt", "content": "agent"})
    with pytest.raises(SimulatedCrashError):
        AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[request])]), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path).run("Write", session_id="cli_conflict")
    target.write_text("external", encoding="utf-8")
    assert cli_main(["resume", "cli_conflict", "--db", str(db_path), "--mock"]) == 3
    error = capsys.readouterr().err
    assert "status=unknown" in error
    assert "human review required" in error
    assert target.read_text(encoding="utf-8") == "external"


def test_f6_crash_during_tx7_checkpoint_rolls_back_and_recovers(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tx7_checkpoint", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="tu_f6", name="write_file", input={"path": "f6.txt", "content": "cp_ok"})]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Write f6.txt", session_id="sess_f6")

    # TX-7 rolled back cleanly: DB intact, no corrupt checkpoint
    assert store.integrity_check() == "ok"
    assert store.get_latest_checkpoint("sess_f6") is None

    llm2 = MockLLMClient([ScriptedTurn(text="Recovered after TX-7 rollback")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f6")

    assert summary.status == "completed"
    assert store.get_latest_checkpoint("sess_f6") is not None
    assert store.integrity_check() == "ok"


def test_f7_blocked_permission_persisted_and_never_retried_on_resume(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tx7_checkpoint", 1)

    script1 = [
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="tu_f7", name="read_file", input={"path": "../../etc/passwd"})]
        ),
    ]
    h1 = AgentHarness(llm=MockLLMClient(script1), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    with pytest.raises(SimulatedCrashError):
        h1.run("Try forbidden read", session_id="sess_f7")

    turn = store.get_latest_turn("sess_f7")
    assert turn is not None
    calls = store.get_turn_tool_calls(turn["turn_id"])
    assert calls[0]["status"] == "blocked_by_hook"
    assert calls[0]["attempt_count"] == 0

    llm2 = MockLLMClient([ScriptedTurn(text="Acknowledged denial")])
    h2 = AgentHarness(llm=llm2, tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    summary = h2.resume("sess_f7")

    assert summary.status == "completed"
    calls_after = store.get_turn_tool_calls(turn["turn_id"])
    assert calls_after[0]["attempt_count"] == 0  # NEVER secretly retried!
    assert "Permission denied" in str(llm2.recorded_requests[0].messages)


def test_f8_keyed_idempotent_timeout_goes_unknown_and_probes(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("tool_timeout", 1)

    script = [
        ScriptedTurn(
            tool_calls=[
                ToolCallRequest(id="tu_f8", name="write_file", input={"path": "f8.txt", "content": "after_timeout"})
            ]
        ),
        ScriptedTurn(text="F8 succeeded via unknown->probe"),
    ]
    h = AgentHarness(llm=MockLLMClient(script), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    summary = h.run("Write f8.txt with timeout", session_id="sess_f8")

    assert summary.status == "completed"
    assert (tmp_path / "f8.txt").read_text(encoding="utf-8") == "after_timeout"
    # Verify tool_result event recorded transition through unknown before succeeded
    evts = store.get_events_after("sess_f8", 0)
    statuses = [e["payload_json"] for e in evts if e["event_type"] == "tool_result"]
    assert any('"status":"unknown"' in s for s in statuses)
    assert any('"status":"succeeded"' in s for s in statuses)


def test_f9_unsafe_tool_timeout_suspends_waiting_human_with_zero_auto_replay(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    fi = FaultInjector()
    fi.arm("tool_timeout", 1)

    script = [
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="tu_f9", name="bash", input={"command": "echo should_not_run"})]
        ),
        ScriptedTurn(text="Done after resolve"),
    ]
    h = AgentHarness(llm=MockLLMClient(script), tools=reg, hooks=hooks, store=store, fault_injector=fi, workdir=tmp_path)
    summary = h.run("Run unsafe command that times out", session_id="sess_f9")

    assert summary.status == "waiting_human"
    assert len(summary.waiting_calls) == 1
    turn = store.get_latest_turn("sess_f9")
    assert turn is not None
    calls = store.get_turn_tool_calls(turn["turn_id"])
    assert calls[0]["status"] == "unknown"
    assert calls[0]["attempt_count"] == 1  # Never auto-replayed!


def test_invalid_state_transition_rejected(tmp_path: Path) -> None:
    _, store, reg, hooks = _make_env(tmp_path)
    script = [
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="tu_sm", name="glob", input={"pattern": "*"})]
        ),
        ScriptedTurn(text="done"),
    ]
    h = AgentHarness(llm=MockLLMClient(script), tools=reg, hooks=hooks, store=store, workdir=tmp_path)
    h.run("glob", session_id="sess_sm")

    calls = store.get_session_tool_calls("sess_sm")
    assert len(calls) == 1
    call_id = calls[0]["call_id"]
    # Terminal 'succeeded' must reject transition back to 'executing'
    with pytest.raises(InvalidStateTransitionError):
        store.tx5_mark_executing(call_id)


def test_cli_persisted_run_stats_resolve_and_resume(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli_v03.db"
    rc = cli_main(
        [
            "run",
            "list markdown files",
            "--mock",
            "--workdir",
            str(tmp_path),
            "--db",
            str(db),
            "--session-id",
            "sess_cli_1",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "session_id=sess_cli_1" in out

    rc_stats = cli_main(["stats", "sess_cli_1", "--db", str(db), "--json"])
    assert rc_stats == 0
    stats_out = capsys.readouterr().out
    assert '"strategy": "full-history"' in stats_out

    # Resolving a non-existent call returns exit code 2
    rc_bad = cli_main(["resolve", "sess_cli_1", "call_missing", "--as", "failed", "--db", str(db)])
    assert rc_bad == 2


def test_summary_lines_capped_on_long_runs(tmp_path: Path) -> None:
    """G2 Should: verify CacheStableStrategy caps/merges summary lines on long runs."""
    strategy = CacheStableStrategy(
        artifacts_dir=tmp_path / ".artifacts",
        artifact_threshold_chars=5000,
        soft_token_threshold=100,
        keep_recent_turns=1,
        max_summary_lines=10,
    )
    groups = [[{"role": "user", "content": f"step_marker_{i:02d}"}] for i in range(25)]
    msgs = strategy._summarize_groups(groups)
    assert len(strategy._accumulated_summary_lines) <= 10
    text = msgs[0]["content"]
    assert "step_marker_00" in text  # earliest anchor preserved
    assert "step_marker_24" in text  # newest step preserved
    assert "[Merged " in text


@pytest.mark.parametrize(("outcome", "expected"), [
    ("applied", "succeeded"), ("not_applied", "failed"), ("conflict", "unknown"),
    ("probe_error", "unknown"), ("crash", "failed"),
])
def test_keyed_second_attempt_always_probes_before_stopping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, expected: str,
) -> None:
    db, store, registry, hooks = _make_env(tmp_path)
    target = tmp_path / "target.txt"
    target.write_text("before")
    execute, probe = registry.execute, registry.probe
    attempts = probes = 0

    def interrupted(name, args):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            if outcome == "applied":
                assert execute(name, args)[0]
            elif outcome == "conflict":
                target.write_text("external")
            elif outcome == "crash":
                raise SimulatedCrashError("lost second attempt")
        raise TimeoutError("unknown write outcome")

    def check(name, args, meta):
        nonlocal probes
        probes += 1
        if outcome == "probe_error" and probes == 2:
            raise OSError("cannot inspect target")
        return probe(name, args, meta)

    monkeypatch.setattr(registry, "execute", interrupted)
    monkeypatch.setattr(registry, "probe", check)
    req = ToolCallRequest(id="write", name="write_file", input={"path": target.name, "content": "after"})
    harness = AgentHarness(llm=MockLLMClient([ScriptedTurn(tool_calls=[req]), ScriptedTurn(text="done")]),
                           tools=registry, hooks=hooks, store=store, workdir=tmp_path)
    if outcome == "crash":
        with pytest.raises(SimulatedCrashError):
            harness.run("write", session_id="retry")
        store = SQLiteStore(db)
        result = AgentHarness(llm=MockLLMClient([ScriptedTurn(text="done")]), tools=registry,
                              hooks=hooks, store=store, workdir=tmp_path).resume("retry")
    else:
        result = harness.run("write", session_id="retry")
    row, = store.get_session_tool_calls("retry")
    assert row["status"] == expected
    assert row["attempt_count"] == attempts == probes == 2
    if outcome == "applied":
        assert "2 attempts recorded" in row["result_text"]
    assert target.read_text() == {"applied": "after", "conflict": "external"}.get(outcome, "before")
    assert result.status == ("waiting_human" if expected == "unknown" else "completed")
