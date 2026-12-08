"""Unit tests for ToolSpec contract enforcement, built-in tools, and HookManager."""

from __future__ import annotations

from pathlib import Path

import pytest

from mini_harness.hooks import HookManager, PreToolDecision, make_workspace_permission_hook
from mini_harness.tools import ToolRegistry, ToolSpec, register_builtin_tools
from mini_harness.types import ToolCallRequest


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
