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


def test_cache_stable_read_pages_reconstruct_long_unicode_without_nested_artifacts(tmp_path: Path) -> None:
    import re
    from mini_harness.context import CacheStableStrategy

    text = "一" * 6100 + "\r\n" + "long output\n" * 500 + "尾\n"
    (tmp_path / ".artifacts").mkdir()
    (tmp_path / ".artifacts" / "artifact.txt").write_text(text, encoding="utf-8")
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=400)
    AgentHarness(llm=MockLLMClient([]), tools=reg, context_strategy=strategy)
    cursor, chunks = None, []
    for _ in range(100):
        with reg.read_page_policy(400, (tmp_path / ".artifacts").resolve()):
            ok, page = reg.execute("read_file", {"path": ".artifacts/artifact.txt", **({"cursor": cursor} if cursor else {})})
        assert ok and len(page) <= 400
        assert strategy.process_tool_result("s", "r", "read_file", page) == page
        match = re.search(r"\n\[CONTINUE cursor=(v1:[0-9a-f]+:\d+:\d+)\]$", page)
        if not match:
            chunks.append(page)
            break
        chunks.append(page[:match.start()])
        cursor = match.group(1)
    else:
        pytest.fail("pagination did not finish")
    assert "".join(chunks) == text
    assert strategy.stats.externalized_count == 0


def test_limited_source_read_is_direct_paged_with_bounded_range(tmp_path: Path) -> None:
    import re
    from mini_harness.context import CacheStableStrategy

    lines = ['first', '中' * 450, 'three', 'unrequested']
    (tmp_path / 'source.txt').write_text('\n'.join(lines), encoding='utf-8')
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / '.artifacts', artifact_threshold_chars=200)
    chunks, cursor = [], None
    for _ in range(10):
        args = {'path': 'source.txt', **({'cursor': cursor} if cursor else {'offset': 2, 'limit': 2})}
        with reg.read_page_policy(200, (tmp_path / '.artifacts').resolve()):
            ok, page = reg.execute('read_file', args)
        assert ok and len(page) <= 200
        assert strategy.process_tool_result('s', 'c', 'read_file', page) == page
        m = re.search(r'\n\[CONTINUE cursor=([^]]+)\]$', page)
        if m:
            chunks.append(page[:m.start()]); cursor = m.group(1)
        else:
            chunks.append(page.split('\n[SOURCE_CONTINUE', 1)[0]); break
    else:
        pytest.fail('pagination did not finish')
    assert ''.join(chunks) == '\n'.join(lines[1:3])
    assert 'offset=4' in page and 'unrequested' not in page


def test_source_read_cursor_boundaries_and_compatibility(tmp_path: Path) -> None:
    import re
    from mini_harness.context import CacheStableStrategy

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    source = tmp_path / 'source.txt'
    source.write_bytes(('开始\r\n' + '中' * 400 + '\r\n尾\r\n更多').encode())
    strategy = CacheStableStrategy(tmp_path / '.artifacts', artifact_threshold_chars=200)
    call = ToolCallRequest(id='read', name='read_file', input={'path': 'source.txt', 'offset': 2, 'limit': 2})
    llm = MockLLMClient([ScriptedTurn(tool_calls=[call]), ScriptedTurn(text='done')])
    AgentHarness(llm=llm, tools=reg, context_strategy=strategy).run('read')
    page = llm.recorded_requests[1].messages[-1]['content'][0]['content']
    assert page.startswith('中') and '[CONTINUE cursor=v2:' in page
    assert 'ARTIFACT_EXTERNALIZED' not in page
    cursor = re.search(r'\[CONTINUE cursor=([^]]+)\]', page).group(1)
    with reg.read_page_policy(200, (tmp_path / '.artifacts').resolve()):
        assert not reg.execute('read_file', {'path': 'source.txt', 'cursor': cursor, 'limit': 2})[0]
        assert not reg.execute('read_file', {'path': 'source.txt', 'cursor': cursor.replace('v2:', 'v1:')})[0]
    assert reg.execute('read_file', {'path': 'source.txt', 'offset': 1, 'limit': 1}) == (True, '开始\n... (3 more lines)')


def test_limited_source_footer_too_long_fails_visibly(tmp_path: Path) -> None:
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    name = 'x' * 120
    (tmp_path / name).write_text('one\ntwo', encoding='utf-8')
    with reg.read_page_policy(100, (tmp_path / '.artifacts').resolve()):
        ok, message = reg.execute('read_file', {'path': name, 'limit': 1})
    assert not ok and 'threshold' in message


def test_read_page_low_threshold_is_a_visible_error_and_full_history_unchanged(tmp_path: Path) -> None:
    from mini_harness.context import CacheStableStrategy

    text = "x" * 300
    (tmp_path / "long.txt").write_text(text, encoding="utf-8")
    full = ToolRegistry()
    register_builtin_tools(full, tmp_path)
    AgentHarness(llm=MockLLMClient([]), tools=full)
    assert full.execute("read_file", {"path": "long.txt"}) == (True, text)
    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=10)
    (tmp_path / ".artifacts").mkdir()
    (tmp_path / ".artifacts" / "long.txt").write_text(text, encoding="utf-8")
    llm = MockLLMClient([ScriptedTurn(tool_calls=[ToolCallRequest(id="read", name="read_file", input={"path": ".artifacts/long.txt"})]), ScriptedTurn(text="done")])
    AgentHarness(llm=llm, tools=reg, context_strategy=strategy).run("read")
    result = llm.recorded_requests[1].messages[-1]["content"][0]
    assert result["is_error"] is True
    assert "threshold" in result["content"].lower()
    assert "ARTIFACT_EXTERNALIZED" not in result["content"]


