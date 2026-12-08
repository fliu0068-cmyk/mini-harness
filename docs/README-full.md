# mini-harness

> 一个**轻量、模块化、可测试、可量化**的 Python Coding Agent 运行时（CLI 优先）。
> 它不是一个新 Agent 框架：循环骨架受 **LCC**（轻量 Agent 参考实现）启发，
> 本项目的工程重点是把两个容易被"讲概念"带过的正确性问题做深、做可测：
> **Cache-Stable 上下文压缩** 与 **崩溃一致的工具执行/恢复**，
> 外加一个工程化亮点：**有界并发 + 429/529 退避 + 背压**。

- 语言/依赖：Python 3.11+（实测 3.12.16），仅 `anthropic` + `python-dotenv`，测试用 `pytest`
- 形态：CLI（`run / resume / resolve / stats`），无 GUI / 无 Web / 无外部中间件
- 评测：确定性 Mock LLM（0 API 费用、毫秒级）+ 小样本真实 API smoke
- 当前版本：**v0.5**（G0 → G5 已通过独立监管评审；G5 最终确认见 `docs/13-g5-final-review.md`）

---

## 1. 定位：不是"又一个 Agent 框架"

| 常见做法 | 本项目 |
| --- | --- |
| 拼 prompt / 做垂直场景 / 做 UI | 改 **agent loop 的上下文层与执行层** |
| 宣称"上下文压缩省 token" | 同时报 **token、cache hit、分档成本、任务成功率、配对断裂数** |
| 宣称"工具幂等/不重复" | 先定义三类工具契约，再用 **SQLite 状态机 + 故障注入 F1–F9** 证明 |
| 只跑 happy path | 6 个崩溃点 + 超时/权限拒绝 + 并发/退避全部有可复现 benchmark |

**明确不做**：桌面端 GUI、多 Agent 群聊（Teams）、Cron 调度、SSH/WSL 远程同步、
Docker/Kafka/Redis/ES 等重型中间件。

---

## 2. 三个亮点

### 亮点 1 · Cache-Stable Context Compaction（缓存友好的上下文压缩）

- 冻结 `cacheable_prefix = system + tools + pinned`，动态 memory **只追加在 tail**；
- 超大 `tool_result` 原子外置（落盘 + 指针 + SHA-256），避免事后回溯修改历史；
- 超阈值时只对旧轮次做**结构化摘要**，`tool_use/tool_result` 严格成对、权限拒绝记录永久保留；
- 每轮记录 `core_prefix_hash` / `full_prefix_hash` / cache hit/miss / 成本，**不伪造命中率**。

36 轮 × 3 策略 × 3 次中位数（Mock LCP）：

| strategy | median_in_tok | prefix_stable | cache_hit | median_cost | success | broken_pairs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `full-history` | 334,876 | 100.00% | 95.27% | $0.013760 | 100% | 0 |
| `naive-truncate` | 89,437 | 54.29% | 33.52% | $0.017879 | 0% | 0 |
| **`cache-stable`** | **48,192** | **100.00%** | **92.14%** | **$0.002696** | **100%** | **0** |

> 结论：`cache-stable` vs `full-history`：输入 token **-85.6%**、成本 **-80.4%**；
> `naive-truncate` 虽然省 token，但破坏缓存前缀导致**成本反而更高、成功率 0%**——这正是"只报 token 降幅会骗人"的对照。

### 亮点 2 · Crash-Consistent Tool Execution（崩溃一致的工具执行与恢复）

- SQLite WAL + `synchronous=FULL`，6 张表，`BEGIN IMMEDIATE` 事务边界 TX-1..TX-7；
- 先写 `intent` → 执行 → 写 `result`；恢复严格按状态机，**不允许"有 intent 就直接重跑"**；
- 工具三分类：`idempotent`（可重放）/ `keyed-idempotent`（幂等键 + 哈希探测）/ `unsafe`（**不自动重放**，挂起 `waiting_human`）；
- 故障注入覆盖 6 个崩溃点 + 权限拒绝 + 超时（F1–F9 共 11 个用例），全部真实 SQLite 文件 + **同进程内重建 `AgentHarness` 实例**执行 `resume`（用故障注入器模拟 SIGKILL；不是 subprocess/新进程）。

