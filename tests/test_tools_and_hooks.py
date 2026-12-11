"""Unit tests for ToolSpec contract enforcement, built-in tools, and HookManager."""

from __future__ import annotations

from pathlib import Path

import pytest

from mini_harness.hooks import HookManager, PreToolDecision, make_workspace_permission_hook
from mini_harness.tools import ToolRegistry, ToolSpec, register_builtin_tools
from mini_harness.types import ToolCallRequest
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.storage import SQLiteStore


def test_unsafe_tool_rejects_nonzero_retries() -> None:
    with pytest.raises(ValueError, match="max_retries=0"):
        ToolSpec(
            name="dangerous",
            description="unsafe",
            input_schema={"type": "object", "properties": {}},
            side_effect="unsafe",
            supports_idempotency_key=False,
            compensatable=False,
            timeout_s=5.0,
            max_retries=1,
        )


def test_keyed_idempotent_requires_flag() -> None:
    with pytest.raises(ValueError, match="supports_idempotency_key=True"):
        ToolSpec(
            name="writer",
            description="write",
            input_schema={"type": "object", "properties": {}},
            side_effect="keyed-idempotent",
            supports_idempotency_key=False,
            compensatable=True,
            timeout_s=5.0,
            max_retries=1,
        )


def test_builtin_tools_crud_and_sorted_schema(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)

    schemas = reg.llm_schemas()
    names = [s["name"] for s in schemas]
    assert names == sorted(names)
    assert set(names) == {"bash", "edit_file", "glob", "grep", "read_file", "write_file"}

    ok, msg = reg.execute("write_file", {"path": "a/hello.txt", "content": "hello world\nline2"})
    assert ok and "Wrote" in msg

    ok, content = reg.execute("read_file", {"path": "a/hello.txt"})
    assert ok and "hello world" in content

    ok, msg = reg.execute("edit_file", {"path": "a/hello.txt", "old_text": "world", "new_text": "harness"})
    assert ok and "Edited" in msg

    ok, hits = reg.execute("grep", {"pattern": "harness"})
    assert ok and "a/hello.txt:1: hello harness" in hits

    ok, matched = reg.execute("glob", {"pattern": "**/*.txt"})
    assert ok and "a/hello.txt" in matched

    ok, out = reg.execute("bash", {"command": "echo ok_from_bash"})
    assert ok and out == "ok_from_bash"


def test_bash_nonzero_exit_preserves_output_and_records_failure(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    assert reg.get_spec("bash").side_effect == "unsafe"
    assert reg.get_spec("bash").max_retries == 0
    assert reg.execute("bash", {"command": "printf success"}) == (True, "success")
    call = ToolCallRequest(id="bash-fails", name="bash", input={
        "command": "printf x >> effect.txt; printf out; printf err >&2; exit 7"
    })
    llm = MockLLMClient([ScriptedTurn(tool_calls=[call]), ScriptedTurn(text="done")])
    store = SQLiteStore(tmp_path / "test.db")
    result = AgentHarness(llm=llm, tools=reg, hooks=HookManager(), store=store, workdir=tmp_path).run("run", session_id="bash-test")
    assert result.status == "completed"
    row = store.get_session_tool_calls("bash-test")[0]
    assert row["status"] == "failed" and row["attempt_count"] == 1
    assert "exit status 7" in row["result_text"]
    assert "out" in row["result_text"] and "err" in row["result_text"]
    assert (tmp_path / "effect.txt").read_text() == "x"
    blocks = [b for m in llm.recorded_requests[1].messages for b in (m.get("content") if isinstance(m.get("content"), list) else []) if isinstance(b, dict) and b.get("tool_use_id") == "bash-fails"]
    assert len(blocks) == 1 and "exit status 7" in blocks[0]["content"]
    assert blocks[0]["is_error"] is True


def test_read_file_pagination_and_workspace_boundary(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    (tmp_path / "long.txt").write_text("\n".join(f"行 {i}" for i in range(1, 1501)), encoding="utf-8")
    ok, result = reg.execute("read_file", {"path": "long.txt", "offset": 1499, "limit": 2})
    assert ok and result == "行 1499\n行 1500"
    assert reg.execute("read_file", {"path": "long.txt", "offset": 1501}) == (True, "")
    assert reg.execute("read_file", {"path": "long.txt", "limit": 1}) == (True, "行 1\n... (1499 more lines)")
    for offset in (0, -1, True, "2"):
        ok, message = reg.execute("read_file", {"path": "long.txt", "offset": offset})
        assert not ok and "offset" in message
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)
    for path in (str(outside), "link.txt"):
        ok, message = reg.execute("read_file", {"path": path, "offset": 1})
        assert not ok and "escapes workspace" in message
    schema = next(s for s in reg.llm_schemas() if s["name"] == "read_file")
    assert schema["input_schema"]["properties"]["offset"]["minimum"] == 1


def test_grep_does_not_follow_workspace_symlinks_outside(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("SYNTHETIC_SECRET_948\n", encoding="utf-8")
    (root / "outside-link.txt").symlink_to(outside)
    (root / "inside.txt").write_text("SYNTHETIC_SECRET_948 inside\n", encoding="utf-8")
    (root / "inside-link.txt").symlink_to(root / "inside.txt")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("SYNTHETIC_SECRET_948\n", encoding="utf-8")
    (root / "external-dir").symlink_to(outside_dir, target_is_directory=True)
    reg = ToolRegistry()
    register_builtin_tools(reg, root)
    for path in (".", str(root)):
        ok, output = reg.execute("grep", {"pattern": "SYNTHETIC_SECRET_948", "path": path})
        assert ok and "inside.txt:1:" in output
        assert "outside-link.txt" not in output and "external-dir" not in output
    for path in ("outside-link.txt", "external-dir", str(outside)):
        ok, output = reg.execute("grep", {"pattern": "SYNTHETIC_SECRET_948", "path": path})
        assert not ok and "escapes workspace" in output


def test_permission_hook_blocks_escape_and_deny_list(tmp_path: Path) -> None:
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(tmp_path))

    escape_call = ToolCallRequest(id="c1", name="read_file", input={"path": "../etc/passwd"})
    d1 = hooks.fire_pre_tool(escape_call)
    assert not d1.allowed and d1.decision == "deny_policy"

    deny_bash = ToolCallRequest(id="c2", name="bash", input={"command": "sudo ls"})
    d2 = hooks.fire_pre_tool(deny_bash)
    assert not d2.allowed and d2.decision == "deny_policy"

    rm_bash = ToolCallRequest(id="c3", name="bash", input={"command": "rm temp.txt"})
    d3 = hooks.fire_pre_tool(rm_bash)
    assert not d3.allowed and d3.decision == "deny_user"

    safe_call = ToolCallRequest(id="c4", name="read_file", input={"path": "inside.txt"})
    d4 = hooks.fire_pre_tool(safe_call)
    assert d4.allowed and d4.decision == "allow"


def test_post_tool_hook_exception_does_not_crash() -> None:
    hooks = HookManager()

    def broken_hook(_call: ToolCallRequest, _ok: bool, _out: str) -> None:
        raise RuntimeError("logging sink down")

    hooks.on_post_tool(broken_hook)
    call = ToolCallRequest(id="c1", name="read_file", input={"path": "x.txt"})
    errors = hooks.fire_post_tool(call, True, "ok")
    assert len(errors) == 1
    assert "RuntimeError" in errors[0]
