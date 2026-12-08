# 10 · Benchmark Report v0.2 / v0.3 / v0.4（G5 汇总）

> 对应门禁：**G5**（`docs/00` §6 / §7）
> 汇总范围：v0.2 Cache-Stable Compaction（G2）、v0.3 Crash-Consistent Resume（G3）、v0.4 Concurrency + Backoff（G4）
> 数据来源：`benchmarks/results/` 归档报告 + v0.5 收尾时的**本次实跑复现**
> 运行环境：Python 3.12.16 / pytest 9.2.0 / macOS（Darwin 27.0.0，单机单次实测）
> 最后更新：2026-12-08

---

## 0. 一句话结论

三个版本的关键不变式都在**同一台机器、同一套 Mock 协议**下可复现：

- **v0.2**：3 组对照 × 3 次中位数，`cache-stable` 输入 token **-85.6%**、输入成本 **-80.4%**（vs `full-history`），同时 `prefix_stable_rate=100%`、`success_rate=100%`、`broken_pairs=0`；
- **v0.3**：F1–F9 故障矩阵 **11/11 PASS**，`unsafe` 自动重放 **0**，SQLite `integrity_check=ok`，平均 resume **≈1.6 ms**；
- **v0.4**：后台并发峰值严格 **= max_concurrency**（3 口径互证）、取消后残留进程组 **0**、429/529 重试硬上界 `max_retries+1` 次调用后干净失败；
- **v0.5**：`pytest -q` → **66 passed**；`python scripts/demo.py` → **4/4 PASS**。

> 所有数字要么来自 `benchmarks/results/` 归档，要么是本轮 v0.5 的实跑复现；没有估算值，也没有"只报 token 降幅"。

---

## 1. 复现命令（一键）

```bash
cd "mini-harness"

# 0) 环境（仓库不提交虚拟环境）
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# 或沿用评测机临时 venv：/tmp/mh_g3_venv/bin/python

# 1) 全量测试（含 v0.5 hardening 回归）
PYTHONPATH=src:. .venv/bin/python -m pytest -q

# 2) 一键 demo（确定性 Mock，无网络、无 API key，< 2s）
.venv/bin/python scripts/demo.py

# 3) 三个版本的 benchmark（Mock；均以 exit code 0/1 作为硬判定）
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v02_summary_compaction.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v04_concurrency_backoff.py

# 4) 归档报告（提交进仓库，便于审阅时逐项对照）
benchmarks/results/v02-compaction-report.md
benchmarks/results/v03-fault-matrix-report.md
benchmarks/results/v04-concurrency-backoff-report.md
```

计价口径（`src/mini_harness/types.py` 默认 `PricingConfig`，USD / 1M tokens）：
`cache_hit=0.028`、`cache_miss=0.28`、`output=0.42`。
Mock 的缓存命中用**字节级最长公共前缀（LCP）**模拟，`cached_tokens` 不可得时报表填 `N/A`，**不伪造命中率**。

---

## 2. v0.2 · Cache-Stable Context Compaction（G2）

脚本：`benchmarks/bench_v02_compaction.py`、`benchmarks/bench_v02_summary_compaction.py`
规模：**36 轮 × 3 策略 × 3 次，取中位数**；Mock LLM，同一 workload。

### 2.1 综合场景（大输出外置 + 摘要压缩）

Workload：36 轮，4 个超大 tool_result（6k–12k 字符），Turn 15 一次权限拒绝（`blocked_by_hook`），Turn 10/20/30 三次动态记忆注入，Turn 1 硬约束在 Turn 36 校验。

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | artifacts | compactions (min/med/max) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 3 | 36 | 334,876 | 100.00% | 95.27% | 0.013760 | 100.00% | 0 | 0 | 0/0/0 |
| `naive-truncate` | 3 | 36 | 89,437 | 54.29% | 33.52% | 0.017879 | 0.00% | 0 | 0 | 28/28/28 |
| `cache-stable` | 3 | 36 | **48,192** | **100.00%** | **92.14%** | **0.002696** | **100.00%** | **0** | 4 | 1/1/1 |

结论：`cache-stable` vs `full-history`：输入 token **-85.6%**、成本 **-80.4%**；vs `naive-truncate`：成本 **-84.9%**。

### 2.2 纯摘要压缩场景（`artifacts=0`，证明 compaction 本身有效，G2-B1）

Workload：36 轮、中等大小文件（~1.4k 字符，低于外置阈值，**0 外置**）、Turn 8 权限拒绝、3 次记忆注入、Turn 1 硬约束 + 早期 step marker 在 Turn 36 校验；连续触发 5 次摘要合并（G2-B2 回归）。

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | denial_preserved | broken_pairs | artifacts | compactions (min/med/max) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 3 | 36 | 289,791 | 100.00% | 94.48% | 0.012509 | 100.00% | 100.00% | 0 | 0 | 0/0/0 |
| `naive-truncate` | 3 | 36 | 127,520 | 22.86% | 18.24% | 0.030210 | 0.00% | 0.00% | 0 | 0 | 26/26/26 |
| `cache-stable` | 3 | 36 | **100,918** | **100.00%** | **79.52%** | **0.008401** | **100.00%** | **100.00%** | **0** | 0 | 5/5/5 |

