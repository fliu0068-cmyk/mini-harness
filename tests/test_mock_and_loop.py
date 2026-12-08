"""Unit tests for MockLLMClient LCP cache behavior and AgentHarness baseline loop."""

from __future__ import annotations

from pathlib import Path

from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn, verify_tool_pairs
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import LLMRequest, ToolCallRequest


def test_mock_llm_lcp_cache_hits_on_append_and_drops_on_prefix_mutation() -> None:
    llm = MockLLMClient([ScriptedTurn(text="t1"), ScriptedTurn(text="t2"), ScriptedTurn(text="t3")])
    tools = [{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}]

    r1 = llm.complete(
        LLMRequest(
            system_prompt="SYS_FROZEN_" + "A" * 200,
            tools=tools,
            messages=[{"role": "user", "content": "msg1"}],
            turn_index=1,
            core_prefix_hash="c1",
            full_prefix_hash="f1",
        )
    )
    assert r1.usage.cache_hit_tokens == 0
    assert r1.usage.cache_miss_tokens == r1.usage.input_tokens

    # Turn 2 appends a new message without mutating system/tools/earlier messages -> high LCP hit
    r2 = llm.complete(
        LLMRequest(
            system_prompt="SYS_FROZEN_" + "A" * 200,
            tools=tools,
            messages=[
                {"role": "user", "content": "msg1"},
                {"role": "assistant", "content": [{"type": "text", "text": "t1"}]},
                {"role": "user", "content": "msg2"},
            ],
            turn_index=2,
            core_prefix_hash="c1",
            full_prefix_hash="f2",
        )
    )
    assert r2.usage.cache_hit_tokens is not None
    assert r2.usage.cache_hit_tokens >= r1.usage.input_tokens - 5

    # Turn 3 mutates system prompt -> LCP drops near zero
    r3 = llm.complete(
        LLMRequest(
            system_prompt="SYS_MUTATED_" + "A" * 200,
            tools=tools,
            messages=[
                {"role": "user", "content": "msg1"},
                {"role": "assistant", "content": [{"type": "text", "text": "t1"}]},
                {"role": "user", "content": "msg2"},
            ],
            turn_index=3,
            core_prefix_hash="c2",
            full_prefix_hash="f3",
        )
    )
    assert r3.usage.cache_hit_tokens is not None
    assert r3.usage.cache_hit_tokens < r2.usage.cache_hit_tokens // 2


def test_agent_harness_multi_turn_mock_run_and_metrics(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))

    llm = MockLLMClient(
        [
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(
                        id="tu_1",
                        name="write_file",
                        input={"path": "notes.txt", "content": "alpha beta"},
                    )
                ],
                output_tokens=20,
            ),
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(id="tu_2", name="read_file", input={"path": "notes.txt"})
                ],
                output_tokens=15,
            ),
            ScriptedTurn(
                text="Done: wrote and read notes.txt.",
                output_tokens=18,
            ),
        ]
    )

    harness = AgentHarness(llm=llm, tools=reg, hooks=hooks)
    summary = harness.run("Create notes.txt and read it back.")

    assert summary.status == "completed"
    assert summary.turns == 3
    assert summary.pair_broken_count == 0
    assert summary.prefix_stable_rate == 1.0
    assert summary.cache_hit_rate is not None and summary.cache_hit_rate > 0.3
    assert summary.total_cost_usd > 0
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "alpha beta"
    # Turn 2 and Turn 3 core_prefix_changed must be False, while full_prefix_changed is True on append
    assert summary.turn_metrics[1].core_prefix_changed is False
    assert summary.turn_metrics[1].full_prefix_changed is True
    assert summary.turn_metrics[2].core_prefix_changed is False


def test_agent_harness_permission_denial_returned_as_tool_result(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))

    llm = MockLLMClient(
        [
            ScriptedTurn(
                tool_calls=[
                    ToolCallRequest(id="tu_bad", name="bash", input={"command": "sudo whoami"})
                ]
            ),
            ScriptedTurn(text="Understood, sudo is blocked."),
        ]
    )

    harness = AgentHarness(llm=llm, tools=reg, hooks=hooks)
    summary = harness.run("Run sudo whoami")

    assert summary.status == "completed"
    assert summary.pair_broken_count == 0
    # Verify blocked tool result was delivered cleanly on Turn 2
    turn2_messages = llm.recorded_requests[1].messages
    last_msg = turn2_messages[-1]
    assert last_msg["role"] == "user"
    assert last_msg["content"][0]["tool_use_id"] == "tu_bad"
    assert "Permission denied" in last_msg["content"][0]["content"]


def test_no_cache_usage_never_fabricates_hit_rate(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    llm = MockLLMClient([ScriptedTurn(text="hi")], report_cache_usage=False)
    harness = AgentHarness(llm=llm, tools=reg)
    summary = harness.run("hello")
    assert summary.cache_hit_rate is None
    assert summary.total_cache_hit_tokens is None
    assert summary.total_cost_usd > 0


def test_verify_tool_pairs_detects_missing_result() -> None:
    broken_msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "id1", "name": "glob", "input": {}}]},
        {"role": "user", "content": "forgot tool_result"},
    ]
    assert verify_tool_pairs(broken_msgs) == 1
