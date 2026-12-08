#!/usr/bin/env python3
"""One-command deterministic demo for mini-harness (v0.5 / G5).

No network, no API key, no external services. Everything runs against the
deterministic ``MockLLMClient`` on a temporary workspace and finishes in a few
seconds:

1. **Cache-stable compaction** -- 36-turn three-way comparison
   (``full-history`` / ``naive-truncate`` / ``cache-stable``) reporting input
   tokens, cache hit rate, input cost, task success and broken tool pairs.
2. **Crash-consistent resume** -- inject a crash between "tool executed" and
   "result committed" (the F5 fault point), restart, and prove the side effect is
   not re-executed while the session still completes.
3. **Background concurrency + 429 backoff** -- a fixed worker pool never exceeds
   ``max_concurrency`` (independently verified from child-process log lines), and
   a bounded exponential backoff ends in a clean failure instead of retrying
   forever.

Usage (from the repository root)::

    python scripts/demo.py
    python scripts/demo.py --real-smoke   # optional live one-turn smoke test
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
BENCH_DIR = REPO_ROOT / "benchmarks"
for path in (str(SRC_DIR), str(BENCH_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from mini_harness.hooks import HookManager, make_workspace_permission_hook  # noqa: E402
from mini_harness.loop import (  # noqa: E402
    AgentHarness,
    MockLLMClient,
    RetryPolicy,
    RetryableLLMError,
    RetryingLLMClient,
    ScriptedTurn,
)
from mini_harness.storage import (  # noqa: E402
    FaultInjector,
    SimulatedCrashError,
    SQLiteStore,
)
from mini_harness.tools import (  # noqa: E402
    BackgroundTaskManager,
    TaskState,
    ToolRegistry,
    register_builtin_tools,
)
from mini_harness.types import LLMRequest, LLMResponse, TokenUsage, ToolCallRequest  # noqa: E402

SEPARATOR = "=" * 78
EARLY_CONSTRAINT_NOTE = (
    "Section 1 reuses the archived G2 benchmark workload (36 turns, 4 oversized "
    "tool outputs, 1 permission denial, 3 memory injections, early hard constraint)."
)


def _header(title: str) -> None:
    print()
    print(SEPARATOR)
    print(title)
    print(SEPARATOR)


def _check(label: str, ok: bool, detail: str = "") -> bool:
    suffix = f" ({detail})" if detail else ""
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}{suffix}")
    return ok


# ---------------------------------------------------------------------------
# 1. Cache-stable compaction three-way comparison
# ---------------------------------------------------------------------------
def demo_cache_compaction() -> bool:
    _header("1) Cache-stable compaction: full-history vs naive-truncate vs cache-stable")
    print(EARLY_CONSTRAINT_NOTE)
    print("  (Mock LLM, byte-level LCP cache simulation; same workload for all three)")
    try:
        from bench_v02_compaction import format_markdown_table, run_benchmark
    except ImportError as exc:  # pragma: no cover - defensive
        print(f"  [FAIL] cannot import archived benchmark: {exc}")
        return False

    started = time.monotonic()
    results = run_benchmark(runs_per_strategy=3)
    elapsed = round(time.monotonic() - started, 2)
    print()
    print(format_markdown_table(results))
    print()

    by_name = {row.strategy: row for row in results}
    full = by_name["full-history"]
    naive = by_name["naive-truncate"]
    stable = by_name["cache-stable"]
    token_reduction = 1.0 - stable.median_in_tok / full.median_in_tok
    cost_reduction = 1.0 - stable.median_cost_usd / full.median_cost_usd
    ok = True
    ok &= _check(
        "cache-stable uses fewer input tokens than full-history",
        stable.median_in_tok < full.median_in_tok,
        f"{stable.median_in_tok:,} vs {full.median_in_tok:,} tok, -{token_reduction:.1%}",
    )
    ok &= _check(
        "cache-stable input cost is lower than full-history",
        stable.median_cost_usd < full.median_cost_usd,
        f"${stable.median_cost_usd:.6f} vs ${full.median_cost_usd:.6f}, -{cost_reduction:.1%}",
    )
    ok &= _check(
        "cache-stable keeps 100% core-prefix stability",
        stable.median_prefix_stable_rate >= 0.9999,
        f"{stable.median_prefix_stable_rate:.2%}",
    )
    ok &= _check(
        "cache-stable keeps the early hard constraint (success rate)",
        stable.success_rate >= 0.9999,
        f"{stable.success_rate:.2%} success vs naive {naive.success_rate:.2%}",
    )
    ok &= _check(
        "no tool_use/tool_result pair is broken",
        stable.broken_pairs == 0 and full.broken_pairs == 0 and naive.broken_pairs == 0,
        "broken_pairs=0",
    )
    ok &= _check(
        "naive-truncate is a designed counter-example (success 0% / higher cost)",
        naive.success_rate < stable.success_rate,
        f"naive cost ${naive.median_cost_usd:.6f} > cache-stable ${stable.median_cost_usd:.6f}",
    )
    print(f"  (workload wall time {elapsed}s)")
    return bool(ok)


# ---------------------------------------------------------------------------
# 2. Crash-consistent resume without duplicate side effects
# ---------------------------------------------------------------------------
def _count_tool_executions(registry: ToolRegistry, tool_name: str) -> dict[str, int]:
    counter = {tool_name: 0}
    original = registry.execute

    def counted(name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if name == tool_name:
            counter[tool_name] += 1
        return original(name, args)

    registry.execute = counted  # type: ignore[method-assign]
    return counter


def demo_crash_resume(workspace: Path) -> bool:
    _header("2) Crash-consistent resume: crash after tool ran, before its result was committed")
    db_path = workspace / "demo.db"
    store = SQLiteStore(db_path)
    registry = ToolRegistry()
    register_builtin_tools(registry, workspace)
    hooks = HookManager()
    hooks.on_pre_tool(make_workspace_permission_hook(workspace))
    executions = _count_tool_executions(registry, "write_file")

    target = workspace / "demo_output.txt"
    injector = FaultInjector()
    injector.arm("after_tool_before_tx6", 1)  # F5 crash point
    crashed = False
    try:
        AgentHarness(
            llm=MockLLMClient(
                [
                    ScriptedTurn(
                        tool_calls=[
                            ToolCallRequest(
                                id="call_demo",
                                name="write_file",
                                input={"path": target.name, "content": "v0.5 resume demo"},
                            )
                        ]
                    )
                ]
            ),
            tools=registry,
            hooks=hooks,
            store=store,
            fault_injector=injector,
            workdir=workspace,
        ).run("write the demo output file", session_id="sess_demo")
    except SimulatedCrashError:
        crashed = True

    calls_after_crash = store.get_session_tool_calls("sess_demo")
    status_after_crash = calls_after_crash[0]["status"] if calls_after_crash else "missing"
    file_existed_after_crash = target.exists()
    executions_after_crash = executions["write_file"]

    resumed = AgentHarness(
        llm=MockLLMClient([ScriptedTurn(text="RESUME_DEMO_OK")]),
        tools=registry,
        hooks=hooks,
        store=store,
        workdir=workspace,
    ).resume("sess_demo")

    resumed_calls = store.get_session_tool_calls("sess_demo")
    final_status = resumed_calls[0]["status"] if resumed_calls else "missing"
    resume_ms = resumed.resume_info.resume_ms if resumed.resume_info else 0.0
    duplicate_executions = max(0, executions["write_file"] - 1)
    file_content = target.read_text(encoding="utf-8") if target.exists() else ""

    print(
        f"  crash injected: {crashed} | file existed after crash: {file_existed_after_crash} | "
        f"ledger status after crash: {status_after_crash!r}"
    )
    print(
        f"  resume: status={resumed.status!r} final_text={resumed.final_text!r} "
        f"resume_ms={resume_ms:.2f} ledger status={final_status!r}"
    )
    print(
        f"  actual write_file executions: {executions['write_file']} "
        f"(1 expected: executed before crash, recovered by hash probe after crash)"
    )
    ok = True
    ok &= _check("crash was injected at the F5 boundary", crashed)
    ok &= _check("the tool really ran before the crash and the file exists", file_existed_after_crash)
    ok &= _check("resume completes the session", resumed.status == "completed")
    ok &= _check(
        "resume continues the next turn exactly once (no lost work)",
        resumed.final_text == "RESUME_DEMO_OK" and resumed.turns >= 1,
    )
    ok &= _check(
        "no duplicate side effect (write_file executed exactly once)",
        executions["write_file"] == 1 and duplicate_executions == 0,
        f"executions={executions['write_file']}",
    )
    ok &= _check("file content is correct", file_content == "v0.5 resume demo")
    ok &= _check(
        "SQLite ledger ends at succeeded and DB integrity is ok",
        final_status == "succeeded" and store.integrity_check() == "ok",
        f"status={final_status}, integrity={store.integrity_check()}",
    )
    return bool(ok)


# ---------------------------------------------------------------------------
# 3a. Background concurrency cap
# ---------------------------------------------------------------------------
def _child_log_peak(log_path: Path) -> tuple[int, int, int]:
    active = peak = starts = ends = 0
    for token in log_path.read_text(encoding="utf-8").split():
        if token == "START":
            starts += 1
            active += 1
            peak = max(peak, active)
        elif token == "END":
            ends += 1
            active -= 1
    return peak, starts, ends


def demo_background_concurrency(workspace: Path) -> bool:
    _header("3a) Background concurrency: structural cap + bounded backpressure")
    max_concurrency = 3
    total = 9
    log = workspace / "concurrency.log"
    manager = BackgroundTaskManager(
        max_concurrency=max_concurrency,
        max_pending=16,
        workdir=workspace,
        poll_interval_s=0.01,
    )
    started = time.monotonic()
    depth_samples: list[int] = []
    stop_sampling = threading.Event()

    def _sample_queue_depth() -> None:
        while not stop_sampling.is_set():
            depth_samples.append(manager.queue_depth)
            time.sleep(0.005)

    sampler = threading.Thread(target=_sample_queue_depth, daemon=True)
    sampler.start()
    try:
        command = f"sh -c 'echo START >> {log}; sleep 0.12; echo END >> {log}'"
        tasks = [manager.submit(command) for _ in range(total)]
        manager.collect_all(timeout=60)
        manager_peak = manager.peak_active
        succeeded = sum(1 for task in tasks if task.state is TaskState.SUCCEEDED)
        stats = manager.stats()
    finally:
        stop_sampling.set()
        sampler.join(timeout=2.0)
        manager.shutdown()
    elapsed = round(time.monotonic() - started, 2)
    child_peak, starts, ends = _child_log_peak(log)
    observed_depth = max(depth_samples) if depth_samples else 0
    print(
        f"  submitted={total} succeeded={succeeded} manager_peak={manager_peak} "
        f"child_log_peak={child_peak} START/END={starts}/{ends} wall={elapsed}s"
    )
    print(
        f"  bounded queue: max_pending={stats['max_pending']} "
        f"observed_peak_depth={observed_depth}"
    )
    ok = True
    ok &= _check("all background commands succeed", succeeded == total)
    ok &= _check(
        "manager-observed concurrency never exceeds the cap",
        manager_peak <= max_concurrency,
        f"peak={manager_peak} <= {max_concurrency}",
    )
    ok &= _check(
        "independent child-process peak agrees with the cap",
        child_peak == max_concurrency,
        f"child peak={child_peak} == {max_concurrency}",
    )
    ok &= _check("every child started and ended (no orphan process)", starts == total and ends == total)
    ok &= _check(
        "pending queue depth stays within max_pending",
        observed_depth <= stats["max_pending"],
        f"depth={observed_depth} <= {stats['max_pending']}",
    )
    return bool(ok)


# ---------------------------------------------------------------------------
# 3b. Bounded 429/529 retry
# ---------------------------------------------------------------------------
class _AlwaysRateLimitedLLM:
    def __init__(self, status_code: int = 429) -> None:
        self.status_code = status_code
        self.calls = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        raise RetryableLLMError(f"transient {self.status_code}", self.status_code)


def demo_backoff() -> bool:
    _header("3b) LLM 429/529 backoff: exponential + jitter, bounded retries, clean failure")
    max_retries = 4
    inner = _AlwaysRateLimitedLLM(429)
    delays: list[float] = []
    policy = RetryPolicy(
        max_retries=max_retries, base_delay_s=0.5, max_delay_s=8.0, jitter_ratio=0.5
    )
    client = RetryingLLMClient(inner, policy, sleep=delays.append, rng=random.Random(42))
    request = LLMRequest(
        system_prompt="demo",
        tools=[],
        messages=[{"role": "user", "content": "demo"}],
        turn_index=1,
        core_prefix_hash="core",
        full_prefix_hash="full",
    )
    raised = False
    try:
        client.complete(request)
    except RetryableLLMError:
        raised = True
    expected_raw = [policy.raw_delay_s(index) for index in range(max_retries)]
    print(f"  provider calls={inner.calls} retries={client.stats.retries}")
    print(f"  sleep sequence (s)={[round(delay, 4) for delay in delays]}")
    print(f"  theoretical raw  (s)={expected_raw}")
    ok = True
    ok &= _check(
        "exactly max_retries+1 provider calls, then a clean failure (no infinite retry)",
        inner.calls == max_retries + 1 and len(delays) == max_retries and raised,
        f"calls={inner.calls}",
    )
    ok &= _check(
        "every jittered delay stays inside [raw*(1-jitter), raw] and below the cap",
        all(
            raw * (1.0 - policy.jitter_ratio) <= delay <= raw + 1e-9
            and delay <= policy.max_delay_s + 1e-9
            for delay, raw in zip(delays, expected_raw)
        ),
    )
    ok &= _check("retry budget is reported as exhausted", client.stats.exhausted)
    return bool(ok)


# ---------------------------------------------------------------------------
# Optional real-API smoke (explicitly opt-in, never part of the deterministic demo)
# ---------------------------------------------------------------------------
def demo_real_smoke() -> int:
    _header("Optional real-API smoke (--real-smoke)")
    try:
        from dotenv import load_dotenv

        from mini_harness.loop import AnthropicLLMClient
    except ImportError as exc:  # pragma: no cover - optional dependency
        print(f"  [SKIP] anthropic/python-dotenv not installed: {exc}")
        return 2
    load_dotenv(override=False)
    if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        print("  [SKIP] ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN not set")
        return 2
    if not os.getenv("MODEL_ID") and not os.getenv("ANTHROPIC_MODEL"):
        print("  [SKIP] MODEL_ID not set (needed by AnthropicLLMClient)")
        return 2
    registry = ToolRegistry()
    with tempfile.TemporaryDirectory(prefix="mh_real_smoke_") as td:
        workspace = Path(td)
        register_builtin_tools(registry, workspace)
        harness = AgentHarness(
            llm=AnthropicLLMClient(),
            tools=registry,
            hooks=HookManager(),
            workdir=workspace,
            model_name=os.getenv("MODEL_ID", "anthropic"),
            provider_name="anthropic",
        )
        summary = harness.run("Reply with the single word: SMOKE_OK")
    print(
        f"  status={summary.status} turns={summary.turns} "
        f"in={summary.total_input_tokens} out={summary.total_output_tokens} "
        f"final_text={summary.final_text!r}"
    )
    return 0 if summary.status == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mini-harness one-command deterministic demo")
    parser.add_argument(
        "--real-smoke",
        action="store_true",
        help="Also run an optional one-turn live API smoke test (requires credentials)",
    )
    args = parser.parse_args(argv)

    print("mini-harness v0.5 demo -- deterministic Mock LLM, no network, no API key")
    results: list[bool] = []
    with tempfile.TemporaryDirectory(prefix="mh_demo_") as td:
        workspace = Path(td)
        results.append(demo_cache_compaction())
        results.append(demo_crash_resume(workspace))
        results.append(demo_background_concurrency(workspace))
        results.append(demo_backoff())

    if args.real_smoke:
        real_rc = demo_real_smoke()
        if real_rc != 0:
            print(f"  optional real smoke not completed (rc={real_rc}); deterministic demo unaffected")

    _header("Summary")
    print(f"  deterministic sections passed: {sum(results)}/{len(results)}")
    print(f"  demo: {'PASS' if all(results) else 'FAIL'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
