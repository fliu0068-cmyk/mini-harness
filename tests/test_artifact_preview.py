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
