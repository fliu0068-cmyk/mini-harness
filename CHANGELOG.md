# Changelog

All notable changes to this project are recorded here. Versions correspond to the
Gate milestones documented in the archived [supervisor review](https://github.com/fliu0068-cmyk/mini-harness-docs/blob/main/docs/00-supervisor-review.md).

## 0.6.0

- **P0-1 real crash evidence**: `benchmarks/bench_v06_real_sigkill.py` kills a real
  worker process with `SIGKILL` and resumes from a **new OS process** via
  `mini_harness.cli resume`; 3 scenarios (F5/F4c/F6) x 5 repeats = 15/15 PASS,
  `dup_side_effects=0`, `lost_results=0`, `orphan_processes=0`, SQLite integrity ok.
- **P0-2 positioning**: [docs/15-comparison.md](https://github.com/fliu0068-cmyk/mini-harness-docs/blob/main/docs/15-comparison.md) compares Temporal / DBOS / LangGraph
  with mini-harness, states explicitly that this is not a new paradigm, and adds 12
  interview Q&A. README gains a short "why not Temporal/DBOS/LangGraph" section.
- **P0-3 engineering facade**: GitHub Actions CI (Python 3.11/3.12), version `0.6.0`
  in metadata and `mini-harness --version`, wheel/sdist build + clean-venv install
  smoke, `build`/`dist`/`egg-info` gitignored.
- LICENSE is intentionally **not** added in 0.6.0; pending user confirmation (MIT).

## 0.5.0

- README rewrite, one-command deterministic demo (`scripts/demo.py`), benchmark
  report (`docs/10`), and G4 Should hardening (S1/S2/S3/S4/S5/S6/S7/S8/C1).

## 0.4.0

- Background concurrency cap, process-group cancellation, bounded backpressure,
  and 429/529 exponential backoff with jitter and bounded retries.

## 0.3.0

- Crash-consistent resume: SQLite WAL, TX-1..TX-7 state machine, three tool-side-effect
  contracts, idempotency probes, and F1-F9 fault-injection matrix.

## 0.2.0

- Cache-stable context compaction, oversized tool-result externalization, and a
  36-turn three-way benchmark (full-history / naive-truncate / cache-stable).

## 0.1.0

- Baseline modular harness: agent loop, tool registry, hooks, deterministic mock LLM,
  Anthropic-compatible client, and `run` / `resume` / `resolve` / `stats` CLI.
