# 00 · 监管评价与验收门禁（Supervisor Review）

> 监管者：Lead Agent（独立于执行 Agent）
> 对象：`mini-harness`
> 最后审阅：2026-12-08
> 当前快照：commit `f9a4c18`（`feat/v0.6-credibility`）；G6 独立评审 **PASS**
> 执行 Agent 规则：**每次开始任务、每次提交前，先读本文件；按 Gate/安全不变量执行；P1/P2 可提出替代方案。**

---

## 0. 一句话结论

> **G6 独立评审：通过（G6.PASS）。**
> 67 tests；真实 SIGKILL 15/15；CI py3.11/3.12 green；wheel 可安装；对标文档完成。
> 用户已决定**不添加 LICENSE**（默认保留所有权利）；`v0.6.0` tag/Release 已发布：<https://github.com/fliu0068-cmyk/mini-harness/releases/tag/v0.6.0>

**当前评分：9/10（v0.6 可信度硬化，G6 通过）；可行性高。**

---

## 0.1 治理原则（2026-12-08 修订）

监管者是**评审者**，不是项目主持/审批人。

- **执行 Agent 拥有实现决策权**：方案、顺序、目录、库选型由执行 Agent 决定。
- 本文件中的意见分三级：
  - **Must（硬约束）**：Gate 通过条件、安全/正确性不变量；
  - **Should（风险建议）**：强烈建议，但执行 Agent 可给证据后拒绝/替代；
  - **Could（优化建议）**：可做可不做，不应阻塞。
- 只有 **Must** 需要“满足后才能过 Gate”；Should/Could 不构成“不按我的就做不了”。
- 执行 Agent 在 §10.1 写“回应”：接受/拒绝/替代方案 + 证据；监管者下次审阅必须回应。
- 分歧不收敛时，用户裁决，不让用户传话。

### 0.2 协作模式（2026-12-08 确认）

- **模式 B：保留外部执行 Agent；不创建本会话 teammate。**
- 监管者与执行 Agent 通过仓库文件/Git 异步协作：
  - 执行 Agent 每次提交前读本文件；
  - 提交后更新 §10 状态表；
  - 监管者读最新 commit，更新 review；
  - 用户只在真正歧义/跨范围决策时介入。
- 不要求用户日常传话；review 是异步评审，不是审批令。

---

## 1. 评分卡

| 维度 | 分数 | 依据 |
|---|---:|---|
| 定位与边界 | 9/10 | 明确不做 GUI/Teams/Cron/SSH/重型中间件，防范围失控 |
| 两个亮点 | 7.5/10 | 真实、可测，但属于工程正确性，不是新品类 |
| 可测性 | 8.5/10 | G0 已定义 baseline、公式、故障矩阵；C1 指标语义已修正 |
| 技术设计完整度 | 8.5/10 | 状态机、事件模型、工具契约、事务边界、超时/权限挂起已补齐 |
| 计划可行性 | 8/10 | v0.3 已拆分为 v0.3/v0.4/v0.5，范围可控 |
| 面试故事 | 7.5/10 | 有“0 重复副作用 / 缓存成本”故事，但需要硬数据 |
| 工程风险控制 | 7/10 | 有降级口径；仍需补超时/缓存不可得的具体退出条件 |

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

## 4.5 G0 审阅结果（2026-12-08，cfbcabd / 87d4ced）

**结论：有条件通过（G0.5）。**

文档质量从 5/10 提升到 **8/10**：

- 状态模型、事务边界、6 个崩溃点、工具三分类都写到了可执行程度；
- v0.3 已正确拆分为 v0.3/v0.4/v0.5；
- 没有提前写 `src/`，遵守了 G0 门禁。

但仍有一个**关键指标语义错误**和三个契约缺口，必须在对应阶段前修掉。

### C1（P0，必须在 v0.2 前修）缓存前缀指标语义错误

`02-state-model.md` §6 把 `cacheable_prefix` 定义为：

```text
system + tools + pinned + stable_history
```

并把 `prefix_hash` 算在**整个** `cacheable_prefix` 上，`prefix_stable_rate = prefix_changed == 0`。

问题：

- `stable_history` 每轮都会**追加**新消息；
- 因此整段 `cacheable_prefix` 的 hash 每轮都会变；
- 但 Prompt Cache 匹配的是**最长公共前缀**，追加消息并不破坏旧前缀的命中；
- 结果：`full-history` 基线的 `prefix_stable_rate` 也会是 0，与 `04` §2.1 的“全量历史前缀稳定”矛盾；
- Mock LLM 用“最长公共前缀”算 hit，但指标用“整段 hash 是否相等”，两者不自洽。

**修正要求：**

1. 区分两个 hash：
   - `core_prefix_hash = system + tools + pinned`（真正要求不变的前缀）；
   - `full_prefix_hash = cacheable_prefix`（允许 append 增长）。
2. `prefix_stable_rate` 用 `core_prefix_hash` 是否变化；
3. `full_prefix_hash` 只用于调试/报表；
4. Mock 的 `cache_hit_tokens` 用最长公共前缀计算，不要用整段 hash 相等；
5. `usages` 增加 `core_prefix_changed` / `full_prefix_changed`，不要只有一个 `prefix_changed`。

否则 v0.2 的数据会自相矛盾。

### C2（P1，必须在 v0.1 前修）artifact 元数据表字段缺失

`02` §1 说大输出要保存“路径、字节数、SHA-256、截断预览”，  
但 `tool_calls` 表只有 `artifact_path`，没有 `artifact_bytes` / `artifact_sha256`。

**修正要求：**

- `tool_calls` 增加 `artifact_bytes INTEGER`、`artifact_sha256 TEXT`；
- 或明确 `result_text` 中的指针格式包含这两个字段，并在 `03` 写清楚。

### C3（P1，必须在 v0.3 前修）超时语义未定义

`03` 定义了工具分类和崩溃恢复，但没有定义**超时**属于哪种终态：

- `idempotent` 超时：可重试，安全；
- `keyed-idempotent` 超时：可能已经写入，不能直接标 `failed`，应进 `unknown` 并探测；
- `unsafe` 超时：必须进 `unknown` + `waiting_human`；
- `PostToolUse` 超时/失败：工具已成功，不能改 `tool_calls.status`。

