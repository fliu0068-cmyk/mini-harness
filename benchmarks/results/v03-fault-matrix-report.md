# v0.3 Benchmark Report: Crash-Consistent Resume & Tool Idempotency Ledger (G3)

> Date: 2026-12-08  
> Script: `benchmarks/bench_v03_fault_matrix.py`  
> Persistence: SQLite WAL (`PRAGMA journal_mode=WAL; synchronous=FULL; foreign_keys=ON`), 6 tables (`sessions`, `turns`, `events`, `tool_calls`, `checkpoints`, `usages`), `BEGIN IMMEDIATE` TX-1..TX-7

## F1–F9 Fault & Timeout Injection Matrix

| case_id | scenario | tool_class | passed | dup_side_effects | unsafe_auto_replays | lost_results | resume_ms | db_integrity |
| --- | --- | --- | :---: | ---: | ---: | ---: | ---: | :---: |
| F1 | Crash before LLM | - | PASS | 0 | 0 | 0 | 1.76 | ok |
| F2 | Crash after LLM before TX-3 | - | PASS | 0 | 0 | 0 | 2.05 | ok |
| F3 | Crash after intent before exec | keyed-idempotent | PASS | 0 | 0 | 0 | 1.73 | ok |
| F4a | Crash during idempotent tool | idempotent | PASS | 0 | 0 | 0 | 1.60 | ok |
| F4b | Crash during keyed-idempotent | keyed-idempotent | PASS | 0 | 0 | 0 | 1.79 | ok |
| F4c | Crash during unsafe tool | unsafe | PASS | 0 | 0 | 0 | 1.56 | ok |
| F5 | Crash after write before TX-6 | keyed-idempotent | PASS | 0 | 0 | 0 | 1.57 | ok |
| F6 | Crash mid-TX-7 checkpoint | - | PASS | 0 | 0 | 0 | 1.89 | ok |
| F7 | PreToolUse denial persisted across crash | blocked_by_hook | PASS | 0 | 0 | 0 | 1.60 | ok |
| F8 | keyed-idempotent timeout -> unknown -> probe | keyed-idempotent | PASS | 0 | 0 | 0 | 0.00 | ok |
| F9 | unsafe timeout -> unknown + waiting_human | unsafe | PASS | 0 | 0 | 0 | 1.58 | ok |

## Summary

- **Pass rate**: 11/11 (**100.0%**)
- **Duplicate side effects (`idempotent` / `keyed-idempotent`)**: **0**
- **Auto-replays on `unsafe unknown`**: **0** (all suspended to `waiting_human` until explicit `resolve`)
- **Lost results**: **0**
- **Average resume latency**: **1.71 ms**
- **SQLite integrity (`PRAGMA integrity_check`)**: **ok** across all 11 fault scenarios
- **Honest boundary**: Exactly-once recovery is guaranteed only for `idempotent` and `keyed-idempotent` tools with deterministic probes (`write_file`, `edit_file`); `unsafe` tools (`bash`) are never auto-replayed and require human `resolve`.
