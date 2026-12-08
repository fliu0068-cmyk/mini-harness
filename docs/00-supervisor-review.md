# 00 · 监管评价与验收门禁（Supervisor Review）

> 监管者：Lead Agent（独立于执行 Agent）
> 对象：`mini-harness`
> 最后审阅：2026-12-08
> 当前快照：commit `4925f6d`，只有 `docs/01-boundaries.md` + `pyproject.toml`，**尚无代码**
> 执行 Agent 规则：**每次开始任务、每次提交前，先读本文件；按 P0 → P1 → P2 处理；完成后更新 §10 状态表。**

---

## 0. 一句话结论

> **设计方向对、边界好、亮点真实；但目前只是“设计草案”，还没达到可开工标准。**
> 先把 4 个契约补齐（状态模型、工具契约、缓存前缀定义、评测/故障矩阵），再写代码；否则 v0.2/v0.3 会反复返工。

**当前评分：7.5/10（设计）；可行性：中高；预计 3–4 周。**

---

## 1. 评分卡

| 维度 | 分数 | 依据 |
|---|---:|---|
| 定位与边界 | 9/10 | 明确不做 GUI/Teams/Cron/SSH/重型中间件，防范围失控 |
| 两个亮点 | 7.5/10 | 真实、可测，但属于工程正确性，不是新品类 |
| 可测性 | 7/10 | 有指标意识；但 baseline、公式、故障矩阵未定义 |
| 技术设计完整度 | 5/10 | 缺状态机、事件模型、工具契约、事务边界 |
| 计划可行性 | 7/10 | v0.3 范围过大；v0.2/v0.3 都需要拆 |
| 面试故事 | 7.5/10 | 有“0 重复副作用 / 缓存成本”故事，但需要硬数据 |
| 工程风险控制 | 6/10 | 没写降级/退出条件、缓存不可得时怎么办 |

---

## 2. 做得好的地方（保留）

1. **边界清楚**：不做桌面端、多 Agent、Cron、SSH、Docker/Kafka/Redis。
2. **v0.1 基线 → v0.2 → v0.3 对比**：有 before/after 意识，这是项目能讲清楚的关键。
3. **两个亮点不是 UI/垂直 prompt**：改的是 agent loop 的上下文与执行层。
4. **依赖极简**：Python 3.11+、`anthropic`、`python-dotenv`、`pytest`。
5. **明确要求实测数据**：每个版本有验收标准，方向正确。

---

## 3. P0 阻塞项（未完成前不要写 v0.2 / v0.3）

### P0-1 状态模型必须先生效

在写 `storage/` 前，必须新增 `docs/02-state-model.md`，定义：

```text
Session
Turn
Event（append-only）
ToolCall
Checkpoint
Usage
```

每个对象要有：

- 主键 / 外键；
- 状态机（`intent → executing → succeeded/failed/unknown`）；
- 事务边界（哪些写入必须同一事务）；
- 崩溃点（在哪个状态之间可能中断）；
- 恢复规则（每种状态怎么处理）。

**没有这个，resume 和幂等账本一定会返工。**

### P0-2 工具契约必须先定义

新增 `docs/03-tool-contract.md`，至少分三类：

| 类型 | 例子 | 恢复策略 |
|---|---|---|
| `idempotent` | 读文件、GET、只读查询 | 可安全重放 |
| `keyed-idempotent` | 写文件、创建资源、带幂等键的 HTTP | 用 idempotency key 查询/重放 |
| `unsafe` | 发邮件、支付、任意 shell 副作用 | 不自动重放；标记 `unknown`，人工确认/补偿 |

每个工具必须声明：

- `name`、`input_schema`；
- `side_effect` 类型；
- 是否支持幂等键；
- 失败是否可补偿；
- 超时/重试策略。

**“副作用重复 0 次”只有在工具契约成立时才可证明。**

### P0-3 “缓存前缀”必须有精确边界

在 `context/` 设计里写清楚：

```text
cacheable_prefix = system + pinned_messages + stable_history
dynamic_tail    = 新 user 消息 + 最近 tool_result + memory 注入
```

必须明确：

- 哪些消息是 pinned（system、当前任务、最近 tool_use/tool_result 对）；
- 哪些可以外置（大 tool_result）；
- 哪些可以摘要（旧 assistant 轮次）；
- 哪些绝不能拆（tool_use/tool_result 对、权限结果）；
- memory 只能追加到 `cacheable_prefix` 之后，不能插到中间；
- 必须记录 `prefix_hash`，并在每轮打印/落库。