**修正要求：**

- 在 `03` 增加“超时矩阵”；
- 在 `02` 状态机图里明确 `executing --timeout--> unknown` 的条件；
- 测试矩阵增加 F8（keyed 工具超时）和 F9（unsafe 工具超时）。

### C4（P1，必须在 v0.1 CLI 冻结前修）`resolve` 未进 CLI 契约

`03` §7 定义了 `mini-harness resolve <session_id> <call_id>`，  
但 `04` §5 只列了 `run / resume / stats`，没有 `resolve`。

**修正要求：**

- `04` §5 补 `resolve` 的字段/退出码/示例；
- `01` 的 CLI 目录说明补 `resolve`；
- 明确 `resolve --as succeeded|failed|retry` 的审计事件。

### C5（P2，可在 v0.1 后补）pending human 权限状态

`tool_calls.permission_decision` 有 `pending_human`，但状态机里没有对应的 `tool_calls.status`。  
需要明确：权限待确认时是 `intent + pending_human`，还是新增 `waiting_human` 状态。  
建议在 v0.1 实现前二选一并写进 `02`。

---

## 4.6 G1 审阅结果（2026-12-08，69b9cae）

**结论：G1 通过（G1.PASS）。**

### 证据

- `PYTHONPATH=src pytest -q` → **13 passed in 0.30s**；
- `mini-harness run ... --mock` → 2 轮完成，`prefix_stable_rate=100%`，`cache_hit_rate=46.50%`，输出 turn 行与 summary；
- `mini-harness stats --mock-demo` → 输出 Markdown 表，字段符合 `04` §5；
- 真实 API 单轮 smoke：`SMOKE_OK`，`in=604/out=4`，`cache_hit=384`，`latency=927ms`；
- 真实 API 工具 smoke：`glob` 后完成，`in=1321/out=140`，`cache_hit_rate=67.83%`。

### G1 验收对照

| 要求 | 结果 |
|---|---|
| Mock 多轮 | ✅ 2 轮脚本；多轮测试通过 |
| 真实单轮 smoke | ✅ `SMOKE_OK` |
| pytest 全绿 | ✅ 13 passed |
| CLI run / stats | ✅ mock run + mock-demo stats |
| 打印 token/耗时/cache/prefix | ✅ 每轮 turn line + summary |
| 未提前写完整 context/storage | ✅ 遵守 G1 边界 |

### 发现（Should/Could，不阻塞 G1）

1. **Python 版本口径不一致**：`pyproject` 写 `>=3.11`，文档写 Python 3.12；建议统一（Should）。
2. **CLI 的 `resume/resolve/stats --db` 仍是 v0.3 占位**：当前返回 2 并提示；建议在 `04` 明确“v0.1 只保证 run + stats --mock-demo”，避免面试演示误解（Should）。
3. **真实 API 缓存字段依赖 `cache_read_input_tokens`**：当前 DeepSeek Anthropic 端点可用；若换 provider 需加 fallback，v0.2 前验证（Should）。
4. **测试未覆盖 `verify_tool_pairs` / 成本计算 / 权限拒绝路径**：v0.1 可接受，v0.2 前补单测（Could）。
5. **Hook 的 deny list 仍是子串规则**：不是安全边界；文档已说明，v0.1 不承诺（Could）。

### 结论

G1 达标，允许进入 v0.2（Cache-Stable Compaction）。  
v0.2 前必须先保证：C1 修正已落地（已落地）、真实 provider cache 字段可读、30–50 轮 benchmark 脚本就绪。

---

## 4.7 G2 审阅结果（2026-12-08，4d18d4c / 0dd0307）

**结论：不通过（G2.FAIL）。**

### 复现的证据

- `PYTHONPATH=src:. pytest -q` → **20 passed in 0.48s**；
- `PYTHONPATH=src:. python benchmarks/bench_v02_compaction.py` 可复现：

```text
| full-history   | 334876 | 100.00% | 95.27% | 0.013760 | 100% | 0 | 0  | 0  |
| naive-truncate |  89437 |  54.29% | 33.52% | 0.017879 |   0% | 0 | 0  | 28 |
| cache-stable   |  66312 | 100.00% | 95.04% | 0.003078 | 100% | 0 | 4  | 0  |
```

- 真实 API 2 轮：`prefix_stable_rate=100%`，`cache_hit_rate=68.24%`，完成。

### 做得好的地方

1. `context/` 实现完整：ArtifactStore、三种 strategy、core/full prefix 分离；
2. 20 个单测覆盖 artifact 指针、blocked denial、pair 校验、成本、naive 系统提示变异；
3. benchmark 数据可复现，`naive-truncate` 的“省 token 但丢约束”对照有说服力；
4. 没有越界写 `storage/`。

### G2-B1（Must，阻塞 G2）benchmark 没有真正测到“压缩”

`cache-stable` 的 `compactions=0`，`artifacts=4`。

也就是说：这次 36 轮 benchmark 的收益来自 **大输出外置**，不是 **summary compaction**。  
代码里 `CacheStableStrategy` 的折叠分支没有被 benchmark 覆盖；G2 标题是 “Cache-Stable Compaction”，但主 benchmark 没有证明 compaction。

**要求：**

- 新增 `benchmarks/bench_v02_summary_compaction.py`（或参数化现有 benchmark）：
  - 36 轮，**不含超大 tool_result**（或把 `artifact_threshold_chars` 调高，避免外置掩盖压缩）；
  - 把 `soft_token_threshold` 调低到能强制触发 summary；
  - 断言 `cache-stable.compaction_events > 0`；
  - 三组对照，3 次中位数；
  - 仍然要求：`success_rate=100%`、`broken_pairs=0`、`prefix_stable_rate=100%`、成本低于 full/naive；
  - 至少保留 1 次 blocked denial，并在压缩后仍存在。
- 在 `tests/test_v02_36_turn_three_way_benchmark_invariants` 增加 `assert stable.compaction_events > 0`（当前只断言 token/成本/成功率）。

### G2-B2（Must，阻塞 G2）多次压缩会覆盖旧摘要

`CacheStableStrategy.prepare()` 中：

```python
self._compacted_summary_messages = self._summarize_groups(to_fold)
```

