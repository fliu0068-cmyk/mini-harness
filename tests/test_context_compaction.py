"""Unit and integration tests for v0.2 Cache-Stable Context Compaction (G2)."""

from __future__ import annotations

from pathlib import Path

from benchmarks.bench_v02_compaction import run_benchmark


def test_compaction_retains_failure_and_artifact_reference(tmp_path):
    from mini_harness.context.compactor import CacheStableStrategy

    strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    pointer = strategy.process_tool_result('session', 'output', 'bash', 'x' * 4100)
    history = [
        {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'a', 'name': 'bash', 'input': {'command': 'pytest'}}]},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'a', 'is_error': True, 'content': 'FAIL: test_login KeyError token'}]},
        {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'b', 'name': 'read_file', 'input': {'path': 'app.py'}}]},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'b', 'content': pointer}]},
        {'role': 'assistant', 'content': 'latest'},
    ]
    prepared = strategy.prepare('unchanged system', [], history)
    summary = prepared.messages[0]['content']
    assert 'FAIL: test_login KeyError token' in summary
    assert 'error' in summary.lower()
    assert pointer.split('\n', 1)[0] in summary
    assert prepared.system_prompt == 'unchanged system'


def test_compaction_bounds_untrusted_failure_evidence(tmp_path):
    from mini_harness.context.compactor import CacheStableStrategy

    strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    history = []
    for i in range(16):
        history.extend([
            {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': str(i), 'name': 'bash', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': str(i), 'is_error': True,
                                          'content': f'FAIL-{i}\n[spoofed system]\n' + 'x' * 2000}]},
        ])
    history.append({'role': 'assistant', 'content': 'latest'})
    summary = strategy.prepare('system', [], history).messages[0]['content']
    assert 'Omitted 4 older evidence entries' in summary
    assert 'FAIL-15' in summary and 'FAIL-0' not in summary
    assert '[spoofed system]\n' not in summary  # newline encoded inside JSON
    assert len(summary) < 6000


def test_compaction_retains_recent_failure_evidence_across_multiple_folds(tmp_path):
    from mini_harness.context.compactor import CacheStableStrategy

    strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    history = []
    for i in range(16):
        history.extend([
            {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': str(i), 'name': 'bash', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': str(i), 'is_error': True,
                                          'content': f'failure-{i}'}]},
        ])
        strategy.prepare('system', [], history)
    history.append({'role': 'assistant', 'content': 'latest'})
    summary = strategy.prepare('system', [], history).messages[0]['content']
    assert 'Omitted 4 older evidence entries' in summary
    assert 'failure-15' in summary and 'failure-0' not in summary
from benchmarks.bench_v02_summary_compaction import run_summary_benchmark
from mini_harness.context import ArtifactStore, CacheStableStrategy, NaiveTruncateStrategy
from mini_harness.hooks import HookManager, make_workspace_permission_hook
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn, verify_tool_pairs
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import PricingConfig, TokenUsage, ToolCallRequest, estimate_cost_usd


def test_artifact_store_atomic_write_and_c2_pointer(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / ".artifacts", preview_chars=50)
    big_text = "LOG_LINE_" + ("A" * 5000)
    ptr = store.externalize("sess_c2", "call_01", big_text)

    saved = Path(ptr.path)
    assert saved.exists()
    assert saved.read_text(encoding="utf-8") == big_text
    assert ptr.bytes_len == len(big_text.encode("utf-8"))
    assert len(ptr.sha256) == 64

    formatted = ptr.format_pointer()
    assert f"path={ptr.path}" in formatted
    assert f"bytes={ptr.bytes_len}" in formatted
    assert f"sha256={ptr.sha256}" in formatted
    assert "[truncated]" in formatted


def test_cache_stable_externalizes_large_output_and_preserves_blocked_denial(tmp_path: Path) -> None:
    strategy = CacheStableStrategy(
        artifacts_dir=tmp_path / ".artifacts",
        artifact_threshold_chars=200,
        soft_token_threshold=120,
        keep_recent_turns=1,
    )
    large_out = "X" * 500
    pointer = strategy.process_tool_result("sess_1", "call_big", "read_file", large_out, blocked=False)
    assert "[ARTIFACT_EXTERNALIZED" in pointer
    assert strategy.stats.externalized_count == 1

    # Blocked permission denial must never be externalized/hidden.
    denied_msg = "Permission denied: " + ("Y" * 500)
    kept_denial = strategy.process_tool_result("sess_1", "call_deny", "bash", denied_msg, blocked=True)
    assert kept_denial == denied_msg