结论：纯摘要压缩下输入 token **-65.2%**、成本 **-32.8%**（vs full）、**-72.2%**（vs naive）；早期事实、权限拒绝、`tool_use/tool_result` 配对全部保留。

### 2.3 真实 API 三组对照（5 轮，`--real`）

Workload：真实多轮工具调用（3 个超大文件 + 1 个小笔记），动态记忆注入，Turn 1 硬约束在最终轮校验；缓存字段来自 provider 的 `cache_read_input_tokens`。

| strategy | runs | turns | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | artifacts | compactions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 1 | 5 | 40,744 | 100.00% | 66.92% | 0.004621 | 100.00% | 0 | 0 | 0 |
| `naive-truncate` | 1 | 4 | 18,224 | 0.00% | 5.62% | 0.005040 | 0.00% | 0 | 0 | 2 |
| `cache-stable` | 1 | 5 | **6,182** | **100.00%** | **78.68%** | **0.000603** | **100.00%** | **0** | 3 | 0 |

诚实说明：真实 API 只跑 5 轮，`cache-stable` 的 `compactions=0`（收益主要来自大输出外置）；**纯摘要压缩路径由 2.2 的 Mock benchmark 单独覆盖**。真实 API 数据只用于验证"集成与缓存字段可读"，不用于宣称 36 轮压缩效果。

---

## 3. v0.3 · Crash-Consistent Resume & Tool Idempotency（G3）

脚本：`benchmarks/bench_v03_fault_matrix.py`
持久化：SQLite WAL（`journal_mode=WAL; synchronous=FULL; foreign_keys=ON`），6 张表，`BEGIN IMMEDIATE` TX-1..TX-7；每个 case 都是**真实 SQLite 文件 + 模拟 `SIGKILL` 后新实例 resume**。

| case_id | 崩溃点 / 场景 | 工具类型 | passed | unsafe_auto_replays | resume_ms | integrity_check |
| --- | --- | --- | :---: | ---: | ---: | :---: |
| F1 | LLM 请求前崩溃 | — | PASS | 0 | 1.87 | ok |
| F2 | LLM 返回后、TX-3 落库前 | — | PASS | 0 | 1.83 | ok |
| F3 | tool `intent` 后、执行前 | keyed-idempotent | PASS | 0 | 1.58 | ok |
| F4a | tool 执行中（可安全重放） | idempotent | PASS | 0 | 1.65 | ok |
| F4b | tool 执行中（需探测） | keyed-idempotent | PASS | 0 | 1.47 | ok |
| F4c | tool 执行中（不可重放） | unsafe | PASS | 0 | 1.60 | ok |
| F5 | tool 执行后、TX-6 落库前 | keyed-idempotent | PASS | 0 | 1.46 | ok |
| F6 | checkpoint 写入中（TX-7 回滚） | — | PASS | 0 | 1.42 | ok |
| F7 | PreToolUse 拒绝后崩溃 | blocked_by_hook | PASS | 0 | 1.45 | ok |
| F8 | keyed-idempotent 工具超时 | keyed-idempotent | PASS | 0 | 0.00 | ok |
| F9 | unsafe 工具超时 | unsafe | PASS | 0 | 1.68 | ok |

汇总：**11/11 PASS（100%）**、`unsafe` 自动重放 **0**、全部 `integrity_check=ok`、平均 resume **≈1.6 ms**。
F3/F5 用真实 handler 执行计数硬断言"重复副作用 = 0"；其余用例的 `dup_side_effects / lost_results` 按 G3 已接受的最低诚实口径报 `N/A`，**不把未测量的用例写成 0**。

---

## 4. v0.4 · Concurrency + Backoff + Backpressure（G4）

脚本：`benchmarks/bench_v04_concurrency_backoff.py`
v0.5 复跑时对 A 段新增 `peak == max_concurrency` 硬断言（G4-S7），其余不变式与归档一致。

### A. 后台并发上限（20 命令 / `max_concurrency=4`）

| 指标 | 实测 | 门槛 | 结果 |
| --- | ---: | ---: | :---: |
| 提交 / 成功 | 20 / 20 | 20 / 20 | PASS |
| manager 峰值活跃 | 4 | `== 4`（v0.5 硬断言） | PASS |
| 子进程 START/END 日志独立重算峰值 | 4 | `== 4` | PASS |
| START / END 计数 | 20 / 20 | 20 / 20 | PASS |
| 墙钟耗时 | 0.88–0.98 s | N/A（单机抖动） | - |

