"""Regression tests for G3 supervisor Must items M1-M4."""

from __future__ import annotations

from pathlib import Path

import pytest

from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.storage import (
    FaultInjector,
    InvalidStateTransitionError,
    SimulatedCrashError,
    SQLiteStore,
)
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import ToolCallRequest


def _env(tmp_path: Path) -> tuple[SQLiteStore, ToolRegistry, HookManager]:
    store = SQLiteStore(tmp_path / "g3.db")
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))
    return store, reg, hooks


def test_f6_text_only_turn_resume_does_not_recall_llm(tmp_path: Path) -> None:
    """M1: TX-3 committed + TX-7 rolled back must reuse the persisted final answer."""
    store, reg, hooks = _env(tmp_path)
    fi = FaultInjector()
    fi.arm("during_tx7_checkpoint", 1)

    h1 = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="FINAL ANSWER")]),
        tools=reg,
        hooks=hooks,
        store=store,
        fault_injector=fi,
        workdir=tmp_path,
    )
    with pytest.raises(SimulatedCrashError):
        h1.run("answer me", session_id="s_text_f6")

    # Empty script: if resume calls the LLM, it raises "script exhausted".
    h2 = AgentHarness(
        llm=MockLLMClient([]),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    summary = h2.resume("s_text_f6")

    assert summary.status == "completed"
    assert summary.final_text == "FINAL ANSWER"
    assert len(h2.llm.recorded_requests) == 0  # type: ignore[attr-defined]
    assert store.get_latest_checkpoint("s_text_f6") is not None
    assert store.get_session("s_text_f6")["status"] == "completed"


def test_tool_turn_checkpoint_then_resume_continues_next_turn(tmp_path: Path) -> None:
    """R1: a completed tool turn with checkpoint must not finalize the session."""
    store, reg, hooks = _env(tmp_path)
    h1 = AgentHarness(
        llm=MockLLMClient(
            [
                ScriptedTurn(
                    tool_calls=[
                        ToolCallRequest(
                            id="tu_toolturn",
                            name="write_file",
                            input={"path": "toolturn.txt", "content": "v1"},
                        )
                    ]
                )
                # Deliberately no second response: simulate crash after TX-7
                # of the tool turn, before the next turn's LLM call.
            ]
        ),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
        max_turns=1,
    )
    first = h1.run("write then finish", session_id="s_tool_turn")
    assert first.status == "max_turns_reached"

    turn = store.get_latest_turn("s_tool_turn")
    assert turn is not None and turn["status"] == "completed"
    assert store.get_checkpoint_for_turn("s_tool_turn", turn["turn_id"]) is not None
    assert store.get_session("s_tool_turn")["status"] == "active"

    h2 = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="SECOND TURN DONE")]),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    summary = h2.resume("s_tool_turn")

    assert summary.status == "completed"
    assert summary.final_text == "SECOND TURN DONE"
    assert len(h2.llm.recorded_requests) == 1  # only the second turn
    assert store.get_session("s_tool_turn")["status"] == "completed"


def test_resume_completed_session_is_noop(tmp_path: Path) -> None:
    """M1 / Should: resuming a fully checkpointed session must not start another LLM turn."""
    store, reg, hooks = _env(tmp_path)
    h1 = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="DONE ONCE")]),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    h1.run("do it", session_id="s_done")

    h2 = AgentHarness(
        llm=MockLLMClient([]),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    summary = h2.resume("s_done")

    assert summary.status == "completed"
    assert summary.final_text == "DONE ONCE"
    assert len(h2.llm.recorded_requests) == 0  # type: ignore[attr-defined]


def test_post_tool_hook_failure_is_persisted_as_error_event(tmp_path: Path) -> None:
    """M3: PostToolUse failure must write events(error) without flipping succeeded."""
    store, reg, hooks = _env(tmp_path)

    def boom(_call, _succeeded, _output):
        raise RuntimeError("post-hook boom")

    hooks.on_post_tool(boom)

    h = AgentHarness(
        llm=MockLLMClient(
            [
                ScriptedTurn(
                    tool_calls=[ToolCallRequest(id="tu_hook", name="glob", input={"pattern": "*"})]
                ),
                ScriptedTurn(text="done"),
            ]
        ),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    summary = h.run("glob", session_id="s_hook")
    assert summary.status == "completed"

    calls = store.get_session_tool_calls("s_hook")
    assert calls[0]["status"] == "succeeded"
    events = store.get_events_after("s_hook", 0)
    assert any(e["event_type"] == "error" for e in events)


def test_resolve_rejects_terminal_tool_call(tmp_path: Path) -> None:
    """M2: resolve must go through the same state-machine validator."""
    store, reg, hooks = _env(tmp_path)
    h = AgentHarness(
        llm=MockLLMClient(
            [
                ScriptedTurn(
                    tool_calls=[ToolCallRequest(id="tu_sm", name="glob", input={"pattern": "*"})]
                ),
                ScriptedTurn(text="done"),
            ]
        ),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    h.run("glob", session_id="s_resolve_terminal")
    call = store.get_session_tool_calls("s_resolve_terminal")[0]
    with pytest.raises(InvalidStateTransitionError):
        store.record_human_resolution(
            "s_resolve_terminal", call["call_id"], "retry", note="illegal"
        )


def test_session_stats_does_not_fabricate_dup_or_lost(tmp_path: Path) -> None:
    """M4: stats must not print literal 0 for unmeasured execution counters."""
    store, reg, hooks = _env(tmp_path)
    h = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="done")]),
        tools=reg,
        hooks=hooks,
        store=store,
        workdir=tmp_path,
    )
    h.run("stats", session_id="s_stats")
    stats = store.get_session_stats("s_stats")
    assert stats is not None
    assert stats["dup_side_effects"] is None
    assert stats["lost_results"] is None
    assert "N/A" in stats["measurement_note"]