**“前缀漂移次数归 0”太绝对**：缓存是 best-effort。  
正确指标是：

- `prefix_hash` 是否变化；
- `prompt_cache_hit_tokens / (hit + miss)`；
- 端到端输入成本（按 DeepSeek 缓存/未缓存单价计算）；
- 任务成功率是否下降。

### P0-4 评测与故障矩阵必须先写

新增 `docs/04-benchmark-and-fault-matrix.md`，至少包含：

**A. 三组对照**

1. `full-history`：全量历史；
2. `naive-truncate`：暴力截断；
3. `cache-stable`：你的方案。

**B. 任务规模**

- 30–50 轮（12–15 轮太短，cache 效果不明显）；
- 包含大 tool_result（文件/日志）；
- 每策略跑 3 次，取中位数；
- 记录 peak/off-peak 价格。

**C. 故障注入矩阵**

| 崩溃点 | 预期 |
|---|---|
| LLM 请求前 | 可重试，无副作用 |
| LLM 返回后、落库前 | 不丢结果；不重复调用 |
| tool intent 后、执行前 | 不重复执行 |
| tool 执行中 | 标记 `unknown` / 查幂等键 |
| tool 执行后、result 落库前 | 恢复时能判断是否已执行 |
| checkpoint 写入中 | SQLite 事务回滚，状态一致 |

### P0-5 v0.3 必须拆分

现在的 v0.3 把三件事混在一起，风险太大：

- SQLite 断点续跑；
- 工具幂等账本；
- 后台并发限流 + 退避。

建议改为：

```text
v0.3  Resume + Idempotency
v0.4  Concurrency + Backoff + Backpressure
v0.5  Benchmark + Demo + README
```

否则会出现“每样都有一点，但都不深”。

---

## 4. P1（v0.1 前应补）

1. **Mock LLM 协议**：先做确定性 Mock，再接真实 API；否则测试不稳定。
2. **事件日志格式**：JSONL 还是 SQLite 表？必须二选一并写清楚。
3. ** hooks 与持久化关系**：PreToolUse 拒绝时是否写账本？PostToolUse 失败怎么记？
4. **权限结果参与恢复**：用户拒绝过的工具，恢复后不能偷偷重试。
5. **CLI/报表格式**：至少定义 `run / resume / stats` 的输出字段。
6. **分支/commit 计划**：`v0.1-baseline`、`v0.2-cache`、`v0.3-resume` 分支与 tag。
7. **降级条件**：缓存指标不可得时，用 `prefix_hash + token cost` 替代；不要硬编“命中率”。

---

## 5. 两个亮点逐项审查

### 亮点 1：Cache-Stable Context Compaction

**判断：真实、可测，但容易过度承诺。**

必须做到：

- 先定义 `cacheable_prefix` 的边界；
- 压缩只动 `dynamic_tail` / 可外置结果；
- 保留 tool_use/tool_result 对；
- 记录 prefix hash、hit/miss、成本；
- 对比 full-history / naive / cache-stable 三组；
- 任务成功率不能下降（否则省 token 没意义）。

**禁止：**

- 只报“token 降了”，不报 cache hit/成本；
- 把 memory 插到前缀中间；
- 宣称“前缀漂移 0 = 100% 命中”。

### 亮点 2：Crash-Consistent Tool Execution

**判断：真实、更难；当前范围过大。**

必须做到：

- 先定义工具三类契约；
- 每个 tool call 有 `intent` / `result` / `status`；
- 恢复时按状态机处理；
- 故障注入覆盖 §3 P0-4 的 6 个崩溃点；
- 证明：重复副作用 = 0、丢失结果 = 0。

**禁止：**

- 把所有工具都说成“可幂等”；
- 只测 file 工具，却宣称所有工具 exactly-once；
- 把“并发 429”与“崩溃恢复”混成一个亮点验收。

---

## 6. 版本门禁（Definition of Done）

| Gate | 必须满足 | 不满足的后果 |
|---|---|---|
| **G0 设计门禁** | 02-state-model / 03-tool-contract / 04-benchmark 完成；01-boundaries 拆分 v0.3 | 不允许写 v0.2/v0.3 |
| **G1 v0.1** | Mock 多轮 + 真实单轮跑通；pytest 全绿；打印 token/耗时/cache | 不允许做 v0.2 |
| **G2 v0.2** | 三组对照；30–50 轮；prefix hash/命中/成本；配对 0 断裂 | 不允许宣称亮点 |
| **G3 v0.3** | 故障矩阵 6 点；重复副作用 0；丢失结果 0；resume 时间 | 不允许做 v0.4 |
| **G4 v0.4** | 并发 ≤ 上限；429 退避；无无限重试 | 不允许收尾 |
| **G5 收尾** | README + demo 脚本 + benchmark 表 + 已知边界 | 不算完成 |

