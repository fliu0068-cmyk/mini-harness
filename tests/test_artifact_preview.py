"""Verify what the model can see and what remains accessible through tools."""

from pathlib import Path

from mini_harness.context.artifacts import ArtifactStore
from mini_harness.context.compactor import CacheStableStrategy
from mini_harness.tools import ToolRegistry, register_builtin_tools


def test_bash_preview_preserves_tail_clue_and_middle_is_retrievable(tmp_path: Path) -> None:
    strategy = CacheStableStrategy(tmp_path / ".artifacts")
    log = (
        "pytest 开始\n" + "progress\n" * 300
        + "test_expire\nAssertionError: expected 100\n"
        + "progress\n" * 300 + "FAILED tests/cache.py::test_expire"
    )
    strategy.process_tool_result("s", "source", "read_file", log)
    strategy.process_tool_result("s", "command", "bash", log)
    source, command = strategy.stats.artifacts
    assert source.preview == log[:240] + "... [truncated]"
    assert command.preview.startswith(log[:80])
    assert command.preview.endswith(log[-160:])
    assert len(command.preview) == len(source.preview)
    assert "AssertionError" not in command.preview
    assert Path(command.path).read_bytes() == log.encode()
    assert command.sha256 == source.sha256

    tools = ToolRegistry()
    register_builtin_tools(tools, tmp_path)
    pattern = command.preview.rsplit("::", 1)[1]
    ok, hits = tools.execute("grep", {"pattern": pattern, "path": command.path})
    assert ok and ":302: test_expire" in hits
    ok, excerpt = tools.execute("read_file", {"path": command.path, "offset": 302, "limit": 2})
    assert ok and "AssertionError: expected 100" in excerpt


def test_short_command_preview_does_not_overlap(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path, preview_chars=6)
    assert store.externalize("s", "a", "abcdef", head_tail=True).preview == "abcdef"
    preview = store.externalize("s", "b", "abcdefg", head_tail=True).preview
    assert preview.startswith("ab") and preview.endswith("defg")


def test_failed_command_inline_budget_and_fallback(tmp_path: Path) -> None:
    from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
    from mini_harness.storage import SQLiteStore
    from mini_harness.types import ToolCallRequest

    def run(label, size=5200, *, persistent=False, success=False, batch=False,
            prompt="diagnose", limit=6000, char="x"):
        tools = ToolRegistry()
        register_builtin_tools(tools, tmp_path)
        calls = [ToolCallRequest(id="run", name="bash", input={"command": "pytest"})]
        if batch:
            calls.append(ToolCallRequest(id="other", name="bash", input={"command": "pytest"}))
        # Supply fixed results only. Never run a model-provided command.
        tools.execute = lambda name, args: (success, char * 500 + "ROOT_CAUSE" + char * (size - 510))
        llm = MockLLMClient([ScriptedTurn(tool_calls=calls), ScriptedTurn(text="done")])
        strategy = CacheStableStrategy(tmp_path / ".artifacts", soft_token_threshold=limit)
        store = SQLiteStore(tmp_path / "state.db") if persistent else None
        AgentHarness(llm=llm, tools=tools, context_strategy=strategy, store=store,
                     workdir=tmp_path).run(prompt, session_id=label)
        block = llm.recorded_requests[1].messages[-1]["content"][0]
        assert bool(block.get("is_error")) == (not success)
        if size > 4000:
            pointer = strategy.stats.artifacts[0]
            assert "ROOT_CAUSE" in Path(pointer.path).read_text()
            assert pointer.sha256 in block["content"]
            if store:
                row = store.get_session_tool_calls(label)[0]
                assert row["artifact_sha256"] == pointer.sha256
                assert row["result_text"] == block["content"]
        return "ROOT_CAUSE" in block["content"]

    assert run("short", 4000)
    assert run("medium", 4001)
    assert run("saved", 8000, persistent=True)
    assert not run("long", 8001)
    assert not run("batch", batch=True)
    assert not run("success", success=True)
    assert not run("tight", limit=1000)
    assert not run("history", prompt="history " * 3000)
    assert not run("unicode", 8000, char="测")
