# v0.6 Real SIGKILL + New-Process Resume Report (G6, P0-1)

> Date: 2026-12-08T13:08:32.111150+00:00
> Script: `benchmarks/bench_v06_real_sigkill.py`
> Environment: Python 3.12.16 / Darwin 27.0.0
> Method: real `SIGKILL` of a worker OS process + resume from a **new OS process** via `python -m mini_harness.cli resume`.

## Per-case evidence (3 scenarios x 5 repeats = 15 real kills)

| case | repeat | killed pid | waitpid rc | resumed pid | resume rc | key state | exec count | integrity | resume ms | retries | result |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | :---: | ---: | ---: | :---: |
| r1 | 0 | 72622 | -9 | 72623 | 0 | tool=succeeded attempt=1 | 1 | ok | 59.041 | 0 | PASS |
| r1 | 1 | 72624 | -9 | 72625 | 0 | tool=succeeded attempt=1 | 1 | ok | 60.424 | 0 | PASS |
| r1 | 2 | 72626 | -9 | 72627 | 0 | tool=succeeded attempt=1 | 1 | ok | 111.393 | 0 | PASS |
| r1 | 3 | 72628 | -9 | 72629 | 0 | tool=succeeded attempt=1 | 1 | ok | 62.13 | 0 | PASS |
| r1 | 4 | 72630 | -9 | 72631 | 0 | tool=succeeded attempt=1 | 1 | ok | 59.617 | 0 | PASS |
| r2 | 0 | 72632 | -9 | 72635 | 3 | tool=unknown session=waiting_human side_effect_lines=1 | 1 | ok | 56.144 | 0 | PASS |
| r2 | 1 | 72637 | -9 | 72640 | 3 | tool=unknown session=waiting_human side_effect_lines=1 | 1 | ok | 56.612 | 0 | PASS |
| r2 | 2 | 72641 | -9 | 72644 | 3 | tool=unknown session=waiting_human side_effect_lines=1 | 1 | ok | 56.978 | 0 | PASS |
| r2 | 3 | 72645 | -9 | 72648 | 3 | tool=unknown session=waiting_human side_effect_lines=1 | 1 | ok | 57.335 | 0 | PASS |
| r2 | 4 | 72649 | -9 | 72653 | 3 | tool=unknown session=waiting_human side_effect_lines=1 | 1 | ok | 56.62 | 0 | PASS |
| r3 | 0 | 72654 | -9 | 72656 | 0 | session=completed cp=1 llm_events=1 | 0 | ok | 56.947 | 0 | PASS |
| r3 | 1 | 72657 | -9 | 72658 | 0 | session=completed cp=1 llm_events=1 | 0 | ok | 57.007 | 0 | PASS |
| r3 | 2 | 72659 | -9 | 72660 | 0 | session=completed cp=1 llm_events=1 | 0 | ok | 58.917 | 0 | PASS |
| r3 | 3 | 72661 | -9 | 72662 | 0 | session=completed cp=1 llm_events=1 | 0 | ok | 56.582 | 0 | PASS |
| r3 | 4 | 72664 | -9 | 72665 | 0 | session=completed cp=1 llm_events=1 | 0 | ok | 56.745 | 0 | PASS |

## Summary

```text
REAL_KILL scenarios=3 repeats=5 pass=15/15 sigkill_confirmed=15 restart_new_pid=15
dup_side_effects=0 unsafe_auto_replays=0 lost_results=0 integrity_ok=15/15 orphan_processes=0 retries=0
```

- Resume latency (ms, not an SLA): min 56.144 / median 57.007 / max 111.393

## Difference from in-process F1–F9 (v0.3)

- `bench_v03_fault_matrix.py` raises `SimulatedCrashError` **inside the same Python
  process** to exercise state transitions/rollback; it cannot prove OS-level kill
  durability, WAL recovery after fd loss, or that a *different* process can resume.
- This benchmark sends a real `SIGKILL` (`waitpid` rc == -9) to a worker process and
  then runs `mini_harness.cli resume` as a **new OS process** (pid differs).
- Pause points are worker-local test wrappers in `benchmarks/v06_crash_worker.py`;
  `src/mini_harness/` production recovery logic is unmodified.

## Honest boundaries

- POSIX only; Windows prints SKIP (no fake PASS).
- Mock LLM only: this proves crash consistency, not real model/tool behavior.
- Single-machine SQLite file; not a distributed durable-execution claim.
- Kill windows are handshake-driven; missed windows are retried (max 3) and
  `retries` is reported. No cherry-picked single successful run.