| 指标 | 实测 |
| --- | --- |
| F1–F9 通过率 | **11/11（100%）** |
| `idempotent` / `keyed-idempotent` 重复副作用 | **0**（F3/F5 用 handler 执行计数硬断言） |
| `unsafe` 自动重放 | **0** |
| 平均 resume 耗时 | **≈1.6 ms** |
| SQLite `PRAGMA integrity_check` | **ok**（全部用例） |

### 亮点 3 · Bounded Concurrency + 429/529 Backoff + Backpressure

- `BackgroundTaskManager`：固定 `max_concurrency` 个 worker 线程 + 有界 `queue.Queue(max_pending)`，**上限是结构性的**；
- 每条命令独立进程组（`start_new_session=True`），cancel/超时对整组 `SIGTERM → SIGKILL` 并回收，**0 残留**；
- LLM 429/529：指数退避 `min(cap, base·2^i)` + 50% jitter，`max_retries` 是硬上界，耗尽后**原样抛出、无死循环**；
- 背压：队列满时 `block=False` 直接 `BackpressureError`，不会静默丢弃。

| 指标 | 实测 |
| --- | --- |
| 20 命令 / `max_concurrency=4` 峰值 | manager **4**、子进程日志独立重算 **4**（均 `== 4`） |
| 取消 4 个 `sleep 60` 后残留进程组 | **0** |
| `max_retries=5` always-fail 429/529 | provider calls **6**、retries **5**、干净失败 |
| 背压队列深度峰值 | **2 / max_pending=2**，拒绝 1 次（terminal） |

---

## 3. 架构

```text
mini-harness/
├── AGENTS.md                       # 执行 Agent 协议（决策权 / Gate / 安全不变量）
├── docs/
│   ├── 00-supervisor-review.md     # 监管评审、P0、Gate 状态表
│   ├── 01-boundaries.md            # 定位、目录、演进路线、边界
│   ├── 02-state-model.md           # 状态机 / SQLite WAL 事务边界 / 缓存前缀定义
│   ├── 03-tool-contract.md         # 工具三分类、幂等键、恢复/补偿、超时矩阵
│   ├── 04-benchmark-and-fault-matrix.md  # 三组对照 / 6 崩溃点 / CLI 契约
│   ├── 07-g3-final-review.md       # G3 终审
│   ├── 08-v0.4-concurrency.md      # v0.4 并发/退避/背压契约与实测
│   ├── 09-g4-supervisor-review.md  # G4 独立评审（S1–S8 / C1–C5）
│   └── 10-benchmark-report.md      # v0.2/v0.3/v0.4 benchmark 汇总与复现
├── src/mini_harness/
│   ├── loop/                       # AgentHarness 主循环、LLM 协议、Mock LLM、429 退避
│   ├── tools/                      # ToolSpec 注册表、文件/Bash 工具、后台并发执行器
│   ├── hooks/                      # PreToolUse / PostToolUse / Stop 与权限策略
│   ├── context/                    # Cache-Stable 压缩、大输出外置、尾部记忆
│   ├── storage/                    # SQLite WAL、步级 checkpoint、幂等账本、故障注入
│   ├── types.py                    # 数据模型、前缀哈希、成本计算
│   └── cli.py                      # run / resume / resolve / stats
├── benchmarks/                     # v0.2 / v0.3 / v0.4 可复现 benchmark + results/
├── scripts/demo.py                 # 一键确定性 demo
├── tests/                          # 66 条 pytest（全部 Mock LLM，无网络）
└── pyproject.toml
```

一次 `run` 的简化数据流：

```text
user prompt
  └─ AgentHarness.run
      ├─ context strategy.prepare()             # 冻结 core prefix / 压缩 dynamic tail
      ├─ LLMClient.complete()                   # Mock 或 Anthropic 兼容端点；429/529 由 RetryingLLMClient 包裹
      ├─ PreToolUse hook（权限/deny）            # 拒绝 → blocked_by_hook
      ├─ TX-3 落 LLM 响应 / TX-4 落 tool intent  # SQLite WAL
      ├─ 执行工具 → TX-6 落 result               # keyed 工具带 SHA-256 探测
      ├─ PostToolUse hook（失败只记 event）      # 不改 tool_calls.status
      └─ TX-7 checkpoint + turn 状态
resume：最新 checkpoint + event replay + 工具账本状态机（不重复副作用）
```

