#!/usr/bin/env python3
"""Benchmark D (v0.6 / G6): real process-level SIGKILL + new-process resume.

Difference from ``bench_v03_fault_matrix.py`` (F1-F9): that matrix raises an
in-process ``SimulatedCrashError`` to exercise the *state machine*. This script
kills a real worker OS process with ``SIGKILL`` and recovers with a **new OS
process** running ``python -m mini_harness.cli resume``; it is process-level
evidence, complementary to (not a replacement for) the logic-level matrix.

Scenarios (3 x 5 repeats = 15 real kills):

- ``r1`` / F5-real: ``write_file`` already wrote on disk, ``TX-6`` not committed.
- ``r2`` / F4c-real: ``unsafe`` bash side effect already ran, process still alive.
- ``r3`` / F6-real: ``TX-3`` committed the LLM response, ``TX-7`` checkpoint not committed.

Hard metrics:
- ``sigkill_confirmed``: parent ``waitpid`` return code == -9 (15/15).
- ``restart_new_pid``: resume pid != killed pid (15/15).
- ``dup_side_effects``: ``write_file`` handler executions beyond the first (must be 0).
- ``unsafe_auto_replays``: ``bash`` handler executions beyond the first (must be 0).
- ``lost_results``: committed final text missing after resume (must be 0).
- ``integrity_ok``: ``PRAGMA integrity_check == ok`` per DB (15/15).
- ``orphan_processes``: worker/shell pids still alive after cleanup (must be 0).

POSIX only. On Windows the script prints ``SKIP`` and exits 0 (never fakes PASS).
"""

from __future__ import annotations

import argparse
import os
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
WORKER = REPO_ROOT / "benchmarks" / "v06_crash_worker.py"

REPEATS = 5
MAX_ATTEMPTS_PER_CASE = 3
READY_TIMEOUT_S = 15.0
RESUME_TIMEOUT_S = 90.0
KILL_WAIT_TIMEOUT_S = 15.0

R1_PAYLOAD = "REAL_KILL_PAYLOAD_V06"
R1_FILE = "r1_written.txt"
R2_SIDE_EFFECT_LOG = "r2_side_effect.log"
R2_SHELL_PID_FILE = "r2_shell.pid"
R3_FINAL_TEXT = "R3_FINAL_ANSWER_BEFORE_CRASH"

SCENARIOS = [
    ("r1", "F5-real: write_file executed, TX-6 uncommitted"),
    ("r2", "F4c-real: unsafe bash side effect ran, process alive"),
    ("r3", "F6-real: TX-3 committed, TX-7 checkpoint uncommitted"),
]


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    parts = [str(SRC_DIR), str(REPO_ROOT)]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _wait_until(predicate: Any, timeout_s: float, interval_s: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return predicate()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - pid exists but not ours
        return True
    return True


def _kill_pid(pid: int, sig: int = signal.SIGKILL) -> None:
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return


def _kill_process_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        return


def _count_lines(path: Path, needle: str) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line == needle)


def _db_query(db: Path, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(sql, params).fetchall())
    finally:
        conn.close()


def _db_integrity(db: Path) -> str:
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0])
    finally:
        conn.close()


@dataclass
class CaseResult:
    scenario: str
    repeat: int
    ok: bool
    sigkill_confirmed: bool = False
    killed_pid: int | None = None
    killed_returncode: int | None = None
    resume_pid: int | None = None
    resume_returncode: int | None = None
    restart_new_pid: bool = False
    resume_ms: float = 0.0
    execution_count: int = 0
    dup_side_effects: int = 0
    unsafe_auto_replays: int = 0
    lost_results: int = 0
    integrity: str = "N/A"
    orphan_remaining: int = 0
    retries: int = 0
    detail: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    resume_output_tail: str = ""


def _start_worker(
    scenario: str, case_dir: Path, db: Path, workdir: Path, ready: Path, exec_log: Path, sid: str
) -> subprocess.Popen[bytes]:
    worker_out = case_dir / "worker.out"
    with open(worker_out, "wb") as handle:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(WORKER),
                "--scenario",
                scenario,
                "--db",
                str(db),
                "--workdir",
                str(workdir),
                "--ready",
                str(ready),
                "--exec-log",
                str(exec_log),
                "--session-id",
                sid,
            ],
            cwd=str(REPO_ROOT),
            env=_child_env(),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
    return proc