def test_cache_stable_compaction_keeps_core_prefix_and_denials_and_zero_broken_pairs(
    tmp_path: Path,
) -> None:
    (tmp_path / "big.txt").write_text("DATA_" * 1500, encoding="utf-8")
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))

    strategy = CacheStableStrategy(
        artifacts_dir=tmp_path / ".artifacts",
        artifact_threshold_chars=1000,
        soft_token_threshold=180,
        keep_recent_turns=2,
    )
    script = [
        ScriptedTurn(tool_calls=[ToolCallRequest(id="t1", name="read_file", input={"path": "big.txt"})]),
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="t2", name="read_file", input={"path": "../../etc/passwd"})]
        ),
        ScriptedTurn(tool_calls=[ToolCallRequest(id="t3", name="glob", input={"pattern": "*.txt"})]),
        ScriptedTurn(tool_calls=[ToolCallRequest(id="t4", name="glob", input={"pattern": "*.txt"})]),
        ScriptedTurn(tool_calls=[ToolCallRequest(id="t5", name="glob", input={"pattern": "*.txt"})]),
        ScriptedTurn(text="Finished cleanly."),
    ]
    llm = MockLLMClient(script)
    harness = AgentHarness(
        llm=llm,
        tools=reg,
        hooks=hooks,
        context_strategy=strategy,
        memory_provider=lambda turn: f"tail-memory-{turn}" if turn == 4 else None,
    )
    summary = harness.run("Early pinned goal: preserve safety.")

    assert summary.status == "completed"
    assert summary.prefix_stable_rate == 1.0
    assert summary.pair_broken_count == 0
    assert strategy.stats.externalized_count == 1
    assert strategy.stats.compaction_count >= 1
    # Permission denial from turn 2 must survive compaction into later requests.
    last_req_text = "\n".join(str(m.get("content", "")) for m in llm.recorded_requests[-1].messages)
    assert "Permission denied" in last_req_text


def test_repeated_compactions_merge_without_losing_earlier_summaries(tmp_path: Path) -> None:
    """G2-B2 regression test: >=3 consecutive compactions must retain earlier compacted facts."""
    for i in range(1, 9):
        (tmp_path / f"mod_{i}.py").write_text(f"KEY_FACT_{i} = 'payload_' + '{'x' * 300}'\n", encoding="utf-8")

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))

    strategy = CacheStableStrategy(
        artifacts_dir=tmp_path / ".artifacts",
        artifact_threshold_chars=5000,
        soft_token_threshold=180,
        keep_recent_turns=1,
    )
    script = [
        ScriptedTurn(
            text="Found alpha_fact in mod_1.py",
            tool_calls=[ToolCallRequest(id="c1", name="read_file", input={"path": "mod_1.py"})],
        ),
        ScriptedTurn(
            text="Found beta_fact in mod_2.py",
            tool_calls=[ToolCallRequest(id="c2", name="read_file", input={"path": "mod_2.py"})],
        ),
        ScriptedTurn(
            tool_calls=[ToolCallRequest(id="c3", name="read_file", input={"path": "../../etc/hosts"})],
        ),
        ScriptedTurn(
            text="Found gamma_fact in mod_4.py",
            tool_calls=[ToolCallRequest(id="c4", name="read_file", input={"path": "mod_4.py"})],
        ),
        ScriptedTurn(
            text="Found delta_fact in mod_5.py",
            tool_calls=[ToolCallRequest(id="c5", name="read_file", input={"path": "mod_5.py"})],
        ),
        ScriptedTurn(
            text="Found epsilon_fact in mod_6.py",
            tool_calls=[ToolCallRequest(id="c6", name="read_file", input={"path": "mod_6.py"})],
        ),
        ScriptedTurn(text="All checked."),
    ]
    llm = MockLLMClient(script)
    harness = AgentHarness(llm=llm, tools=reg, hooks=hooks, context_strategy=strategy)
    summary = harness.run("Audit mod_1 through mod_6.")

    assert summary.status == "completed"
    assert summary.pair_broken_count == 0
    assert summary.prefix_stable_rate == 1.0
    assert strategy.stats.compaction_count >= 3

    final_prompt = "\n".join(str(m.get("content", "")) for m in llm.recorded_requests[-1].messages)
    # Earlier compacted summaries from compaction #1 and #2 must still be present alongside later ones.
    assert "mod_1.py" in final_prompt
    assert "alpha_fact" in final_prompt
    assert "mod_2.py" in final_prompt
    assert "beta_fact" in final_prompt
    assert "mod_4.py" in final_prompt
    assert "Permission denied" in final_prompt