---

## 4. 安装

```bash
cd mini-harness
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# Python 3.11+（实测 3.12.16）；测试用 pytest
```

真实 API（可选）：设置 `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL`（支持 Anthropic 兼容端点）与 `MODEL_ID`，或写入 `.env`（`.env` 不入库）。

---

## 5. CLI：`run` / `resume` / `resolve` / `stats`

### 5.1 `run`

```bash
mini-harness run "Investigate the repo and summarize" \
  --strategy cache-stable --workdir . --db demo.db --session-id demo
```

每轮打印 `turn | core_hash | core_changed | full_hash | in_tok | out_tok | cache_hit | cache_miss | cost_usd | latency_ms | tools_called`，结束时打印汇总。

真实 Mock 输出示例（HEAD 实跑）：

```bash
# 首次运行前删除旧的 /tmp/readme_demo.db*，否则 session_id 唯一约束会冲突
PYTHONPATH=src .venv/bin/python -m mini_harness.cli run "Investigate the repo and summarize" \
  --strategy cache-stable --workdir . --db /tmp/readme_demo.db --session-id readme_demo --mock
```

```text
turn=1 | core_hash=24eafd65 | core_changed=0 | full_hash=34bf40c1 | in_tok=549 | out_tok=20 | cache_hit=0 | cache_miss=549 | cost_usd=0.000162 | latency_ms=1 | tools_called=glob
turn=2 | core_hash=24eafd65 | core_changed=0 | full_hash=eb6c9a91 | in_tok=606 | out_tok=24 | cache_hit=549 | cache_miss=57 | cost_usd=0.000041 | latency_ms=1 | tools_called=-
session_id=readme_demo | status=completed | turns=2 | total_in=1155 | total_out=44 | prefix_stable_rate=100.00% | cache_hit_rate=47.53% | total_cost_usd=0.000204
Baseline mock run completed.
```

关键参数：

| 参数 | 说明 |
| --- | --- |
| `--strategy full-history\|naive-truncate\|cache-stable` | 上下文策略（默认 `full-history`） |
| `--db PATH` / `--session-id ID` | 启用 SQLite 持久化 / 固定会话 ID |
| `--mock` | 使用确定性 Mock LLM（无网络） |
| `--max-turns N` | 轮数上限 |
| `--max-concurrency N` / `--max-pending N` | 后台命令并发上限 / 有界队列（背压） |
| `--llm-max-retries N` / `--llm-base-delay S` / `--llm-max-delay S` / `--llm-jitter-ratio R` | 429/529 退避配置 |

### 5.2 `resume`

```bash
mini-harness resume demo --db demo.db --mock
```

启动时打印 `loaded_checkpoint_seq | replayed_events | pending_tool_calls | unknown_unsafe_calls | resume_ms`；
若存在 `unknown` / `waiting_human` 的 `unsafe` 调用，打印待决议清单并返回退出码 `3`。

### 5.3 `resolve`

```bash
mini-harness resolve demo call_09 --as failed --note "verified command had no effect" --db demo.db
# 或 --retry（仅对允许重试的状态）
```

对 `unknown` / `waiting_human` 的工具调用记录人工决议，原子写入 `events(human_decision)` 审计事件。
退出码：`0` 成功，`2` 参数错误或状态不允许。

### 5.4 `stats`

```bash
mini-harness stats demo --db demo.db          # 单会话汇总
mini-harness stats --mock-demo                # 确定性 demo 表
mini-harness stats demo --db demo.db --json   # JSON
```

输出字段：`strategy | runs | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | dup_side_effects | lost_results`。
`dup_side_effects / lost_results` 无法从单会话汇总可靠测量时显示 `N/A`，**不伪造 0**。

---

## 6. 一键 demo（推荐先看这个）

