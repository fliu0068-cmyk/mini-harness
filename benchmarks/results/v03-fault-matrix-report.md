# v0.3 Benchmark Report: Crash-Consistent Resume & Tool Idempotency Ledger (G3)

> Date: 2026-12-08  
> Script: `benchmarks/bench_v03_fault_matrix.py`  
> Persistence: SQLite WAL (`PRAGMA journal_mode=WAL; synchronous=FULL; foreign_keys=ON`), 6 tables (`sessions`, `turns`, `events`, `tool_calls`, `checkpoints`, `usages`), `BEGIN IMMEDIATE` TX-1..TX-7

## F1–F9 Fault & Timeout Injection Matrix

> M4 note: `dup_side_effects` / `lost_results` are reported as **N/A** unless the case
> actually instruments the counter. The `passed` column is the hard assertion; for
> F3/F5 the case measures actual handler executions (`writes`) and fails if a second
> execution occurs. Do not read N/A as “measured zero”.

| case_id | scenario | tool_class | passed | dup_side_effects | unsafe_auto_replays | lost_results | resume_ms | db_integrity |
| --- | --- | --- | :---: | ---: | ---: | ---: | ---: | :---: |
| F1 | Crash before LLM | - | PASS | N/A | 0 | N/A | 1.87 | ok |
| F2 | Crash after LLM before TX-3 | - | PASS | N/A | 0 | N/A | 1.83 | ok |
| F3 | Crash after intent before exec | keyed-idempotent | PASS | N/A | 0 | N/A | 1.58 | ok |
| F4a | Crash during idempotent tool | idempotent | PASS | N/A | 0 | N/A | 1.65 | ok |
| F4b | Crash during keyed-idempotent | keyed-idempotent | PASS | N/A | 0 | N/A | 1.47 | ok |
| F4c | Crash during unsafe tool | unsafe | PASS | N/A | 0 | N/A | 1.60 | ok |
| F5 | Crash after write before TX-6 | keyed-idempotent | PASS | N/A | 0 | N/A | 1.46 | ok |
| F6 | Crash mid-TX-7 checkpoint | - | PASS | N/A | 0 | N/A | 1.42 | ok |
| F7 | PreToolUse denial persisted across crash | blocked_by_hook | PASS | N/A | 0 | N/A | 1.45 | ok |
| F8 | keyed-idempotent timeout -> unknown -> probe | keyed-idempotent | PASS | N/A | 0 | N/A | 0.00 | ok |
| F9 | unsafe timeout -> unknown + waiting_human | unsafe | PASS | N/A | 0 | N/A | 1.68 | ok |

## Summary

- **Pass rate**: 11/11 (**100.0%**)
- **Duplicate side effects**: **N/A** at the matrix-column level; F3/F5 assert actual handler execution count in `passed` (0 duplicate executions required)
- **Auto-replays on `unsafe unknown`**: **0** (all suspended to `waiting_human` until explicit `resolve`)
- **Lost results**: **N/A** at the matrix-column level; F1/F2/F6 assert final text/checkpoint preservation in `passed`
- **Average resume latency**: **~1.6 ms**
- **SQLite integrity (`PRAGMA integrity_check`)**: **ok** across all 11 fault scenarios
- **Honest boundary**: Exactly-once recovery is guaranteed only for `idempotent` and `keyed-idempotent` tools with deterministic probes (`write_file`, `edit_file`); `unsafe` tools (`bash`) are never auto-replayed and require human `resolve`.