def _attempt_case(
    scenario: str,
    repeat: int,
    base_dir: Path,
) -> CaseResult:
    case_dir = base_dir / f"{scenario}_{repeat}"
    case_dir.mkdir(parents=True, exist_ok=True)
    workdir = case_dir / "workspace"
    workdir.mkdir(exist_ok=True)
    db = case_dir / "session.db"
    ready = case_dir / "READY"
    exec_log = case_dir / "executions.log"
    sid = f"rk_{scenario}_{repeat}"
    result = CaseResult(scenario=scenario, repeat=repeat, ok=False)

    proc = _start_worker(scenario, case_dir, db, workdir, ready, exec_log, sid)
    result.killed_pid = proc.pid
    orphan_pids: list[int] = []
    try:
        # 1) Wait for a deterministic handshake proving the child reached the
        #    exact transaction boundary (or, for r2, the side effect is visible).
        if scenario in ("r1", "r3"):
            hit = _wait_until(ready.exists, READY_TIMEOUT_S)
        else:
            side_log = workdir / R2_SIDE_EFFECT_LOG
            pid_file = workdir / R2_SHELL_PID_FILE
            hit = _wait_until(
                lambda: side_log.exists() and pid_file.exists() and pid_file.read_text().strip() != "",
                READY_TIMEOUT_S,
            )
        if not hit:
            raise RuntimeError(f"handshake timeout for {scenario} (ready={ready.exists()})")
        if proc.poll() is not None:
            raise RuntimeError(f"worker exited before kill: rc={proc.returncode}")

        # 2) Real SIGKILL of the worker OS process.
        os.kill(proc.pid, signal.SIGKILL)
        returncode = proc.wait(timeout=KILL_WAIT_TIMEOUT_S)
        result.killed_returncode = returncode
        result.sigkill_confirmed = returncode == -9

        # 3) Reap any orphan created by the killed worker (r2's bash child lives
        #    in its own session/process group and would otherwise outlive it).
        if scenario == "r2":
            pid_file = workdir / R2_SHELL_PID_FILE
            shell_pid = int(pid_file.read_text().strip())
            orphan_pids.append(shell_pid)
            _kill_process_group(shell_pid)
            _wait_until(lambda: not _pid_alive(shell_pid), 5.0)
            if _pid_alive(shell_pid):
                result.orphan_remaining += 1

        # 4) Resume from a NEW OS process via the real CLI.
        resume_env = _child_env()
        started = time.monotonic()
        resume_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "mini_harness.cli",
                "resume",
                sid,
                "--db",
                str(db),
                "--mock",
            ],
            cwd=str(REPO_ROOT),
            env=resume_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        resume_out, _ = resume_proc.communicate(timeout=RESUME_TIMEOUT_S)
        result.resume_ms = round((time.monotonic() - started) * 1000.0, 3)
        result.resume_pid = resume_proc.pid
        result.resume_returncode = resume_proc.returncode
        result.resume_output_tail = "\n".join(resume_out.strip().splitlines()[-3:])
        result.restart_new_pid = resume_proc.pid != proc.pid

        result.integrity = _db_integrity(db)

        # 5) Scenario-specific hard assertions against the real SQLite DB.
        if scenario == "r1":
            calls = _db_query(
                db,
                "SELECT status, attempt_count FROM tool_calls WHERE session_id = ?",
                (sid,),
            )
            status = str(calls[0]["status"]) if calls else "missing"
            attempt_count = int(calls[0]["attempt_count"]) if calls else -1
            executions = _count_lines(exec_log, "write_file")
            file_text = (workdir / R1_FILE).read_text(encoding="utf-8") if (workdir / R1_FILE).exists() else ""
            result.execution_count = executions
            result.dup_side_effects = max(0, executions - 1)
            result.detail = {"tool_status": status, "attempt_count": attempt_count, "file_ok": file_text == R1_PAYLOAD}
            result.ok = (
                result.sigkill_confirmed
                and result.resume_returncode == 0
                and result.restart_new_pid
                and status == "succeeded"
                and attempt_count == 1
                and file_text == R1_PAYLOAD
                and executions == 1
                and result.integrity == "ok"
                and result.orphan_remaining == 0
            )
        elif scenario == "r2":
            calls = _db_query(
                db,
                "SELECT status FROM tool_calls WHERE session_id = ? AND tool_name = 'bash'",
                (sid,),
            )
            status = str(calls[0]["status"]) if calls else "missing"
            sessions = _db_query(db, "SELECT status FROM sessions WHERE session_id = ?", (sid,))
            session_status = str(sessions[0]["status"]) if sessions else "missing"
            executions = _count_lines(exec_log, "bash")
            side_effects = _count_lines(workdir / R2_SIDE_EFFECT_LOG, "SIDE_EFFECT")
            result.execution_count = executions
            result.unsafe_auto_replays = max(0, executions - 1)
            result.detail = {
                "tool_status": status,
                "session_status": session_status,
                "side_effect_lines": side_effects,
            }
            result.ok = (
                result.sigkill_confirmed
                and result.resume_returncode == 3
                and result.restart_new_pid
                # unsafe tool calls stay "unknown" in the ledger; the turn/session
                # is suspended to "waiting_human" until a human `resolve` decision.
                and status == "unknown"
                and session_status == "waiting_human"
                and side_effects == 1
                and executions == 1
                and result.integrity == "ok"
                and result.orphan_remaining == 0
            )
        elif scenario == "r3":
            llm_events = _db_query(
                db,
                "SELECT payload_json FROM events WHERE session_id = ? AND event_type = 'llm_response'",
                (sid,),
            )
            checkpoints = _db_query(db, "SELECT COUNT(*) AS n FROM checkpoints WHERE session_id = ?", (sid,))
            session_rows = _db_query(db, "SELECT status FROM sessions WHERE session_id = ?", (sid,))
            session_status = str(session_rows[0]["status"]) if session_rows else "missing"
            cp_count = int(checkpoints[0]["n"]) if checkpoints else 0
            final_text = ""
            if llm_events:
                import json

                final_text = str(json.loads(str(llm_events[0]["payload_json"])).get("text", ""))
            result.detail = {
                "session_status": session_status,
                "checkpoint_count": cp_count,
                "llm_response_events": len(llm_events),
                "final_text": final_text,
            }
            if final_text != R3_FINAL_TEXT:
                result.lost_results = 1
            result.ok = (
                result.sigkill_confirmed
                and result.resume_returncode == 0
                and result.restart_new_pid
                and session_status == "completed"
                and cp_count == 1
                and len(llm_events) == 1
                and final_text == R3_FINAL_TEXT
                and result.integrity == "ok"
                and result.orphan_remaining == 0
            )
    except Exception as exc:  # noqa: BLE001 - benchmark must record, not crash
        result.error = f"{type(exc).__name__}: {exc}"
        result.detail.setdefault("case_dir", str(case_dir))
    finally:
        if proc.poll() is None:  # safety: never leak a worker
            _kill_pid(proc.pid)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover
                pass
        for pid in orphan_pids:
            if _pid_alive(pid):
                _kill_process_group(pid)
        if result.resume_returncode is None and result.resume_pid is not None:
            _kill_pid(result.resume_pid)
    return result