```bash
python scripts/demo.py
```

一条命令、确定性 Mock、无网络、无 API key、**约 1 秒**，展示：

1. **Cache-stable 压缩**：36 轮三组对照，打印 token / cache hit / 成本 / 成功率 / 配对断裂；
2. **崩溃后 resume**：在 F5 边界（工具已执行、结果未落库）注入崩溃，重启恢复并证明 `write_file` **只执行 1 次**、会话仍完成；
3. **后台并发 + 429 退避**：`max_concurrency=3` 的结构性上限（manager 计数 + 子进程日志双口径），以及 `max_retries+1` 次调用后干净失败的有界退避。

可选真实 API 单轮 smoke：

```bash
python scripts/demo.py --real-smoke   # 需要 ANTHROPIC_API_KEY + MODEL_ID；缺失则 SKIP，不影响确定性 demo
```

---

## 7. Benchmark 摘要

完整方法、口径、复现命令与诚实边界见 **[docs/10-benchmark-report.md](docs/10-benchmark-report.md)**，归档原始报告在 `benchmarks/results/`。

| 版本 | 关键结果（Mock / 本地实测） |
| --- | --- |
| v0.2 Cache-Stable Compaction | 36 轮 × 3 策略 × 3 次中位数：`cache-stable` token **-85.6%**、成本 **-80.4%**（vs full），prefix 100%、success 100%、broken pairs 0；纯摘要场景 `compactions 5/5/5`、token **-65.2%** |
| v0.3 Crash-Consistent Resume | F1–F9 **11/11 PASS**，unsafe 自动重放 **0**，平均 resume **≈1.6 ms**，SQLite integrity **ok** |
| v0.4 Concurrency + Backoff | 并发峰值 **4 == cap**（双口径）、取消残留 **0**、`max_retries=5` 时 **6 calls / 5 retries** 后干净失败、背压深度 **2 == max_pending** |
| v0.5 收尾 | `pytest -q` → **66 passed**；`scripts/demo.py` → **4/4 PASS**；v0.2/v0.3/v0.4 全部不变式未退化 |

真实 API 小样本（v0.2，5 轮）：`cache-stable` `6,182 tok / hit 78.68% / $0.000603 / 100%` vs `full-history` `40,744 tok / $0.004621`。**Mock 数据不等于线上 provider 行为**。

---

## 8. 测试与复现

```bash
# 全量测试（66 条，全部确定性 Mock，无网络）
PYTHONPATH=src:. .venv/bin/python -m pytest -q

# benchmark（均以 exit code 0/1 硬判定）
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v02_summary_compaction.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. .venv/bin/python benchmarks/bench_v04_concurrency_backoff.py

# 一键 demo
.venv/bin/python scripts/demo.py
```

---

## 9. 已知边界与剩余风险（必须如实阅读）

1. **`unsafe` 工具不承诺 exactly-once**：`bash` / `bash_background` / `bash_cancel` 在崩溃/超时后只标 `unknown → waiting_human`，**绝不自动重放**；exactly-once 只对带确定性探测的 `idempotent` / `keyed-idempotent` 工具（`write_file` / `edit_file` / 只读工具）承诺。
2. **SIGKILL 孤儿进程**：后台任务是**进程内**资源；正常 `cancel` / `shutdown` / 超时路径已实测 0 残留，但 harness 本身被 `SIGKILL` 时，操作系统层面的子进程组不会被自动回收，不在本项目承诺范围。
3. **退避只覆盖 429/529**：其它 5xx / 网络错误立即抛出；无 `status_code` 时按类名回退 `RateLimitError` / `OverloadedError` / `ServiceUnavailableError`。
4. **Mock vs 真实**：单元测试与故障矩阵全部基于确定性 Mock（LCP 字节模拟）；真实 API 只做小样本 smoke/对照，缓存命中口径依赖 provider 回报，不可得时填 `N/A`。
5. **单机 SQLite**：持久化是单机单文件 SQLite（WAL）；不是分布式存储，不保证多进程同时写同一 session。
6. **`naive-truncate` 是刻意反例**：其"省 token 但成本更高、成功率 0%"用于演示指标陷阱，不是推荐策略。
7. **`ToolSpec.timeout_s` 目前不作为工具执行层的硬超时**（历史已接受的 Should）：超时语义由工具自身/后台管理器实现。
8. **CLI 是单线程调用路径**：v0.5 已修复 `BackgroundTaskManager.submit` 与 `shutdown` 的并发 TOCTOU（in-flight submit 计数），但该 manager 仍按"单次 run 生命周期"设计；长生命周期复用需配合 `max_retained_tasks` 与 `drain_completions()`。
9. **权限 hook 是子串 deny list**，不是安全沙箱；不承诺抵御恶意命令。
10. **benchmark 是单机单次实测**：并发峰值/耗时只验证不变式，不代表线上 SLA。
11. **后台工具 schema description（C5）**：`bash_background` 等工具的描述文本属于模型提示，不属于执行正确性；未注入 manager 时旧工具 schema 保持不变；该描述差异作为已知项接受。

