"""Benchmark C (v0.4 / G4): concurrency cap, process-group cancellation, backoff.

Measured invariants (no fabricated numbers):

A. 20 background commands with ``max_concurrency=4``:
   - manager-observed peak active workers <= 4
   - independent child-process START/END log peak <= 4
   - all 20 commands succeed
B. Cancel 4 long-running commands:
   - all reach ``cancelled``
   - zero residual process groups (``killpg(pgid, 0)`` -> ESRCH)
C. LLM 429/529 backoff:
   - exponential raw sequence ``0.5 -> 1 -> 2 -> 4 -> 8`` (capped)
   - jittered delays stay inside ``[raw*(1-jitter_ratio), raw]``
   - exactly ``max_retries`` retries then a clean failure (never infinite)
D. Bounded queue backpressure:
   - observed queue depth never exceeds ``max_pending``
   - ``block=False`` submits are rejected with BackpressureError when full
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mini_harness.loop.retry import RetryPolicy, RetryableLLMError, RetryingLLMClient
from mini_harness.tools.background import BackgroundTaskManager, BackpressureError, TaskState
from mini_harness.types import LLMRequest, LLMResponse, TokenUsage


def _request() -> LLMRequest:
    return LLMRequest(
        system_prompt="sys",
        tools=[],
        messages=[{"role": "user", "content": "bench"}],
        turn_index=1,
        core_prefix_hash="c",
        full_prefix_hash="f",
    )


class _AlwaysFailingLLM:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.calls = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        raise RetryableLLMError(f"transient {self.status_code}", self.status_code)


class _FlakyLLM:
    def __init__(self, failures: int, status_code: int) -> None:
        self.failures = failures
        self.status_code = status_code
        self.calls = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self.calls <= self.failures:
            raise RetryableLLMError(f"transient {self.status_code}", self.status_code)
        return LLMResponse(
            text="OK",
            tool_calls=[],
            raw_content=[{"type": "text", "text": "OK"}],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=10, output_tokens=1),
        )


def _wait_until(predicate, timeout_s: float = 5.0, interval_s: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return predicate()


def _parse_child_log(log: Path) -> dict[str, int]:
    active = 0
    peak = 0
    starts = 0
    ends = 0
    for token in log.read_text(encoding="utf-8").split():
        if token == "START":
            starts += 1
            active += 1
            peak = max(peak, active)
        elif token == "END":
            ends += 1
            active -= 1
    return {"peak": peak, "starts": starts, "ends": ends}


def bench_concurrency(workdir: Path, commands: int = 20, max_concurrency: int = 4) -> dict[str, Any]:
    log = workdir / "concurrency.log"
    manager = BackgroundTaskManager(
        max_concurrency=max_concurrency, max_pending=32, workdir=workdir, poll_interval_s=0.01
    )
    started = time.monotonic()
    try:
        command = f"sh -c 'echo START >> {log}; sleep 0.15; echo END >> {log}'"
        tasks = [manager.submit(command) for _ in range(commands)]
        manager.collect_all(timeout=120)
        elapsed = round(time.monotonic() - started, 3)
        peak_active = manager.peak_active
    finally:
        manager.shutdown()
    child = _parse_child_log(log)
    succeeded = sum(1 for task in tasks if task.state is TaskState.SUCCEEDED)
    # S7: a serial implementation would also satisfy ``<= cap``; require that the
    # measured peak actually reaches the configured concurrency (real parallelism).
    peak_reached = peak_active == max_concurrency and child["peak"] == max_concurrency
    return {
        "commands": commands,
        "max_concurrency": max_concurrency,
        "succeeded": succeeded,
        "manager_peak_active": peak_active,
        "child_log_peak": child["peak"],
        "child_starts": child["starts"],
        "child_ends": child["ends"],
        "elapsed_s": elapsed,
        "cap_ok": peak_active <= max_concurrency and child["peak"] <= max_concurrency,
        "peak_reached": peak_reached,
        "all_succeeded": succeeded == commands,
        "balanced": child["starts"] == commands and child["ends"] == commands,
    }


def bench_cancel(workdir: Path, running: int = 4) -> dict[str, Any]:
    pids_file = workdir / "cancel_pids"
    manager = BackgroundTaskManager(
        max_concurrency=running, max_pending=8, workdir=workdir, poll_interval_s=0.01
    )
    try:
        command = f"sh -c 'echo $$ >> {pids_file}; sleep 60'"
        tasks = [manager.submit(command) for _ in range(running)]
        started_ok = _wait_until(
            lambda: pids_file.exists() and len(pids_file.read_text().split()) >= running,
            timeout_s=10.0,
        )
        pids = [int(pid) for pid in pids_file.read_text().split()] if started_ok else []
        t0 = time.monotonic()
        manager.cancel_all()
        manager.collect_all(timeout=30)
        cancel_elapsed = round(time.monotonic() - t0, 3)

        def residual_groups() -> int:
            alive = 0
            for pid in pids:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    continue
                except OSError:
                    continue
                alive += 1
            return alive

        _wait_until(lambda: residual_groups() == 0, timeout_s=5.0)
        residual = residual_groups()
        cancelled = sum(1 for task in tasks if task.state is TaskState.CANCELLED)
        active_after = manager.active_count
    finally:
        manager.shutdown()
    return {
        "started": running,
        "cancelled": cancelled,
        "cancel_elapsed_s": cancel_elapsed,
        "residual_process_groups": residual,
        "active_after_cancel": active_after,
        "ok": started_ok and cancelled == running and residual == 0 and active_after == 0,
    }


def bench_backoff_exhausted(status_code: int = 429, max_retries: int = 5) -> dict[str, Any]:
    inner = _AlwaysFailingLLM(status_code)
    delays: list[float] = []
    policy = RetryPolicy(
        max_retries=max_retries, base_delay_s=0.5, max_delay_s=8.0, jitter_ratio=0.5
    )
    client = RetryingLLMClient(
        inner, policy, sleep=delays.append, rng=random.Random(42)
    )
    raised: RetryableLLMError | None = None
    try:
        client.complete(_request())
    except RetryableLLMError as exc:
        raised = exc
    expected_raw = [policy.raw_delay_s(index) for index in range(max_retries)]
    jitter_low_ok = all(
        raw * (1.0 - policy.jitter_ratio) <= delay <= raw + 1e-9
        for delay, raw in zip(delays, expected_raw)
    )
    cap_ok = all(delay <= policy.max_delay_s + 1e-9 for delay in delays)
    return {
        "status_code": status_code,
        "max_retries": max_retries,
        "provider_calls": inner.calls,
        "retries": client.stats.retries,
        "sleep_sequence_s": [round(delay, 4) for delay in delays],
        "expected_raw_s": expected_raw,
        "jitter_band_ok": jitter_low_ok,
        "max_delay_ok": cap_ok,
        "final_error": type(raised).__name__ if raised is not None else None,
        "exhausted": client.stats.exhausted,
        "no_infinite_retry": inner.calls == max_retries + 1 and len(delays) == max_retries,
    }


def bench_backoff_recovery(failures: int = 2, status_code: int = 529) -> dict[str, Any]:
    inner = _FlakyLLM(failures=failures, status_code=status_code)
    delays: list[float] = []
    policy = RetryPolicy(max_retries=3, base_delay_s=0.5, max_delay_s=8.0, jitter_ratio=0.5)
    client = RetryingLLMClient(inner, policy, sleep=delays.append, rng=random.Random(11))
    response = client.complete(_request())
    return {
        "status_code": status_code,
        "failures_injected": failures,
        "provider_calls": inner.calls,
        "retries": client.stats.retries,
        "sleep_sequence_s": [round(delay, 4) for delay in delays],
        "final_text": response.text,
        "ok": response.text == "OK" and inner.calls == failures + 1,
    }


def bench_backpressure(workdir: Path, total: int = 12, max_pending: int = 2) -> dict[str, Any]:
    manager = BackgroundTaskManager(
        max_concurrency=2, max_pending=max_pending, workdir=workdir, poll_interval_s=0.01
    )
    samples: list[int] = []
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            samples.append(manager.queue_depth)
            time.sleep(0.005)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        command = "sh -c 'sleep 0.08; echo done'"
        tasks = [manager.submit(command) for _ in range(total)]
        manager.collect_all(timeout=120)
    finally:
        stop.set()
        sampler.join(timeout=2)
        manager.shutdown()
    max_depth = max(samples) if samples else 0
    completed = sum(1 for task in tasks if task.state is TaskState.SUCCEEDED)

    rejected = 0
    manager2 = BackgroundTaskManager(
        max_concurrency=1, max_pending=1, workdir=workdir, poll_interval_s=0.01
    )
    try:
        running = manager2.submit("sleep 0.6")
        _wait_until(lambda: running.state is TaskState.RUNNING, timeout_s=5.0)
        filler = manager2.submit("sleep 0.1")
        try:
            manager2.submit("echo rejected", block=False)
        except BackpressureError:
            rejected = 1
        manager2.cancel_all()
        manager2.collect_all(timeout=10)
    finally:
        manager2.shutdown()
    return {
        "submitted": total,
        "completed": completed,
        "max_concurrency": 2,
        "max_pending": max_pending,
        "max_queue_depth_observed": max_depth,
        "backpressure_rejections": rejected,
        "queue_depth_ok": max_depth <= max_pending,
        "ok": completed == total and max_depth <= max_pending and rejected == 1,
    }


def run_benchmarks() -> dict[str, Any]:
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="mh_v04_conc_") as td:
        results["concurrency"] = bench_concurrency(Path(td))
    with tempfile.TemporaryDirectory(prefix="mh_v04_cancel_") as td:
        results["cancel"] = bench_cancel(Path(td))
    with tempfile.TemporaryDirectory(prefix="mh_v04_bp_") as td:
        results["backpressure"] = bench_backpressure(Path(td))
    results["backoff_429"] = bench_backoff_exhausted(status_code=429)
    results["backoff_529"] = bench_backoff_exhausted(status_code=529)
    results["backoff_recovery_529"] = bench_backoff_recovery()
    return results


def _check(condition: bool) -> str:
    return "PASS" if condition else "FAIL"


def format_markdown(results: dict[str, Any]) -> str:
    conc = results["concurrency"]
    cancel = results["cancel"]
    backpressure = results["backpressure"]
    b429 = results["backoff_429"]
    b529 = results["backoff_529"]
    recovery = results["backoff_recovery_529"]
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "# v0.4 Benchmark Report: Concurrency + Backoff + Backpressure (G4)",
        "",
        f"> Date: {now}",
        "> Script: `benchmarks/bench_v04_concurrency_backoff.py`",
        f"> Environment: Python {platform.python_version()} / {platform.system()} {platform.release()}",
        "",
        "## A. Background concurrency (20 commands, `max_concurrency=4`)",
        "",
        "| metric | measured | threshold | result |",
        "| --- | ---: | ---: | :---: |",
        f"| submitted commands | {conc['commands']} | == 20 | {_check(conc['commands'] == 20)} |",
        f"| succeeded | {conc['succeeded']} | == 20 | {_check(conc['all_succeeded'])} |",
        f"| manager peak active | {conc['manager_peak_active']} | <= 4 | {_check(conc['manager_peak_active'] <= 4)} |",
        f"| child-log peak concurrency | {conc['child_log_peak']} | <= 4 | {_check(conc['child_log_peak'] <= 4)} |",
        f"| concurrency actually reached | {_check(conc['peak_reached'])} | peak == 4 (both counters) | {_check(conc['peak_reached'])} |",
        f"| child START / END | {conc['child_starts']} / {conc['child_ends']} | 20 / 20 | {_check(conc['balanced'])} |",
        f"| wall time | {conc['elapsed_s']} s | N/A | - |",
        "",
        "The child-log peak is measured independently from the manager counter: each",
        "child appends `START`/`END` to a shared file using O_APPEND, and the runner",
        "reconstructs concurrency from that interleaving.",
        "",
        "## B. Process-group cancellation",
        "",
        "| metric | measured | threshold | result |",
        "| --- | ---: | ---: | :---: |",
        f"| tasks started | {cancel['started']} | 4 | {_check(cancel['started'] == 4)} |",
        f"| tasks cancelled | {cancel['cancelled']} | == 4 | {_check(cancel['cancelled'] == 4)} |",
        f"| residual process groups | {cancel['residual_process_groups']} | == 0 | {_check(cancel['residual_process_groups'] == 0)} |",
        f"| active workers after cancel | {cancel['active_after_cancel']} | == 0 | {_check(cancel['active_after_cancel'] == 0)} |",
        f"| cancel latency | {cancel['cancel_elapsed_s']} s | N/A | - |",
        "",
        "Cancellation sends SIGTERM then SIGKILL to the whole process group created by",
        "`start_new_session=True`, so the shell and its `sleep` child cannot survive.",
        "",
        "## C. LLM 429/529 exponential backoff",
        "",
        "| scenario | provider calls | retries | sleep sequence (s) | expected raw (s) | jitter band | final |",
        "| --- | ---: | ---: | --- | --- | :---: | --- |",
        f"| {b429['status_code']} always-fail, max_retries={b429['max_retries']} | "
        f"{b429['provider_calls']} | {b429['retries']} | {b429['sleep_sequence_s']} | "
        f"{b429['expected_raw_s']} | {_check(b429['jitter_band_ok'] and b429['max_delay_ok'])} | "
        f"{b429['final_error']} (exhausted={b429['exhausted']}) |",
        f"| {b529['status_code']} always-fail, max_retries={b529['max_retries']} | "
        f"{b529['provider_calls']} | {b529['retries']} | {b529['sleep_sequence_s']} | "
        f"{b529['expected_raw_s']} | {_check(b529['jitter_band_ok'] and b529['max_delay_ok'])} | "
        f"{b529['final_error']} (exhausted={b529['exhausted']}) |",
        f"| {recovery['status_code']} flaky ({recovery['failures_injected']} then OK) | "
        f"{recovery['provider_calls']} | {recovery['retries']} | {recovery['sleep_sequence_s']} | "
        f"- | - | success `{recovery['final_text']}` |",
        "",
        f"- No infinite retry: provider calls == `max_retries + 1` for both 429 and 529 "
        f"({_check(b429['no_infinite_retry'] and b529['no_infinite_retry'])}).",
        f"- `max_delay_s` cap respected ({_check(b429['max_delay_ok'] and b529['max_delay_ok'])}).",
        "- Delays are jittered; all measured delays fall inside `[raw*(1-jitter_ratio), raw]`.",
        "- Sleep is injected in the benchmark: no real 0.5/1/2/4/8-second waits occurred.",
        "",
        "## D. Backpressure (bounded pending queue)",
        "",
        "| metric | measured | threshold | result |",
        "| --- | ---: | ---: | :---: |",
        f"| submitted (blocking) | {backpressure['submitted']} | == 12 | {_check(backpressure['submitted'] == 12)} |",
        f"| completed | {backpressure['completed']} | == 12 | {_check(backpressure['completed'] == 12)} |",
        f"| queue depth sampled max | {backpressure['max_queue_depth_observed']} | <= {backpressure['max_pending']} | {_check(backpressure['queue_depth_ok'])} |",
        f"| `block=False` rejections when full | {backpressure['backpressure_rejections']} | == 1 | {_check(backpressure['backpressure_rejections'] == 1)} |",
        "",
        "## Summary",
        "",
    ]
    all_ok = (
        conc["cap_ok"]
        and conc["peak_reached"]
        and conc["all_succeeded"]
        and cancel["ok"]
        and b429["no_infinite_retry"]
        and b429["jitter_band_ok"]
        and b429["max_delay_ok"]
        and b529["no_infinite_retry"]
        and b529["jitter_band_ok"]
        and b529["max_delay_ok"]
        and recovery["ok"]
        and backpressure["ok"]
    )
    lines += [
        f"- **Overall**: {_check(all_ok)}",
        f"- **Concurrency cap**: manager peak {conc['manager_peak_active']} / child-log peak "
        f"{conc['child_log_peak']} (both <= {conc['max_concurrency']}, peak reached: "
        f"{conc['peak_reached']})",
        f"- **Cancel residue**: {cancel['residual_process_groups']} process groups left",
        f"- **Backoff**: bounded at {b429['provider_calls']} provider calls for max_retries="
        f"{b429['max_retries']}; clean failure, no infinite loop",
        "- **Honest boundary**: background tasks are process-local. A SIGKILL of the harness",
        "  itself can orphan children before cancellation runs; normal `cancel`/`shutdown`",
        "  paths are covered and measured here, crash-safe reaping is out of v0.4 scope.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mini-harness v0.4 concurrency/backoff benchmark")
    parser.add_argument("--json", dest="as_json", action="store_true")
    parser.add_argument("--report", default=None, help="Write the Markdown report to this path")
    args = parser.parse_args(argv)
    results = run_benchmarks()
    markdown = format_markdown(results)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(markdown + "\n", encoding="utf-8")
    if args.as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(markdown)
    all_ok = (
        results["concurrency"]["cap_ok"]
        and results["concurrency"]["peak_reached"]
        and results["concurrency"]["all_succeeded"]
        and results["cancel"]["ok"]
        and results["backoff_429"]["no_infinite_retry"]
        and results["backoff_429"]["jitter_band_ok"]
        and results["backoff_429"]["max_delay_ok"]
        and results["backoff_529"]["no_infinite_retry"]
        and results["backoff_529"]["jitter_band_ok"]
        and results["backoff_529"]["max_delay_ok"]
        and results["backoff_recovery_529"]["ok"]
        and results["backpressure"]["ok"]
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