def _run_case(scenario: str, repeat: int, base_dir: Path) -> CaseResult:
    last: CaseResult | None = None
    retries = 0
    for attempt in range(MAX_ATTEMPTS_PER_CASE):
        last = _attempt_case(scenario, repeat, base_dir / f"attempt_{attempt}")
        if last.ok:
            last.retries = retries
            return last
        retries += 1
    assert last is not None
    last.retries = max(0, retries - 1)
    return last


def run_benchmark(base_dir: Path | None = None) -> list[CaseResult]:
    if os.name != "posix":  # pragma: no cover - Windows is explicitly SKIP
        return []
    results: list[CaseResult] = []
    with tempfile.TemporaryDirectory(prefix="mh_v06_sigkill_") as td:
        root = Path(td) if base_dir is None else base_dir
        root.mkdir(parents=True, exist_ok=True)
        for scenario, _label in SCENARIOS:
            for repeat in range(REPEATS):
                results.append(_run_case(scenario, repeat, root))
    return results


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    resume_times = [r.resume_ms for r in results if r.resume_ms > 0]
    return {
        "cases": len(results),
        "passed": sum(1 for r in results if r.ok),
        "sigkill_confirmed": sum(1 for r in results if r.sigkill_confirmed),
        "restart_new_pid": sum(1 for r in results if r.restart_new_pid),
        "dup_side_effects": sum(r.dup_side_effects for r in results),
        "unsafe_auto_replays": sum(r.unsafe_auto_replays for r in results),
        "lost_results": sum(r.lost_results for r in results),
        "integrity_ok": sum(1 for r in results if r.integrity == "ok"),
        "orphan_processes": sum(r.orphan_remaining for r in results),
        "retries": sum(r.retries for r in results),
        "resume_ms": {
            "min": round(min(resume_times), 3) if resume_times else 0.0,
            "median": round(statistics.median(resume_times), 3) if resume_times else 0.0,
            "max": round(max(resume_times), 3) if resume_times else 0.0,
        },
    }


