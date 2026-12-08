# v0.2 Benchmark Report: Cache-Stable Context Compaction (G2)

> Date: 2026-12-08 (UTC+8, DeepSeek Anthropic-compatible endpoint, pricing: cache_hit=\$0.028/1M, cache_miss=\$0.28/1M, output=\$0.42/1M)  
> Scripts: `benchmarks/bench_v02_compaction.py`, `benchmarks/bench_v02_summary_compaction.py`

## 1. Combined 36-Turn × 3-Strategy × 3-Run Median (Mock LCP: Artifacts + Summary Compaction)

Workload: 36 turns, 4 oversized file/log outputs (6k–12k chars), 1 permission denial (`blocked_by_hook`), 3 dynamic memory injections (turns 10/20/30), and Turn 1 early hard constraint verified at Turn 36.

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | artifacts | compactions (min/med/max) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 3 | 36 | 334,876 | 100.00% | 95.27% | 0.013760 | 100.00% | 0 | 0 | 0/0/0 |
| `naive-truncate` | 3 | 36 | 89,437 | 54.29% | 33.52% | 0.017879 | 0.00% | 0 | 0 | 28/28/28 |
| `cache-stable` | 3 | 36 | 48,192 | 100.00% | 92.14% | 0.002696 | 100.00% | 0 | 4 | 1/1/1 |

## 2. Pure Summary-Compaction 36-Turn × 3-Strategy × 3-Run Median (Mock LCP: `artifacts = 0`, G2-B1/B2)

Workload: 36 turns with medium-sized files (~1.4k chars, below `artifact_threshold_chars=10000` so **zero** outputs are externalized), 1 permission denial at Turn 8, 3 dynamic memory injections, and Turn 1 hard constraint + early step marker (`module_alpha_01.py`) + denial verified at Turn 36 across 5 consecutive compactions.

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | denial_preserved | broken_pairs | artifacts | compactions (min/med/max) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 3 | 36 | 289,791 | 100.00% | 94.48% | 0.012509 | 100.00% | 100.00% | 0 | 0 | 0/0/0 |
| `naive-truncate` | 3 | 36 | 127,520 | 22.86% | 18.24% | 0.030210 | 0.00% | 0.00% | 0 | 0 | 26/26/26 |
| `cache-stable` | 3 | 36 | 100,918 | 100.00% | 79.52% | 0.008401 | 100.00% | 100.00% | 0 | 0 | 5/5/5 |

## 3. Live Real-API 3-Strategy Verification (`--real --runs 1`)

Workload: Live multi-turn tool-calling run reading 3 oversized files (>4,000 chars each) + 1 small note, with dynamic memory injections (turns 2/4/6) and Turn 1 hard constraint verified on the final turn. Cache hit numbers come directly from the live provider's `cache_read_input_tokens`.

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | artifacts | compactions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 1 | 5 | 40,744 | 100.00% | 66.92% | 0.004621 | 100.00% | 0 | 0 | 0 |
| `naive-truncate` | 1 | 4 | 18,224 | 0.00% | 5.62% | 0.005040 | 0.00% | 0 | 0 | 2 |
| `cache-stable` | 1 | 5 | 6,182 | 100.00% | 78.68% | 0.000603 | 100.00% | 0 | 3 | 0 |

## 4. Key Findings

- **Why "token reduction alone" is misleading**: Across all three benchmarks, `naive-truncate` cut input tokens by 55%–73%, yet **total cost increased** (`$0.030210` vs `$0.012509` in pure summary; `$0.005040` vs `$0.004621` in live real API) because prefix mutations collapsed prompt cache hit rate (`18.24%` / `5.62%`), and head truncation dropped Turn 1's hard constraint (`0%` success rate).
- **Pure summary compaction without externalization (`artifacts=0`)**: With hysteresis headroom (`soft_token_threshold=4000`, `keep_recent_turns=3`), `cache-stable` ran 5 consecutive merged compactions, cutting input tokens by **-65.2%** and cost by **-32.8%** vs `full-history` (**-72.2%** vs `naive-truncate`) while keeping **79.52%** cache hit rate, **100%** early-fact & constraint retention, **100%** denial preservation, and **0** broken pairs.
- **Combined artifacts + summary compaction**: Input tokens **-85.6%**, cost **-80.4%** vs `full-history` (**-84.9%** vs `naive-truncate`), **92.14%** cache hit rate, **100%** success rate, **0** broken pairs.