---

## 7. 执行 Agent 的下一步（按顺序）

1. 新增 `docs/02-state-model.md`；
2. 新增 `docs/03-tool-contract.md`；
3. 新增 `docs/04-benchmark-and-fault-matrix.md`；
4. 修改 `docs/01-boundaries.md`：拆分 v0.3 → v0.3/v0.4/v0.5；
5. 提交 `docs: add state/tool/eval contracts`；
6. 再开始 v0.1 代码。

**没有完成 1–5，不要写 `storage/` 和 `context/` 的实现。**

---

## 8. 风险登记

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| DeepSeek 缓存命中不稳定 | 中 | 亮点 1 数据不显著 | 多次跑取中位数；同时报 prefix hash 与成本 |
| 工具副作用无法幂等 | 高 | 亮点 2 过度承诺 | 工具分类；unsafe 工具只记录 + 人工确认 |
| v0.3 范围爆炸 | 高 | 延期/半成品 | 拆 v0.3/v0.4 |
| LCC 抽取成本高 | 中 | 进度慢 | 只抽 s15/s_full 核心，不追求全功能 |
| 真实 API 成本 | 中 | 评测预算超 | 先 Mock；真实只跑小样本 |
| 指标好看但任务变差 | 中 | 省 token 但成功率下降 | 必须同时报成功率/完成率 |

---

## 9. 已确认决策（2026-12-08）

1. **时间**：不设截止日期；按 Gate 持续推进，不为了赶时间砍正确性。
2. **API 预算**：无硬上限；Mock 用于单元测试，真实 API 用于 benchmark 和 smoke。
3. **交付形态**：**CLI 优先**；CLI 跑通前不做 Web。
4. **并发限流**：保留 v0.4；时间不紧，不砍，但必须排在 v0.3 之后。
5. **unsafe 工具**：默认**只记录 + 人工确认/补偿**，不承诺自动 exactly-once；exactly-once 只对 `idempotent` / `keyed-idempotent` 工具承诺。此项如用户有不同要求，以用户为准。

---

## 10. 监管更新协议 / 变更记录

**执行 Agent 每次提交前：**

1. 读本文件；
2. 对照当前 Gate，确认自己在哪个阶段；
3. 在 commit message 里写 `gate: Gx`；
4. 完成后更新下面状态表。

**监管 Agent 每次审阅：**

1. 看最新 commit / diff；
2. 更新评分卡、P0/P1、风险；
3. 在变更记录里写“通过/打回 + 原因”；
4. 不通过时，明确“下一步只做什么”。

### 状态表

| 日期 | 触发 | 结论 | 下一步 |
|---|---|---|---|
| 2026-12-08 | init commit `4925f6d` | 设计草案，未达 G0 | 补 02/03/04，拆 v0.3 |
| 2026-12-08 | 用户确认决策；新增 `AGENTS.md` | 时间/API/CLI 已定；G0 仍未通过 | 执行 Agent 先补 02/03/04，再开工 |
| 2026-12-08 | 执行 Agent 提交 `cfbcabd`（补齐 `02/03/04`，拆分 `01` v0.3→v0.3/v0.4/v0.5） | G0 交付物已提交，待监管 Agent 审阅（尚未通过，未动 `src/`） | 等监管 Agent 审阅 G0 |

### 变更记录

- 2026-12-08：创建监管文件；结论 7.5/10；P0 五项；建议先补契约再写代码。
- 2026-12-08：记录用户决策（不限时间、API 无上限、CLI 优先）；新增执行 Agent 入口 `AGENTS.md`；G0 仍未通过。

---

## 11. 监管者会打回的情况

出现以下任一情况，直接打回：

- 没定义状态机就开始写 `storage/`；
- 没定义工具契约就宣称“副作用 0 重复”；
- 只报 token 降幅，不报 cache hit/成本/成功率；
- 把 v0.3 三件事混在一起，没有拆分；
- 只跑 12 轮就宣称缓存优化有效；
- 用真实 API 代替 Mock 做单元测试，导致测试不稳定；
- 把“工程正确性”包装成“新 Agent 框架”。