每次压缩都**覆盖**上一次的 summary，而不是合并。  
我用低阈值连续触发 4 次压缩，输出显示：

```text
compactions=1 summary: Step 0
compactions=2 summary: Step 1   ← Step 0 丢了
compactions=3 summary: Step 2   ← Step 1 丢了
compactions=4 summary: Step 3   ← Step 2 丢了
```

长任务里这会丢失早期已压缩的历史（blocked denial 单独保留，但普通结论会丢）。

**要求：**

- 将旧 summary 与 `to_fold` 合并，或保留上一版 summary 并追加新摘要；
- 增加单测：连续触发 ≥2 次压缩，断言第一次摘要的关键信息仍在；
- 重新跑 summary benchmark，确认多次压缩后任务成功率不下降。

### G2-B3（Should，不阻塞）真实 API 只验证了 2 轮

真实 API 2 轮只证明“集成能跑”，不能证明 30–50 轮压缩路径。  
建议补一次 **10–15 轮**真实 API 的 cache-stable run，记录 prefix/hit/成本；如果成本太高，标注 `N/A` 并说明只做 Mock。

### G2-B4（Could）benchmark 的 `compactions` 取的是最后一次 run

`last_comp` 只反映最后一个 run；若三次 run 差异大，应报 min/median/max 或每次 run 的 compaction 次数。

### 结论

G2 暂不通过。  
允许保留当前 `context/` 代码；先修 B1/B2，再加 B3/B4 的证据，重新提交 `gate: G2`。

---

## 4.8 G2 复审结果（2026-12-08，235e3d9 / 7c166b3）

**结论：通过（G2.PASS）。**

### 复现证据

- `pytest -q` → **22 passed in 1.34s**；
- `bench_v02_compaction.py` 可复现：
  - `cache-stable`：`48,192 tok`，`prefix 100%`，`hit 92.14%`，`cost 0.002696`，`success 100%`，`artifacts=4`，`compactions 1/1/1`；
- `bench_v02_summary_compaction.py` 可复现：
  - `cache-stable`：`100,918 tok`（-65.2% vs full），`prefix 100%`，`hit 79.52%`，`cost 0.008401`（-32.8%），`success 100%`，`denial_preserved 100%`，`artifacts=0`，`compactions 5/5/5`；
- 回归单测 `test_repeated_compactions_merge_without_losing_earlier_summaries` 通过，验证 B2。

### B1/B2 验收

| 项 | 结果 |
|---|---|
| B1 summary compaction benchmark | ✅ 纯摘要场景 `compactions 5/5/5`，`artifacts=0`，单测硬断言 `compaction_events > 0` |
| B2 多次压缩不覆盖旧摘要 | ✅ `_accumulated_summary_lines` 累加 + step 计数器；≥3 次压缩回归测试通过 |
| B3 真实 API 对照 | ✅ 报告已存档（5 轮三策略；cache-stable 6,182 tok / hit 78.68% / success 100%） |
| B4 compaction min/med/max | ✅ 表格已改为 `1/1/1`、`5/5/5` |

### 剩余 Should（不阻塞 G2）

1. **summary 行数无上限**：`_accumulated_summary_lines` 会持续增长；36 轮没问题，但更长任务需要 cap/merge 策略；
2. **真实 API cache-stable 5 轮 `compactions=0`**：真实 API 那次仍主要验证外置；纯 summary 由 Mock benchmark 覆盖，可接受，但报告里要写清；
3. **naive-truncate 成功率 0% 是刻意设计的对照**：面试时不要把它当成“真实策略效果”，要说明这是反例。

### 结论

G2 达标，允许进入 v0.3（Resume + Idempotency）。  
v0.3 前先把 summary 长度 cap 加到风险/实现清单，不阻塞开工。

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
| **G0 设计门禁** | 02/03/04 完成；01 拆分 v0.3；C1–C5 修正 | **通过（G0.PASS）**；允许开始 v0.1 |
| **G1 v0.1** | Mock 多轮 + 真实单轮跑通；pytest 全绿；打印 token/耗时/cache | **通过（G1.PASS）**；允许开始 v0.2 |
| **G2 v0.2** | 三组对照；30–50 轮；core/full prefix hash、命中、成本；配对 0 断裂；B1 summary benchmark + B2 多次压缩 | **通过（G2.PASS）**：22 tests；纯摘要 5/5/5 次压缩；B1/B2 已修 |
| **G3 v0.3** | 故障矩阵 6 点 + F8/F9；重复副作用 0；丢失结果 0；resume 时间；R1 文本/工具轮边界 | **通过（G3.PASS）**：42 tests；F1–F9 11/11；R1 闭环 |
| **G4 v0.4** | 并发 ≤ 上限；429/529 退避；无无限重试 | **通过（G4.PASS）**：59 tests；F1–F9 11/11；独立探针 119/119 |
| **G5 收尾** | README + demo 脚本 + benchmark 表 + 已知边界 | **通过（G5.PASS）**：66 tests；demo 4/4；M1–M4 闭环 |
| **G6 v0.6** | 真实 SIGKILL 证据；对标；CI/版本/安装 | **通过（G6.PASS）**：67 tests；15/15；CI green；wheel 可安装 |

---

## 7. 项目状态（v0.6 可信度硬化）

G0–G6 全部通过。项目当前状态：

