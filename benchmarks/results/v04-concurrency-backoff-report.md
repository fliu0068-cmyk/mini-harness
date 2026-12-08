# v0.4 Benchmark Report: Concurrency + Backoff + Backpressure (G4)

> Date: 2026-12-08T08:41:18.243095+00:00
> Script: `benchmarks/bench_v04_concurrency_backoff.py`
> Environment: Python 3.12.16 / Darwin 27.0.0

## A. Background concurrency (20 commands, `max_concurrency=4`)

| metric | measured | threshold | result |
| --- | ---: | ---: | :---: |
| submitted commands | 20 | == 20 | PASS |
| succeeded | 20 | == 20 | PASS |
| manager peak active | 4 | <= 4 | PASS |
| child-log peak concurrency | 4 | <= 4 | PASS |
| child START / END | 20 / 20 | 20 / 20 | PASS |
| wall time | 0.981 s | N/A | - |

The child-log peak is measured independently from the manager counter: each
child appends `START`/`END` to a shared file using O_APPEND, and the runner
reconstructs concurrency from that interleaving.

## B. Process-group cancellation

| metric | measured | threshold | result |
| --- | ---: | ---: | :---: |
| tasks started | 4 | 4 | PASS |
| tasks cancelled | 4 | == 4 | PASS |
| residual process groups | 0 | == 0 | PASS |
| active workers after cancel | 0 | == 0 | PASS |
| cancel latency | 0.005 s | N/A | - |

Cancellation sends SIGTERM then SIGKILL to the whole process group created by
`start_new_session=True`, so the shell and its `sleep` child cannot survive.

## C. LLM 429/529 exponential backoff

| scenario | provider calls | retries | sleep sequence (s) | expected raw (s) | jitter band | final |
| --- | ---: | ---: | --- | --- | :---: | --- |
| 429 always-fail, max_retries=5 | 6 | 5 | [0.4099, 0.5125, 1.275, 2.4464, 6.9459] | [0.5, 1.0, 2.0, 4.0, 8.0] | PASS | RetryableLLMError (exhausted=True) |
| 529 always-fail, max_retries=5 | 6 | 5 | [0.4099, 0.5125, 1.275, 2.4464, 6.9459] | [0.5, 1.0, 2.0, 4.0, 8.0] | PASS | RetryableLLMError (exhausted=True) |
| 529 flaky (2 then OK) | 3 | 2 | [0.3631, 0.7799] | - | - | success `OK` |

- No infinite retry: provider calls == `max_retries + 1` for both 429 and 529 (PASS).
- `max_delay_s` cap respected (PASS).
- Delays are jittered; all measured delays fall inside `[raw*(1-jitter_ratio), raw]`.
- Sleep is injected in the benchmark: no real 0.5/1/2/4/8-second waits occurred.

## D. Backpressure (bounded pending queue)

| metric | measured | threshold | result |
| --- | ---: | ---: | :---: |
| submitted (blocking) | 12 | == 12 | PASS |
| completed | 12 | == 12 | PASS |
| queue depth sampled max | 2 | <= 2 | PASS |
| `block=False` rejections when full | 1 | == 1 | PASS |

## Summary

- **Overall**: PASS
- **Concurrency cap**: manager peak 4 / child-log peak 4 (both <= 4)
- **Cancel residue**: 0 process groups left
- **Backoff**: bounded at 6 provider calls for max_retries=5; clean failure, no infinite loop
- **Honest boundary**: background tasks are process-local. A SIGKILL of the harness
  itself can orphan children before cancellation runs; normal `cancel`/`shutdown`
  paths are covered and measured here, crash-safe reaping is out of v0.4 scope.