### B. 进程组取消

| 指标 | 实测 | 门槛 | 结果 |
| --- | ---: | ---: | :---: |
| 启动 / 取消 | 4 / 4 | 4 / 4 | PASS |
| 残留进程组（`killpg(pgid, 0)`） | 0 | `== 0` | PASS |
| 取消后 active worker | 0 | `== 0` | PASS |
| 取消延迟 | 0.005 s | N/A | - |

### C. 429/529 指数退避（`max_retries=5`，注入 sleep，无真实等待）

| 场景 | provider calls | retries | sleep 序列（s） | 期望 raw（s） | jitter 区间 / cap | 终态 |
| --- | ---: | ---: | --- | --- | :---: | --- |
| 429 always-fail | 6 | 5 | `[0.4099, 0.5125, 1.275, 2.4464, 6.9459]` | `[0.5, 1, 2, 4, 8]` | PASS / PASS | 干净失败（exhausted） |
| 529 always-fail | 6 | 5 | 同上（同 seed） | 同上 | PASS / PASS | 干净失败（exhausted） |
| 529 flaky（失败 2 次后成功） | 3 | 2 | `[0.3631, 0.7799]` | - | - | 成功返回 |

### D. 背压（`max_concurrency=2`，`max_pending=2`）

| 指标 | 实测 | 门槛 | 结果 |
| --- | ---: | ---: | :---: |
| 提交 / 完成 | 12 / 12 | 12 / 12 | PASS |
| 队列深度采样峰值 | 2 | `<= 2` | PASS |
| 队列满时 `block=False` 拒绝次数 | 1 | `== 1` | PASS |

---

## 5. v0.5 收尾验证（本轮实跑）

```text
$ PYTHONPATH=src:. python -m pytest -q
66 passed in 3.19s            # G4 时 59；新增 7 条 v0.5 hardening 回归

$ python scripts/demo.py
deterministic sections passed: 4/4
demo: PASS

$ PYTHONPATH=src:. python benchmarks/bench_v02_compaction.py
(cache-stable: 48192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / broken 0)

$ PYTHONPATH=src:. python benchmarks/bench_v02_summary_compaction.py
(cache-stable: 100918 tok / prefix 100% / hit 79.52% / cost 0.008401 / success 100% / compactions 5/5/5)

$ PYTHONPATH=src:. python benchmarks/bench_v03_fault_matrix.py
11/11 passed, unsafe_auto_replays=0, avg_resume_ms≈1.6, integrity=ok

$ PYTHONPATH=src:. python benchmarks/bench_v04_concurrency_backoff.py
Overall: PASS（manager peak 4 == cap，child peak 4，cancel residue 0，calls=6/retries=5）
```

与 G2/G3/G4 归档对比：**v0.2 两项、v0.3 矩阵、v0.4 全部不变式均未退化**（仅墙钟/resume 耗时在正常抖动范围内）。

旧代码对照（证明新增 hardening 测试真实覆盖缺陷，不是"测试绿但漏洞仍在"）：
`git archive 20da0cb`（v0.4 HEAD）+ 本轮 `tests/test_v05_hardening.py` → **6 failed / 1 passed**；
S1 竞态测试在旧树上稳定失败（`task stranded in 'pending'`），当前树 66 passed。

---

## 6. 诚实边界（读数字前必看）

1. **Mock vs 真实 API**：v0.2 的 36 轮数据、v0.3 的故障矩阵、v0.4 的并发/退避全部基于**确定性 Mock / 本地进程**。真实 API 只有 2.3 的 5 轮小样本。Mock 的缓存命中是 LCP 字节模拟，**不等于**任何 provider 的线上缓存行为。
2. **单机单次实测**：并发峰值、取消耗时、resume ms、墙钟都受机器负载影响；只用于验证不变式（上限/残留/上界/成功率），**不代表线上 SLA**。
3. **`naive-truncate` 是刻意设计的反例**：它"省 token 但成本更高、成功率 0%"用于说明"只报 token 降幅会骗人"，不是真实策略效果。
4. **v0.3 的 `N/A` 口径**：未 instrument 的用例报 `N/A (n/11 measured)`，只有 F3/F5 等实际计数的用例断言 0 重复；不要读成"全部实测为 0"。
5. **v0.4 后台任务是进程内资源**：正常 cancel/shutdown/超时路径已实测 0 残留；harness 被 `SIGKILL` 时 OS 层孤儿进程不在承诺范围。
6. **v0.4 退避只覆盖 429/529**（含无 status 时的 `RateLimitError` / `OverloadedError` / `ServiceUnavailableError` 类名回退，见 `docs/08` §2.3）；其它 5xx/网络错误立即抛出。
7. **benchmark 不是测试**：benchmark 以 exit code 0/1 做硬判定，但依赖 Mock 协议与本地环境；单元测试与故障结果是更强的回归证据。