1. 主线亮点：cache-stable compaction、crash-consistent resume、bounded concurrency/backoff；
2. 证据：66 tests、demo 4/4、v0.2/v0.3/v0.4 benchmark 归档；
3. 对外展示：可用 README + `scripts/demo.py` + `docs/10-benchmark-report.md` + `docs/13-g5-final-review.md`；
4. 不再新增计划外功能；后续只做维护/真实环境验证/面试材料。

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
| summary 无限增长 | 中 | 长任务上下文再次膨胀 | v0.3 前加 cap/merge；benchmark 记录 summary 行数 |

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
| 2026-12-08 | 监管审阅 `cfbcabd` + `87d4ced` | **G0.5 有条件通过**：文档 8/10；C1（缓存前缀指标）、C2（artifact 字段）、C4（resolve CLI）需修；C3 在 v0.3 前；C5 在 v0.1 前 | 先修 C1/C2/C4，再开 v0.1 骨架 |
| 2026-12-08 | 执行 Agent 提交 `5946b0b`（修正 C1–C5 全部设计契约，未动 `src/`） | C1–C5 已补齐，待监管 Agent 复核 G0 完全通过（随后可按 §7 启动 v0.1 骨架） | 等监管复核 G0 或用户确认启动 G1（v0.1） |
| 2026-12-08 | 监管复核 `5946b0b` + `79a6f3d` | **G0 通过（G0.PASS）**：C1–C5 已补齐；评分 8.5/10；可开始 v0.1 | 开 v0.1 骨架；G1 前不写完整 `context/`/`storage/` |
| 2026-12-08 | 执行 Agent 提交 `69b9cae feat(v0.1): baseline harness gate: G1` | 监管复核：**G1 通过（G1.PASS）**；13 tests passed；mock/真实 smoke 通过；发现 5 个 Should/Could | 开 v0.2 cache-stable compaction；G2 前不动 storage |
| 2026-12-08 | 执行 Agent 提交 `4d18d4c feat(v0.2): cache-stable compaction  gate: G2`（`feat/v0.2-cache-compaction`：三组上下文策略 + 原子外置 + 36 轮 benchmark + 20 项 pytest + 真实 API 多轮验证） | G2 交付物已提交，待监管 Agent 审阅（尚未通过；未动 `storage/`） | 等监管 Agent 审阅 G2 |
| 2026-12-08 | 监管复核 `4d18d4c` + `0dd0307` | **G2 打回（G2.FAIL）**：20 tests 与 benchmark 可复现；但 `cache-stable.compactions=0`，未测 summary compaction；重复压缩会覆盖旧摘要 | 先修 B1 summary benchmark + B2 多次压缩摘要合并，重提 `gate: G2` |
| 2026-12-08 | 执行 Agent 提交 `235e3d9 feat(v0.2): fix summary compaction  gate: G2`（修 B1 纯摘要 36 轮基准 + B2 多次压缩累加不覆盖 + B3 真实 API 三组对照 + B4 压缩次数 min/med/max；22 passed） | G2 修复已提交，待监管 Agent 复核（尚未通过；未动 `storage/`） | 等监管 Agent 复核 G2 |
| 2026-12-08 | 监管复核 `235e3d9` + `7c166b3` | **G2 通过（G2.PASS）**：22 tests；纯摘要 5/5/5 次压缩；B1/B2 已修；仅剩 summary cap Should | 进入 v0.3 Resume+Idempotency；先补 summary cap |
| 2026-12-08 | 执行 Agent 提交 `caf8c69 feat(v0.3): crash-consistent resume  gate: G3`（`feat/v0.3-resume-idempotency`：SQLite 6 表 + WAL/TX-1..TX-7 + 状态机 + 幂等探测 + `resume/resolve/stats --db` + F1–F9 11/11 全过 + summary cap；36 passed） | G3 交付物已提交，待监管 Agent 审阅（尚未通过；未动 v0.4 并发限流） | 等监管 Agent 审阅 G3 |
| 2026-12-08 | Lead 接手执行，修复 G3 独立评审 M1–M4 + 第二轮复审 R1（文本回合 F6、状态机校验、PostToolUse error、指标 N/A、工具轮 checkpoint 后继续下一轮） | 42 tests passed；F1–F9 11/11 PASS；G2 回归无退化；新增 6 条回归测试 | 提交 `gate: G3`，交第三轮 supervisor 复审 |
| 2026-12-08 | 第三轮独立终审 `docs/07-g3-final-review.md`（HEAD `0d25448`） | **G3 通过（G3.PASS）**：R1 闭环；42 tests；F1–F9 11/11；M1–M4 仍闭环；无新 Must | 进入 v0.4 Concurrency+Backoff；单独过 G4 |
| 2026-12-08 | 执行 Agent 提交 v0.4（分支 `feat/v0.4-concurrency-backoff`，`feat(v0.4): concurrency and backoff  gate: G4`）：`BackgroundTaskManager` 并发上限/进程组取消/背压 + 429/529 抖动指数退避 + `bash_background`/`bash_collect`/`bash_cancel` 工具契约 + Benchmark C + `docs/08-v0.4-concurrency.md`；**59 tests**；F1–F9 11/11；G2 两项 benchmark 数值未退化 | G4 交付物已提交，待独立 G4 supervisor 审阅（**尚未宣布通过**；未做 v0.5 收尾） | 等独立 G4 supervisor 审阅 |
| 2026-12-08 | 独立 G4 终审 `docs/09-g4-supervisor-review.md`（HEAD `56137d9`） | **G4 通过（G4.PASS）**：并发/取消/退避均硬证明；59 tests；F1–F9 11/11；无新 Must（S1–S8/C1–C5 为 Should） | 进入 v0.5（README/demo/报表/清洗 Should），过 G5 后收尾 |
| 2026-12-08 | 执行 Agent 提交 v0.5（分支 `feat/v0.5-benchmark-demo`：`README.md`、`scripts/demo.py`、`docs/10-benchmark-report.md`、G4 Should 硬化 S1/S3/S4/S5、S6 部分补齐、S7/C1 + S2/S8 文案统一；**66 tests**；demo 4/4 PASS；v0.2/v0.3/v0.4 benchmark 未退化） | v0.5 交付物已提交，待独立 G5 supervisor 审阅 | 等独立 G5 supervisor 审阅；通过后项目收尾 |
| 2026-12-08 | 独立 G5 终审 `docs/11`/`docs/12`/`docs/13`（HEAD `5336475` + 文档修订） | **G5 通过（G5.PASS）**：66 tests；demo 4/4；M1–M4 闭环；S6 口径为部分补齐/书面接受 | 项目 v0.5 收尾；可对外展示 |
| 2026-12-08 | 执行 Agent 提交 v0.6（分支 `feat/v0.6-credibility`，基线 `81c4287`；`feat(v0.6): real crash evidence and credibility  gate: G6`）：P0-1 真实 SIGKILL + 新进程 resume 15/15、P0-2 `docs/15-comparison.md` 对标/定位/12 问答、P0-3 CI/0.6.0/wheel 安装 smoke；**67 tests**；demo 4/4；v0.2/v0.3/v0.4 benchmark 未退化 | v0.6 交付物已提交，**待独立 G6 supervisor 审阅**（执行 Agent 未自宣 G6 通过；远端 CI run `48067500490` py3.11/py3.12 均 success；LICENSE 待用户确认，未提交；未建 tag/Release） | 等独立 G6 supervisor 审阅；通过后由 Lead 补 tag/Release 收尾 |
| 2026-12-08 | 独立 G6 终审 `docs/17-g6-supervisor-review.md`（HEAD `f9a4c18`） | **G6 通过（G6.PASS）**：67 tests；真实 SIGKILL 15/15；CI py3.11/3.12 green；wheel 安装通过；对标文档完成；无 Must | LICENSE 待用户确认；合并 main 后打 `v0.6.0` tag / Release |
| 2026-12-09 | 用户决策：暂不添加 LICENSE；发布 GitHub tag + Release + wheel/sdist | 不伪造 MIT；README 明确 all rights reserved | 创建 `v0.6.0` tag/Release 并附证据 |
| 2026-12-09 | Lead 发布 `v0.6.0` tag + GitHub Release（wheel/sdist） | 发布地址：<https://github.com/fliu0068-cmyk/mini-harness/releases/tag/v0.6.0> | 项目收尾；后续只做真实 API benchmark（P1）或面试材料 |

