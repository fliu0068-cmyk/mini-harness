"""v0.6 / G6 P0-1: real SIGKILL + new-OS-process resume regression.

Unlike ``test_fault_injection_f1_f9.py`` (in-process ``SimulatedCrashError``), this
test runs the real-process benchmark: a worker OS process is killed with SIGKILL
and a *new* OS process performs ``mini_harness.cli resume``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "benchmarks"
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))


@pytest.mark.skipif(os.name != "posix", reason="real SIGKILL benchmark is POSIX-only")
def test_real_sigkill_and_new_process_resume() -> None:
    import bench_v06_real_sigkill as bench

    results = bench.run_benchmark()
    summary = bench.aggregate(results)

    assert summary["cases"] == 15
    assert summary["passed"] == 15
    assert summary["sigkill_confirmed"] == 15
    assert summary["restart_new_pid"] == 15
    assert summary["dup_side_effects"] == 0
    assert summary["unsafe_auto_replays"] == 0
    assert summary["lost_results"] == 0
    assert summary["integrity_ok"] == 15
    assert summary["orphan_processes"] == 0

    # Every case must be a real kill (-9) followed by a different OS process.
    for case in results:
        assert case.killed_returncode == -9, (case.scenario, case.repeat, case.killed_returncode)
        assert case.resume_pid is not None and case.resume_pid != case.killed_pid
        assert case.ok, (case.scenario, case.repeat, case.error, case.detail)

    # Scenario-specific ledger expectations.
    r1 = [c for c in results if c.scenario == "r1"]
    r2 = [c for c in results if c.scenario == "r2"]
    r3 = [c for c in results if c.scenario == "r3"]
    assert all(c.detail.get("tool_status") == "succeeded" for c in r1)
    assert all(c.detail.get("attempt_count") == 1 for c in r1)
    assert all(c.detail.get("tool_status") == "unknown" for c in r2)
    assert all(c.detail.get("session_status") == "waiting_human" for c in r2)
    assert all(c.detail.get("side_effect_lines") == 1 for c in r2)
    assert all(c.detail.get("session_status") == "completed" for c in r3)
    assert all(c.detail.get("checkpoint_count") == 1 for c in r3)
    assert all(c.detail.get("llm_response_events") == 1 for c in r3)