v0.5 对 G4 评审剩余 Should 的处理：

| 编号 | 处理 |
| --- | --- |
| S1 submit/shutdown TOCTOU | **已修复**：in-flight submit 计数 + lifecycle condition；新增确定性回归测试 |
| S2 429/529 文案不一致 | **已修复文档**：`docs/00` / `docs/08` 统一披露 `ServiceUnavailableError` 类名回退 |
| S3 `bash_cancel` 返回瞬时状态 | **已修复**：工具内 bounded `collect` 到终态，返回 `status=<final> cancel_requested=` |
| S4 背压拒绝无完成通知 | **已修复**：拒绝任务进入 completion 通知队列 |
| S5 `_tasks`/`_completions` 无界增长 | **已修复**：`max_retained_tasks` 有界保留 + `drain_completions()` |
| S6 测试覆盖缺口 | **部分补齐 / 书面接受**：补 `shutdown` 后 `submit`、`bash_cancel` 终态输出 2 项 pytest；其余 4 项（超时残留、重复/终态 cancel、`bash_background`+SQLite 崩溃不重放、旧 schema 逐字节）由 G4 独立探针覆盖，未纳入 pytest |
| S7 benchmark cap 断言偏软 | **已修复**：benchmark 与单测都硬断言 `peak == max_concurrency` |
| S8 文档口径边界 | **已修复文档**：区分"工具级崩溃/超时"与"后台任务自身 timeout" |
| C1 CLI 参数校验 | **已修复**：非法 `--max-concurrency/--max-pending/--llm-*` 由 argparse 报错（exit 2） |
| C2/C4/C5 | 书面接受（墙钟抖动、`ToolSpec.timeout_s`、后台工具 schema description），见上 |

---

## 10. 文档索引与 Gate 历程

| 文档 | 内容 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 执行 Agent 协议、Gate 规则、安全不变量 |
| [docs/00-supervisor-review.md](docs/00-supervisor-review.md) | 监管评分、P0、Gate 状态表、执行回应 |
| [docs/01-boundaries.md](docs/01-boundaries.md) | 定位、演进路线、明确不做 |
| [docs/02-state-model.md](docs/02-state-model.md) | 状态机、事务边界、崩溃点、缓存前缀 |
| [docs/03-tool-contract.md](docs/03-tool-contract.md) | 工具三分类、幂等键、恢复/补偿 |
| [docs/04-benchmark-and-fault-matrix.md](docs/04-benchmark-and-fault-matrix.md) | 评测口径、故障矩阵、CLI 契约 |
| [docs/08-v0.4-concurrency.md](docs/08-v0.4-concurrency.md) | 并发/退避/背压契约与实测 |
| [docs/10-benchmark-report.md](docs/10-benchmark-report.md) | v0.2/v0.3/v0.4 benchmark 汇总 |

Gate 历程（每个版本独立过审，未跳 Gate）：

```text
G0 设计契约 → G1 v0.1 基线 → G2 v0.2 Cache-Stable Compaction
→ G3 v0.3 Resume + Idempotency → G4 v0.4 Concurrency + Backoff
→ G5 v0.5 README + demo + benchmark + 已知边界
```