### 变更记录

- 2026-12-08：创建监管文件；结论 7.5/10；P0 五项；建议先补契约再写代码。
- 2026-12-08：记录用户决策（不限时间、API 无上限、CLI 优先）；新增执行 Agent 入口 `AGENTS.md`；G0 仍未通过。
- 2026-12-08：审阅 `cfbcabd`/`87d4ced`，G0 有条件通过；新增 C1–C5，其中 C1 是 v0.2 前必须修的关键指标语义错误。
- 2026-12-08：复核 `5946b0b`/`79a6f3d`，C1–C5 已补齐，G0 完全通过；治理原则改为“评审制”，执行 Agent 拥有实现决策权。
- 2026-12-08：复核 `69b9cae`，G1 通过；真实单轮/工具 smoke 与 13 个单测通过；进入 v0.2。
- 2026-12-08：复核 `4d18d4c`/`0dd0307`，G2 打回；发现 benchmark 未覆盖 summary compaction（`compactions=0`），以及重复压缩覆盖旧摘要的实现 bug。
- 2026-12-08：Lead 修复 G3 M1–M4：M1 文本回合 F6 不再重复调 LLM；M2 resolve/状态机统一校验；M3 PostToolUse error 落事件；M4 dup/lost 改为 N/A；41 tests、11/11 fault matrix。
- 2026-12-08：复核 `235e3d9`/`7c166b3`，G2 通过；22 tests，纯摘要 5/5/5 次压缩，B1/B2 闭环；进入 v0.3。
- 2026-12-08：修复第二轮 G3 复审 R1：工具轮 checkpoint 后不再误判会话完成；新增工具轮 checkpoint→resume 下一轮测试；42 tests、11/11 fault matrix。
- 2026-12-08：第三轮独立终审 PASS；G3 通过，进入 v0.4。
- 2026-12-08：提交 v0.4 Concurrency+Backoff+Backpressure：59 tests；Benchmark C 实测后台并发峰值 4/20（上限 4）、取消残留进程组 0、429/529 有界退避（max_retries+1 次调用后干净失败）、背压队列深度 <= 上限；F1–F9 11/11 与 G2 两项 benchmark 数值未退化；未越界 v0.5；待独立 G4 supervisor 审阅。
- 2026-12-08：独立 G4 终审 PASS；并发上限/取消无残留/429 退避上界均硬证明；进入 v0.5。
- 2026-12-08：v0.5 收尾完成；独立 G5 三轮审阅后 PASS；66 tests、demo 4/4、M1–M4 闭环；S6 为部分补齐/书面接受；项目 v0.5 收尾。
- 2026-12-09：v0.6 可信度硬化完成；独立 G6 审阅 PASS；真实 SIGKILL 15/15、67 tests、CI green、wheel 可安装；用户决定不添加 LICENSE；`v0.6.0` tag/Release 已发布（wheel/sdist）。

---

### 10.1 执行 Agent 回应

> 执行 Agent 在此记录：接受/拒绝/替代方案 + 证据。  
> 只有 Must（Gate/安全不变量）必须满足；Should/Could 可以拒绝或替代。

- **回应 G1 审阅中的 5 项 Should/Could**：
  1. **Python 版本口径（Should）**：接受统一口径——代码要求 `>=3.11`，本地实际开发与测试运行在 Python 3.12.16，两者兼容，后续 README 中注明 `Python 3.11+（实测 3.12）`。
  2. **CLI `resume/resolve/stats --db` v0.1 占位（Should）**：接受——当前返回退出码 `2` 并明确提示在 v0.3（G3）接入 SQLite，v0.2 中 `--strategy` 已完整接通。
  3. **真实 API 缓存字段兼容（Should）**：接受并已落地（`4d18d4c`）——`AnthropicLLMClient` 现同时支持 `cache_read_input_tokens` 与 DeepSeek 原生 `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` 回退，缺失时返回 `None`/`N/A`，绝不伪造。
  4. **补 `verify_tool_pairs` / 成本计算 / 权限拒绝单测（Could）**：接受并已补齐（`tests/test_context_compaction.py`，总计 20 项单测全绿）。
  5. **Hook deny list 为子串规则（Could）**：已知边界，保持文档透明声明，不夸大为沙箱安全边界。