def test_read_artifact_cursor_respects_offset_limit_and_preserves_unicode(tmp_path: Path) -> None:
    import re
    from mini_harness.context import CacheStableStrategy

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=200)
    AgentHarness(llm=MockLLMClient([]), tools=reg, context_strategy=strategy)
    text = "skip\n" + "中" * 500 + "\ntail"
    pointer = strategy.artifact_store.externalize("s", "large", text)
    cursor, fragments = None, []
    for _ in range(10):
        with reg.read_page_policy(200, (tmp_path / ".artifacts").resolve()):
            args = {"path": pointer.path, "limit": 2, **({"cursor": cursor} if cursor else {"offset": 2})}
            ok, page = reg.execute("read_file", args)
        assert ok and len(page) <= 200
        match = re.search(r"\n\[CONTINUE cursor=(v1:[0-9a-f]+:\d+:\d+)\]$", page)
        if not match:
            fragments.append(page)
            break
        fragments.append(page[:match.start()])
        cursor = match.group(1)
    assert "".join(fragments) == text[len("skip\n"):]
    for invalid in (-1, True, "1"):
        ok, message = reg.execute("read_file", {"path": pointer.path, "char_offset": invalid})
        assert not ok and "char_offset" in message


def test_shared_registry_read_policy_is_scoped_to_each_harness(tmp_path: Path) -> None:
    from mini_harness.context import CacheStableStrategy

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=200)
    pointer = strategy.artifact_store.externalize("s", "long", "x" * 800)
    def make_llm():
        return MockLLMClient([ScriptedTurn(tool_calls=[ToolCallRequest(id="read", name="read_file", input={"path": pointer.path})]), ScriptedTurn(text="done")])
    paged_llm, full_llm = make_llm(), make_llm()
    paged = AgentHarness(llm=paged_llm, tools=reg, context_strategy=strategy)
    full = AgentHarness(llm=full_llm, tools=reg)
    paged.run("read")
    full.run("read")
    paged_result = paged_llm.recorded_requests[1].messages[-1]["content"][0]["content"]
    full_result = full_llm.recorded_requests[1].messages[-1]["content"][0]["content"]
    assert "[CONTINUE cursor=" in paged_result and len(paged_result) <= 200
    assert full_result == "x" * 800


def test_persistent_low_threshold_pagination_error_remains_visible(tmp_path: Path) -> None:
    from mini_harness.context import CacheStableStrategy

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=10)
    pointer = strategy.artifact_store.externalize("s", "large", "x" * 300)
    llm = MockLLMClient([ScriptedTurn(tool_calls=[ToolCallRequest(id="read", name="read_file", input={"path": pointer.path})]), ScriptedTurn(text="done")])
    store = SQLiteStore(tmp_path / "session.db")
    AgentHarness(llm=llm, tools=reg, context_strategy=strategy, store=store, workdir=tmp_path).run("read", session_id="s")
    result = llm.recorded_requests[1].messages[-1]["content"][0]
    assert result["is_error"] is True
    assert "threshold" in result["content"].lower()
    assert "ARTIFACT_EXTERNALIZED" not in result["content"]


def test_cursor_is_bound_to_path_and_source_continuation_is_unambiguous(tmp_path: Path) -> None:
    import re
    from mini_harness.context import CacheStableStrategy

    reg = ToolRegistry()
    register_builtin_tools(reg, tmp_path)
    strategy = CacheStableStrategy(tmp_path / ".artifacts", artifact_threshold_chars=200)
    pointer = strategy.artifact_store.externalize("s", "large", "一" * 600)
    another = strategy.artifact_store.externalize("s", "another", "一" * 600)
    with reg.read_page_policy(200, (tmp_path / ".artifacts").resolve()):
        ok, page = reg.execute("read_file", {"path": pointer.path})
        assert ok
        cursor = re.search(r"\[CONTINUE cursor=([^]]+)\]$", page).group(1)
        for invalid in ("v2:abc:1:0", "x" * 101, cursor + "junk"):
            ok, message = reg.execute("read_file", {"path": pointer.path, "cursor": invalid})
            assert not ok and "cursor" in message
        assert not reg.execute("read_file", {"path": another.path, "cursor": cursor})[0]
        assert not reg.execute("read_file", {"path": pointer.path, "cursor": cursor, "offset": 2})[0]
        (tmp_path / "source.txt").write_text("a\nb\nc", encoding="utf-8")
        ok, source = reg.execute("read_file", {"path": "source.txt", "offset": 2, "limit": 1})
        assert ok and '[SOURCE_CONTINUE path="source.txt" offset=3]' in source
    assert reg.execute("read_file", {"path": "source.txt", "offset": 2, "limit": 1}) == (True, "b\n... (1 more lines)")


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