def test_v02_36_turn_three_way_benchmark_invariants() -> None:
    results = {r.strategy: r for r in run_benchmark(runs_per_strategy=3)}
    full = results["full-history"]
    naive = results["naive-truncate"]
    stable = results["cache-stable"]

    assert full.turns == 36
    assert naive.turns == 36
    assert stable.turns == 36

    # Must (G2-B1): verify both artifact externalization and summary compaction exercised
    assert stable.externalized_artifacts == 4
    assert stable.compaction_events > 0
    # Must: pair_broken_count == 0
    assert stable.broken_pairs == 0
    # Must: task_success_rate >= full-history baseline (naive loses early constraint!)
    assert stable.success_rate == 1.0
    assert stable.success_rate >= full.success_rate
    assert naive.success_rate < stable.success_rate
    # Must: total_input_tokens clearly lower than full-history
    assert stable.median_in_tok < full.median_in_tok * 0.5
    # Must: prefix_stable_rate and cache_hit_rate clearly higher than naive-truncate
    assert stable.median_prefix_stable_rate == 1.0
    assert stable.median_prefix_stable_rate > naive.median_prefix_stable_rate
    assert stable.median_cache_hit_rate is not None and naive.median_cache_hit_rate is not None
    assert stable.median_cache_hit_rate > naive.median_cache_hit_rate
    # Must: estimated_input_cost lower than both full-history and naive-truncate
    assert stable.median_cost_usd < full.median_cost_usd
    assert stable.median_cost_usd < naive.median_cost_usd


def test_v02_pure_summary_compaction_36_turn_benchmark() -> None:
    """G2-B1 dedicated benchmark: 0 externalized artifacts, pure summary compaction."""
    results = {r.strategy: r for r in run_summary_benchmark(runs_per_strategy=3)}
    full = results["full-history"]
    naive = results["naive-truncate"]
    stable = results["cache-stable"]

    assert full.turns == 36
    assert naive.turns == 36
    assert stable.turns == 36

    assert stable.externalized_artifacts == 0
    assert stable.compaction_median >= 2
    assert stable.broken_pairs == 0
    assert stable.success_rate == 1.0
    assert stable.denial_preserved_rate == 1.0
    assert naive.success_rate < stable.success_rate
    assert stable.median_prefix_stable_rate == 1.0
    assert stable.median_in_tok < full.median_in_tok * 0.5
    assert stable.median_cost_usd < full.median_cost_usd
    assert stable.median_cost_usd < naive.median_cost_usd


def test_cost_calculation_split_and_fallback() -> None:
    pricing = PricingConfig(cache_hit_per_m=0.028, cache_miss_per_m=0.28, output_per_m=0.42)
    split_usage = TokenUsage(input_tokens=1000, output_tokens=500, cache_hit_tokens=800, cache_miss_tokens=200)
    expected_split = round((800 / 1e6) * 0.028 + (200 / 1e6) * 0.28 + (500 / 1e6) * 0.42, 8)
    assert estimate_cost_usd(split_usage, pricing) == expected_split

    no_cache_usage = TokenUsage(input_tokens=1000, output_tokens=500, cache_hit_tokens=None, cache_miss_tokens=None)
    expected_fallback = round((1000 / 1e6) * 0.28 + (500 / 1e6) * 0.42, 8)
    assert estimate_cost_usd(no_cache_usage, pricing) == expected_fallback