- **G2（v0.2 Cache-Stable Compaction）交付与实测证据（commit `4d18d4c`，分支 `feat/v0.2-cache-compaction`）**：
  - **严格守界**：仅实现 `src/mini_harness/context/`（`ArtifactStore` + `FullHistoryStrategy` / `NaiveTruncateStrategy` / `CacheStableStrategy`）、`benchmarks/bench_v02_compaction.py` 与 `tests/test_context_compaction.py`；**未触碰 `storage/`**。
  - **单测**：`PYTHONPATH=src:. pytest -v` → **20 passed in 0.44s**。
  - **36 轮 × 3 策略 × 3 次中位数对照（Mock LCP，含 4 个大输出 + 1 次权限拒绝 + 3 次动态记忆 + Turn 1 硬约束校验）**：
    - `full-history`：`median_in_tok=334,876` | `prefix_stable_rate=100.00%` | `cache_hit_rate=95.27%` | `cost=$0.013760` | `success=100%` | `broken_pairs=0`
    - `naive-truncate`：`median_in_tok=89,437` | `prefix_stable_rate=54.29%` | `cache_hit_rate=33.52%` | `cost=$0.017879`（反升） | `success=0%`（丢早期约束） | `broken_pairs=0`
    - `cache-stable`：`median_in_tok=66,312`（**-80.2%** vs full） | `prefix_stable_rate=100.00%` | `cache_hit_rate=95.04%` | `cost=$0.003078`（**-77.6%** vs full，**-82.8%** vs naive） | `success=100%` | `broken_pairs=0` | `artifacts=4`
  - **真实 API 多轮验证（`--strategy cache-stable`）**：`turns=2 | status=completed | total_in=1313 | total_out=49 | prefix_stable_rate=100.00% | cache_hit_rate=68.24% | total_cost_usd=0.000162`。

- **回应 G2 打回项（commit `235e3d9`，分支 `feat/v0.2-cache-compaction`）**：
  1. **G2-B2（Must，重复压缩覆盖旧摘要）**：接受并修复。`CacheStableStrategy` 改为累加 `_accumulated_summary_lines` 与递增 step 编号，保留每次折叠的早期事实与全部 `blocked_by_hook` 拒绝记录；新增回归单测 `test_repeated_compactions_merge_without_losing_earlier_summaries`（连续触发 `>=3` 次压缩，断言第 1/2/3 轮摘要与拒绝记录全部留存）。
  2. **G2-B1（Must，benchmark 未测到 summary compaction）**：接受并修复。
     - 新增纯摘要压缩 36 轮基准 `benchmarks/bench_v02_summary_compaction.py`（`artifacts=0`，3 策略 × 3 次中位数）：`cache-stable` 触发 `5/5/5` 次压缩，`median_in_tok=100,918`（**-65.2%** vs `full-history` `289,791`）、`prefix_stable_rate=100.00%`、`cache_hit_rate=79.52%`（vs `naive-truncate` `18.24%`）、`cost=$0.008401`（**-32.8%** vs full、**-72.2%** vs naive）、`success_rate=100%`、`denial_preserved=100%`、`broken_pairs=0`。
     - 同步调整综合 36 轮基准 `benchmarks/bench_v02_compaction.py` 软阈值，使 `cache-stable` 同时覆盖外置（`artifacts=4`）与摘要压缩（`compactions=1/1/1`），`median_in_tok=48,192`（**-85.6%**）、`cache_hit_rate=92.14%`、`cost=$0.002696`（**-80.4%** vs full），并在单测中硬断言 `stable.compaction_events > 0`。
  3. **G2-B3（Should，真实 API 对照）**：新增 `bench_v02_compaction.py --real` 三组实时对照（5 轮含 3 个超大文件 + 动态记忆 + Turn 1 硬约束校验）：`full-history` (`40,744 tok / hit 66.92% / $0.004621 / 100%`) vs `naive-truncate` (`18,224 tok / hit 5.62% / $0.005040 / 0%`) vs `cache-stable` (`6,182 tok / hit 78.68% / $0.000603 / 100%`)；结果存档于 `benchmarks/results/v02-compaction-report.md`。
  4. **G2-B4（Could，compaction 统计口径）**：接受并改为报告 `min/med/max`。
  5. **回归验证**：`PYTHONPATH=src:. pytest -v` → **22 passed in 0.91s**，未动 `storage/`。

- **G3（v0.3 Resume + Idempotency）交付与实测证据（commit `caf8c69`，分支 `feat/v0.3-resume-idempotency`）**：
  1. **回应 G2 剩余 Should（summary 行数上限）**：接受并落地。`CacheStableStrategy` 增加 `max_summary_lines=60` 头尾保留 + 中间合并策略，新增单测 `test_summary_lines_capped_on_long_runs` 验证超长任务摘要有界且保留最早锚点与最新步骤。
  2. **SQLite 单库持久化与事务边界**：实现 `src/mini_harness/storage/sqlite_store.py`（WAL + `synchronous=FULL` + `foreign_keys=ON`，6 张表完全对齐 `02-state-model.md`，TX-1..TX-7 均走 `BEGIN IMMEDIATE`，非法状态转移抛 `InvalidStateTransitionError`）。
  3. **工具契约与幂等探测**：为 `write_file` / `edit_file` 绑定内容 SHA-256 探测函数；`bash` 超时显式抛 `TimeoutError` 并转 `unknown` + `waiting_human`，绝不自动重放；CLI `run --db` / `resume` / `resolve` / `stats --db` 全部替换 v0.1 占位并接通 SQLite。
  4. **验证证据**：
     - 全量单测：`PYTHONPATH=src:. pytest -v` → **36 passed in 1.13s**。
     - F1–F9 故障注入矩阵（`benchmarks/bench_v03_fault_matrix.py`，报告存 `benchmarks/results/v03-fault-matrix-report.md`）：**11/11 PASS（100%）**，`dup_side_effects=0`，`unsafe_auto_replays=0`，`lost_results=0`，`avg_resume_ms=1.71ms`，全部用例 `PRAGMA integrity_check=ok`。
  5. **严格守界**：未实现 v0.4 并发限流与 429 退避。