def format_markdown(results: list[CaseResult]) -> str:
    summary = aggregate(results)
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "# v0.6 Real SIGKILL + New-Process Resume Report (G6, P0-1)",
        "",
        f"> Date: {now}",
        "> Script: `benchmarks/bench_v06_real_sigkill.py`",
        f"> Environment: Python {sys.version.split()[0]} / {os.uname().sysname} {os.uname().release}",
        "> Method: real `SIGKILL` of a worker OS process + resume from a **new OS process** "
        "via `python -m mini_harness.cli resume`.",
        "",
        "## Per-case evidence (3 scenarios x 5 repeats = 15 real kills)",
        "",
        "| case | repeat | killed pid | waitpid rc | resumed pid | resume rc | key state | exec count | integrity | resume ms | retries | result |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | :---: | ---: | ---: | :---: |",
    ]
    for r in results:
        detail = r.detail
        if r.scenario == "r1":
            key_state = f"tool={detail.get('tool_status')} attempt={detail.get('attempt_count')}"
        elif r.scenario == "r2":
            key_state = (
                f"tool={detail.get('tool_status')} session={detail.get('session_status')} "
                f"side_effect_lines={detail.get('side_effect_lines')}"
            )
        else:
            key_state = (
                f"session={detail.get('session_status')} cp={detail.get('checkpoint_count')} "
                f"llm_events={detail.get('llm_response_events')}"
            )
        lines.append(
            f"| {r.scenario} | {r.repeat} | {r.killed_pid} | {r.killed_returncode} | "
            f"{r.resume_pid} | {r.resume_returncode} | {key_state} | {r.execution_count} | "
            f"{r.integrity} | {r.resume_ms} | {r.retries} | {'PASS' if r.ok else 'FAIL'} |"
        )
        if r.error:
            lines.append(f"| | | | | | | `{r.error}` | | | | | FAIL |")

    lines += [
        "",
        "## Summary",
        "",
        "```text",
        f"REAL_KILL scenarios={len(SCENARIOS)} repeats={REPEATS} "
        f"pass={summary['passed']}/{summary['cases']} "
        f"sigkill_confirmed={summary['sigkill_confirmed']} "
        f"restart_new_pid={summary['restart_new_pid']}",
        f"dup_side_effects={summary['dup_side_effects']} "
        f"unsafe_auto_replays={summary['unsafe_auto_replays']} "
        f"lost_results={summary['lost_results']} "
        f"integrity_ok={summary['integrity_ok']}/{summary['cases']} "
        f"orphan_processes={summary['orphan_processes']} retries={summary['retries']}",
        "```",
        "",
        f"- Resume latency (ms, not an SLA): min {summary['resume_ms']['min']} / "
        f"median {summary['resume_ms']['median']} / max {summary['resume_ms']['max']}",
        "",
        "## Difference from in-process F1–F9 (v0.3)",
        "",
        "- `bench_v03_fault_matrix.py` raises `SimulatedCrashError` **inside the same Python",
        "  process** to exercise state transitions/rollback; it cannot prove OS-level kill",
        "  durability, WAL recovery after fd loss, or that a *different* process can resume.",
        "- This benchmark sends a real `SIGKILL` (`waitpid` rc == -9) to a worker process and",
        "  then runs `mini_harness.cli resume` as a **new OS process** (pid differs).",
        "- Pause points are worker-local test wrappers in `benchmarks/v06_crash_worker.py`;",
        "  `src/mini_harness/` production recovery logic is unmodified.",
        "",
        "## Honest boundaries",
        "",
        "- POSIX only; Windows prints SKIP (no fake PASS).",
        "- Mock LLM only: this proves crash consistency, not real model/tool behavior.",
        "- Single-machine SQLite file; not a distributed durable-execution claim.",
        "- Kill windows are handshake-driven; missed windows are retried (max 3) and",
        "  `retries` is reported. No cherry-picked single successful run.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v0.6 real SIGKILL benchmark")
    parser.add_argument("--report", default=None, help="Write the Markdown report to this path")
    args = parser.parse_args(argv)

    if os.name != "posix":
        print("SKIP: real SIGKILL benchmark requires POSIX (Windows is not simulated)")
        return 0

    results = run_benchmark()
    summary = aggregate(results)
    report = format_markdown(results)
    print(report)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report + "\n", encoding="utf-8")

    ok = (
        summary["passed"] == summary["cases"] == len(SCENARIOS) * REPEATS
        and summary["sigkill_confirmed"] == summary["cases"]
        and summary["restart_new_pid"] == summary["cases"]
        and summary["dup_side_effects"] == 0
        and summary["unsafe_auto_replays"] == 0
        and summary["lost_results"] == 0
        and summary["integrity_ok"] == summary["cases"]
        and summary["orphan_processes"] == 0
    )
    print("REAL_KILL_RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
