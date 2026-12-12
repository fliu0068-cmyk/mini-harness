"""Kill a real worker during the middle write and inspect post-compaction requests."""
import json
import multiprocessing
import os
from pathlib import Path
import signal

import pytest

from mini_harness.context import CacheStableStrategy
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.storage import FaultInjector, SQLiteStore
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import ToolCallRequest


def _tools(root: Path) -> ToolRegistry:
    tools = ToolRegistry()
    register_builtin_tools(tools, root)
    return tools


def _worker(root: Path, boundary: str) -> None:
    class KillSecond(FaultInjector):
        seen = 0

        def maybe_crash(self, point: str) -> None:
            if point == boundary:
                self.seen += 1
                if self.seen == 2:
                    os.kill(os.getpid(), signal.SIGKILL)

    calls = [
        ToolCallRequest(id=name, name="write_file", input={"path": name, "content": "written"})
        for name in ("a.txt", "b.txt", "c.txt")
    ]
    AgentHarness(
        llm=MockLLMClient([ScriptedTurn(tool_calls=calls)]), tools=_tools(root),
        store=SQLiteStore(root / "state.db"), workdir=root, fault_injector=KillSecond(),
    ).run("write three files", session_id="batch")


@pytest.mark.skipif(os.name != "posix", reason="requires SIGKILL")
@pytest.mark.parametrize("case", ["before", "after", "conflict"])
def test_restart_mid_batch_and_compact(tmp_path: Path, case: str) -> None:
    point = "during_tool_exec" if case == "before" else "after_tool_before_tx6"
    worker = multiprocessing.get_context("spawn").Process(target=_worker, args=(tmp_path, point))
    worker.start()
    worker.join(20)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("worker did not reach the requested boundary")
    assert worker.exitcode == -signal.SIGKILL
    store = SQLiteStore(tmp_path / "state.db")
    rows = store.get_session_tool_calls("batch")
    assert [r["attempt_count"] for r in rows] == [1, 1, 0]
    assert rows[0]["status"] == "succeeded" and rows[1]["status"] == "executing"
    b = tmp_path / "b.txt"
    assert b.exists() == (case != "before")
    if case == "conflict":
        b.write_text("external")

    llm = MockLLMClient([
        ScriptedTurn(tool_calls=[ToolCallRequest(id="read", name="read_file", input={"path": "c.txt"})]),
        ScriptedTurn(text="done"),
    ])
    context = CacheStableStrategy(tmp_path / ".artifacts", soft_token_threshold=1, keep_recent_turns=1)
    result = AgentHarness(
        llm=llm, tools=_tools(tmp_path), store=store, workdir=tmp_path, context_strategy=context,
    ).resume("batch")
    rows = store.get_session_tool_calls("batch")
    if case == "conflict":
        assert result.status == "waiting_human" and not llm.recorded_requests
        assert [r["attempt_count"] for r in rows] == [1, 1, 0]
        assert b.read_text() == "external" and not (tmp_path / "c.txt").exists()
        return
    assert result.status == "completed"
    assert [r["attempt_count"] for r in rows] == [1, 2 if case == "before" else 1, 1, 1]
    assert all((tmp_path / name).read_text() == "written" for name in ("a.txt", "b.txt", "c.txt"))
    assert context.stats.compaction_count > 0
    messages = llm.recorded_requests[-1].messages
    assert not any(isinstance(m["content"], list) and any(
        block.get("name") == "write_file" for block in m["content"]
    ) for m in messages)
    facts = json.loads(messages[-1]["content"].split("\n", 1)[1])
    assert [(f["call_id"], f["target"], f["status"]) for f in facts] == [
        (row["call_id"], name, "succeeded") for row, name in zip(rows, ("a.txt", "b.txt", "c.txt"))
    ]