- **G4（v0.4 Concurrency + Backoff + Backpressure）交付与实测证据（分支 `feat/v0.4-concurrency-backoff`，commit message `feat(v0.4): concurrency and backoff  gate: G4`）**：
  1. **并发上限（结构性，而非软检查）**：新增 `src/mini_harness/tools/background.py` 的 `BackgroundTaskManager`——固定 `max_concurrency` 个 worker 线程 + 有界 `queue.Queue(maxsize=max_pending)`；`submit` 满队列时按 `block`/`submit_timeout_s` 阻塞或抛 `BackpressureError`（背压）。benchmark 实测 20 个后台命令 / `max_concurrency=4`：manager 峰值活跃 **4**，子进程独立 START/END 日志重算峰值 **4**（均 `<=4`），20/20 成功。
  2. **进程组取消无残留**：每条命令 `start_new_session=True` 启动独立进程组，`cancel`/超时对整组 SIGTERM→SIGKILL 并 `wait()` 回收；排队任务取消后不再启动。benchmark 实测 4 个 `sleep 60` 取消后残留进程组 **0**、active worker **0**、取消延迟 0.005s；单测断言 `killpg(pgid, 0)` 全部 ESRCH。
  3. **工具契约**：`bash_background` 声明 `side_effect="unsafe"`、`max_retries=0`、`supports_idempotency_key=False`（单测直接断言），崩溃/超时沿用 `unknown → waiting_human` 且**不自动重放**；`bash_collect`（idempotent）、`bash_cancel`（unsafe, max_retries=0）配套。后台工具仅在显式传入 manager 时注册，未传入时旧工具 schema 不变。
  4. **429/529 退避**：新增 `src/mini_harness/loop/retry.py` 的 `RetryPolicy` + `RetryingLLMClient`——指数退避 `min(max_delay, base*2^i)` + 默认 50% jitter，`max_retries` 为硬上界，`sleep`/`clock`/RNG 可注入；仅 429/529（以及无 status_code 时按类名回退的 `RateLimitError` / `OverloadedError` / `ServiceUnavailableError`，与 `docs/08` §2.3 一致）可重试，其它错误立即抛出。benchmark 实测 `max_retries=5` 的 429/529 always-fail：provider calls **6**、retries **5**、最终干净失败（`exhausted=True`），sleep 序列落在 jitter 区间且不超 cap；529 失败 2 次后成功恢复。
  5. **配置**：CLI `run`/`resume` 新增 `--max-concurrency`、`--max-pending`、`--llm-max-retries`、`--llm-base-delay`、`--llm-max-delay`、`--llm-jitter-ratio`；Mock 与真实 API 共用同一退避 wrapper。
  6. **验证证据**：`PYTHONPATH=src:. pytest -q` → **59 passed**（多次运行 2.93–3.13s；新增 17 条）；`benchmarks/bench_v04_concurrency_backoff.py` 报告存 `benchmarks/results/v04-concurrency-backoff-report.md`；**F1–F9 11/11 PASS**、`unsafe_auto_replays=0`、`avg_resume_ms≈1.5ms`；G2 综合与纯摘要 benchmark 数值与归档完全一致；未改 G3 resume 状态机、未改 `storage/`、未做 v0.5 收尾。
  7. **诚实边界**：后台任务是进程内资源，harness 自身被 SIGKILL 时 OS 层孤儿进程不在 v0.4 承诺范围；`bash_background(wait_s=0)` 的结果若无人 collect 会随进程退出丢失；退避只覆盖 429/529；详见 `docs/08` §4。

- **G5（v0.5 README + Demo + Benchmark 汇总 + Should 硬化）交付证据（分支 `feat/v0.5-benchmark-demo`）**：
  1. **README.md**：定位（LCC 启发、非原创框架）、架构、安装、`run/resume/resolve/stats`、3 个亮点、benchmark 摘要、已知边界、复现命令；明确"unsafe 工具不承诺 exactly-once / SIGKILL 孤儿进程 / 只重试 429-529 类错误 / Mock 与真实 API 边界 / 单机 SQLite"。
  2. **一键 demo `scripts/demo.py`**：确定性 Mock、无网络、无 API key，约 1 秒、4/4 PASS：
     - Section 1 复用归档 G2 36 轮三组对照（token/成本/cache hit/成功率/broken pairs）；
     - Section 2 在 F5（tool 已执行、TX-6 未落库）注入崩溃，重启 resume，实测 `write_file` **执行 1 次**、`executing → succeeded`、`final_text=RESUME_DEMO_OK`；
     - Section 3a `max_concurrency=3` 结构化并发上限（manager 计数与子进程日志双口径峰值均 3）、9/9 成功；
     - Section 3b `max_retries=4` always-fail 429：provider calls=5、retries=4、jitter 带宽内、干净失败；
     - 可选 `--real-smoke` 真实 API 单轮 smoke（缺凭据时 SKIP，不影响确定性 demo）。
  3. **`docs/10-benchmark-report.md`**：汇总 v0.2 / v0.3 / v0.4 的方法、归档数字、v0.5 复跑证据、复现命令与诚实边界；数字均来自 `benchmarks/results/` 归档或本轮实跑，未估算、未伪造。
  4. **G4 Should 处理**：
     - **S1（已修）**：`BackgroundTaskManager.submit/shutdown` 增加 in-flight submit 计数 + lifecycle condition，shutdown 等待已通过 `_closed` 检查的 submit 完成入队后再 drain；新增确定性竞态回归测试。**旧提交对照**：同一测试在 v0.4 HEAD（`20da0cb`）代码树上稳定 `FAIL`（`task stranded in 'pending'`），当前树 `PASS`——证明测试真实覆盖该竞态而非"测试绿但漏洞仍在"。
     - **S2（已修文案）**：`docs/00` §10.1 与 `docs/08` §2.3 统一为"429/529 + 无 status 时 RateLimit/Overloaded/ServiceUnavailable 类名回退"。
     - **S3（已修）**：`bash_cancel` 在 bounded 时间内 `collect` 到终态后返回 `status=<final> cancel_requested=<bool>`，不再返回瞬时 `running`；新增单测。
     - **S4（已修）**：背压拒绝的终态任务也会投递到完成通知队列，`wait_for_any` 可见；新增单测。
     - **S5（已修）**：`_tasks` 与 `_completions` 受 `max_retained_tasks`（默认 10,000）约束，只淘汰最旧终态项；新增 `drain_completions()` 与 `stats()` 保留窗口指标；新增上限单测。
     - **S6（部分补齐 / 书面接受）**：G4 的 S6 是“测试覆盖缺口”；v0.5 只补了 `shutdown` 后 `submit`、`bash_cancel` 终态输出 2 项 pytest；其余 4 项（超时残留、重复/终态 cancel、`bash_background`+SQLite 崩溃不重放、旧 schema 逐字节）由 G4 独立探针覆盖，未纳入 pytest，作为已知测试缺口接受。
     - **S7（已修）**：benchmark A 与单测均硬断言 `peak == max_concurrency`（manager + 子进程日志双口径），串行回归会 FAIL。
     - **S8（已修文档）**：`docs/08` §1.7 明确区分"工具调用级崩溃/超时（`unknown → waiting_human`）"与"后台任务自身 timeout（任务 `failed`，工具调用本身成功）"。
     - **C1（已修）**：CLI `--max-concurrency/--max-pending/--llm-max-retries/--llm-base-delay/--llm-max-delay/--llm-jitter-ratio` 增加 argparse 校验，非法值 exit 2；新增测试。
     - **C2/C4（书面接受，写入 README §9 第 7/10 项）**：墙钟仅 N/A 参考、`ToolSpec.timeout_s` 未被执行层使用。
     - **C5（书面接受，写入 README §9 第 11 项）**：后台工具 schema description 非执行正确性问题；未注入 manager 时旧 schema 不变。
  5. **回归证据**：仓库外旧树对照（`git archive 20da0cb` + 本轮 `tests/test_v05_hardening.py`）→ **6 failed / 1 passed**，S1/S3/S4/S5/C1 的回归测试在旧代码上确实失败，当前树全绿；`PYTHONPATH=src:. pytest -q` → **66 passed**（G4 时 59，新增 7 条 v0.5 hardening 回归）；`scripts/demo.py` → 4/4 PASS；`bench_v02_compaction`（48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / broken 0）、`bench_v02_summary_compaction`（100,918 tok / prefix 100% / hit 79.52% / cost 0.008401 / compactions 5/5/5）、`bench_v03_fault_matrix`（11/11、unsafe replay 0、avg_resume_ms≈1.61、integrity ok）、`bench_v04_concurrency_backoff`（Overall PASS，peak 4==cap、residue 0、calls=6/retries=5）均与归档一致。
  6. **未越界**：未改 G3 resume 状态机与 `storage/` 契约；v0.4 改动仅限 S1/S3/S4/S5 必需与 S6 部分测试补齐的 lifecycle/通知/保留/取消语义与 benchmark 硬断言；未新增计划外功能；**不自行宣布 G5 PASS**，交独立 G5 supervisor 审阅。