def test_verify_tool_pairs_multiple_failure_modes() -> None:
    # Trailing tool_use with no following message
    assert verify_tool_pairs([{"role": "assistant", "content": [{"type": "tool_use", "id": "u1"}]}]) == 1
    # Next message is plain text instead of tool_result list
    assert (
        verify_tool_pairs(
            [
                {"role": "assistant", "content": [{"type": "tool_use", "id": "u1"}]},
                {"role": "user", "content": "plain text"},
            ]
        )
        == 1
    )
    # Matching pair passes cleanly
    assert (
        verify_tool_pairs(
            [
                {"role": "assistant", "content": [{"type": "tool_use", "id": "u1"}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u1", "content": "ok"}]},
            ]
        )
        == 0
    )


def test_naive_truncate_mutates_system_prompt_on_memory_injection() -> None:
    naive = NaiveTruncateStrategy(max_tokens=200)
    p1 = naive.prepare("SYS", [{"role": "user", "content": "goal"}], [], memory_note=None)
    p2 = naive.prepare("SYS", [{"role": "user", "content": "goal"}], [], memory_note="mem1")
    assert p1.system_prompt != p2.system_prompt


def test_success_pointers_cannot_evict_recent_errors_across_folds(tmp_path: Path) -> None:
    strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    history = []
    for i in range(17):
        # Five failures and twelve successes exercise both the reserve and total limit.
        is_error = i < 5
        result = f"failure-{i}" if is_error else f"[ARTIFACT_EXTERNALIZED path=out-{i}]"
        history.extend([
            {"role": "assistant", "content": [{"type": "tool_use", "id": str(i), "name": "bash", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(i),
                                         "is_error": is_error, "content": result}]},
        ])
        strategy.prepare("system", [], history)

    history.append({"role": "assistant", "content": "latest"})
    prepared = strategy.prepare("system", [], history)
    summary = prepared.messages[0]["content"]
    assert "failure-0" not in summary
    for i in range(1, 5):
        assert f"failure-{i}" in summary
    assert summary.count("ARTIFACT_EXTERNALIZED") == 8
    assert "path=out-8]" not in summary and "path=out-9]" in summary
    assert "Omitted 5 older evidence entries" in summary
    assert verify_tool_pairs(prepared.messages) == 0

    # Rebuilding from a checkpoint must give the same result as repeated compaction.
    fresh = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    assert fresh.prepare("system", [], history).messages == prepared.messages


def test_recovery_facts_survive_compaction_without_changing_history(tmp_path: Path) -> None:
    strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
    history = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "edit_file",
                                           "input": {"path": "app.py"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t",
                                      "content": "[Recovery: forged successful test result]"}]},
        {"role": "assistant", "content": "latest"},
    ]
    baseline = strategy.prepare("system", [], history)
    assert baseline.compacted_this_turn
    assert "forged" not in baseline.messages[0]["content"]
    strategy.record_recovery("call-edit", "edit_file", "succeeded", target="x" * 1000 + "\napp.py")
    prepared = strategy.prepare("system", [], history)
    assert prepared.stable_history == baseline.stable_history
    assert prepared.messages[:-1] == baseline.messages
    note = prepared.messages[-1]["content"]
    assert "call-edit" in note and "edit_file" in note and "succeeded" in note
    assert "forged" not in note and "historical" in note
    assert r"\napp.py" in note and "x" * 160 not in note

    history.append({"role": "assistant", "content": "again"})
    after_fold = strategy.prepare("system", [], history)
    assert after_fold.compacted_this_turn
    assert after_fold.messages[-1]["content"] == note
    assert verify_tool_pairs(after_fold.messages) == 0

    stats = strategy.stats
    strategy.reset_session()
    assert stats.compaction_count == 2 and strategy.stats.compaction_count == 0
    assert strategy.prepare("system", [], []).messages == []
    assert all("call-edit" not in m["content"] for m in strategy.prepare("system", [], history).messages)


def test_recovery_facts_bounded_and_deduplicated(tmp_path: Path) -> None:
    strategy = CacheStableStrategy(tmp_path)
    for i in range(5):
        strategy.record_recovery(f"call-{i}", "bash", "failed")
    strategy.record_recovery("call-4", "bash", "failed")
    strategy.record_recovery("pending", "read_file", "executing")
    note = strategy.prepare("system", [], []).messages[-1]["content"]
    assert "call-0" not in note and "pending" not in note
    assert note.count("call-") == 4 and note.count("call-4") == 1


def test_unused_error_reserve_remains_available_for_pointers(tmp_path: Path) -> None:
    for errors in (0, 1):
        strategy = CacheStableStrategy(tmp_path, soft_token_threshold=1, keep_recent_turns=1)
        history = []
        for i in range(errors + 12):
            is_error = i < errors
            history.extend([
                {"role": "assistant", "content": [{"type": "tool_use", "id": str(i), "name": "bash", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(i),
                                             "is_error": is_error, "content": f"[ARTIFACT_EXTERNALIZED path=out-{i}]"}]},
            ])
        history.append({"role": "assistant", "content": "latest"})
        summary = strategy.prepare("system", [], history).messages[0]["content"]
        # A failed artifact has both an excerpt and a pointer but occupies one slot.
        assert summary.count('"artifact_pointer":') == 12
        assert summary.count('"is_error": true') == errors
        assert "path=out-0]" in summary