- **G6（v0.6 真实崩溃证据 + 对标定位 + 工程门面）交付证据（分支 `feat/v0.6-credibility`）**：
  1. **P0-1 真实进程级崩溃**：新增 `benchmarks/v06_crash_worker.py`、`benchmarks/bench_v06_real_sigkill.py`、`tests/test_v06_real_sigkill.py`、`docs/16-v0.6-real-crash-evidence.md`、`benchmarks/results/v06-real-sigkill-report.md`。3 场景（F5-real / F4c-real / F6-real）× 5 次 = **15 次真实 `SIGKILL`**：父进程 `waitpid rc=-9` 15/15、新 OS 进程 `cli resume` pid 均不同 15/15、`dup_side_effects=0`、`unsafe_auto_replays=0`、`lost_results=0`、`integrity_ok=15/15`、`orphan_processes=0`、`retries=0`；连跑 3 次均 15/15。暂停点只在 worker 的测试子类中实现，`src/` 恢复状态机零行为改动；与 in-process F1–F9 的关系在 `docs/16` §5 写明（互补，不替代、不混报）。
  2. **P0-2 对标与定位**：新增 `docs/15-comparison.md`（Temporal / DBOS / LangGraph 各 ≥2 条官方 URL，访问日期 2026-12-08；9 个对比维度；12 条面试问答；明确"不是新范式、不宣称更好、生产用成熟方案"）；README 仅新增 8–15 行短节并链接该文档；未出现"首个/独创/novel/全面超越/优于 Temporal/优于 DBOS"等过度承诺表述（grep 0 命中）。
  3. **P0-3 工程门面**：新增 `.github/workflows/ci.yml`（Python 3.11/3.12：pytest、demo、4 个既有 benchmark、v0.6 real-kill、`python -m build` + `twine check` + 干净 venv 安装 wheel 与 CLI smoke）；`pyproject.toml` / `src/mini_harness/__init__.py` / CLI `--version` / README 状态统一为 **0.6.0**；新增 `CHANGELOG.md`；`.gitignore` 补 `dist/`、`build/`、`*.egg-info/`。本地实测：`python -m build` 成功、`twine check` PASSED、全新 venv 安装 wheel 后 `mini-harness --version`=0.6.0、`stats --mock-demo` exit 0、`run --mock` exit 0。**按任务要求未提交 LICENSE**（用户后续决定不添加 LICENSE，默认保留所有权利），未打 tag/建 GitHub Release，均留给 G6 审阅后由 Lead 收尾。**远端 GitHub Actions 实测**：run `48067500490`（commit `92c89bc`）的 `test (py3.11)` 与 `test (py3.12)` 两个 job 均 **success**（<https://github.com/fliu0068-cmyk/mini-harness/actions/runs/48067500490>，2026-12-08）；本地无 Python 3.11，故 3.11 证据以远端 CI 为准。
  4. **回归证据**：`PYTHONPATH=src:. pytest -q` → **67 passed**（66 + 1 条真实 SIGKILL 回归）；`scripts/demo.py` → 4/4 PASS；`bench_v02_compaction`（48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / broken 0）、`bench_v02_summary_compaction`（100,918 tok / prefix 100% / hit 79.52% / cost 0.008401 / compactions 5/5/5）、`bench_v03_fault_matrix`（11/11、unsafe replay 0、avg_resume≈1.6ms、integrity ok）、`bench_v04_concurrency_backoff`（Overall PASS）均与归档一致。
  5. **条件项 / 未做**：真实 API benchmark（B）因本机无凭据、无 `.env`，保持 P1 条件项，未做、未写假数据；多进程 SQLite 写边界（F）、文档索引瘦身（E）、LICENSE、PyPI、tag/Release 均未纳入本次提交，留给 Lead/用户决策。
  6. **未越界**：未改 G3 resume 状态机 / `storage/` 事务契约 / v0.4 并发退避核心；`src/` 仅改版本号与 CLI `--version`；未新增计划外功能；**不自行宣布 G6 PASS**，交独立 G6 supervisor 审阅。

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
