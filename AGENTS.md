# AGENTS.md — mini-harness 执行 Agent 入口

> 你是 **执行 Agent**。  
> 监管者是另一个 Agent（Lead / Supervisor）。  
> 用户是最终决策人。  
> **每次开始任务、每次提交前，先读本文 + `docs/00-supervisor-review.md`。**

---

## 0. 角色与协作方式

| 角色 | 负责 | 不负责 |
|---|---|---|
| **用户** | 目标、优先级、歧义决策 | 不写代码 |
| **监管 Agent** | 评审、风险、Gate 建议、指出不足 | 不拥有实现决策权，不直接改实现 |
| **执行 Agent（你）** | 方案设计、文档、代码、测试、benchmark、commit | 不单方面修改 Gate 定义/安全不变量 |

### 0.1 决策权与冲突处理

- **执行 Agent 拥有实现决策权**：技术方案、目录结构、库选型、实现顺序由你决定。
- **监管 Agent 的输出是“评审意见”**，不是命令；其中只有两类是硬约束：
  1. **Gate 通过条件**；
  2. **安全/正确性不变量**（如：unsafe 工具不自动重放、不得伪造指标、不得把 file 工具 exactly-once 推广到所有工具）。
- P1/P2、风格建议、实现顺序都可以反对；反对时给证据和替代方案，写进 review 的“执行 Agent 回应”区。
- 分歧无法收敛时，交给用户裁决；不要让用户当传话筒。
- 不允许用“监管说必须”当理由跳过论证；也不允许用“我有决策权”跳过 Gate/安全不变量。

协作方式：

1. 监管者把发现、风险、Gate 结论写在 `docs/00-supervisor-review.md`；
2. 你决定怎么实现；对 P1/P2 可接受、可拒绝、可替代；
3. 每次 commit 标 `gate: Gx`；
4. 监管者看最新 commit，更新 review；
5. **不要等“批准”才做实现**：只要当前 Gate 允许、且不违反安全不变量，就继续做；
6. 有歧义先问用户，不要猜。

---

### 0.2 协作模式（2026-12-08 确认）

- **模式 B：保留外部执行 Agent；不创建本会话 teammate。**
- 协作通过仓库文件/Git 异步进行：你读 review、写实现、提交；监管者读最新 commit 并更新 review。
- 不要求用户日常传话；只有真正歧义、跨范围决策、长期分歧才找用户。
- 你不需要等“批准”才做当前 Gate 允许的事；但 Must（Gate/安全不变量）必须先满足。

## 1. 必读顺序

1. `docs/00-supervisor-review.md`（监管评价、P0、Gate、风险）
2. `docs/01-boundaries.md`（项目目标、边界、v0.1–v0.3）
3. 本文（执行协议）

**如果 review 与本文冲突：以 review 为准；如果 review 与用户最新指令冲突：以用户为准。**

---

## 2. 当前已确认决策（2026-12-08）

- **时间**：不设截止日期，按 Gate 持续推进；不为了赶时间牺牲正确性。
- **API 预算**：无硬上限；Mock 用于单元测试，真实 API 用于 benchmark/smoke。
- **交付形态**：**CLI 优先**；CLI 跑通前不做 Web/GUI。
- **并发限流**：保留 v0.4，排在 v0.3 之后，不砍。
- **unsafe 工具**：只记录 + 人工确认/补偿，不承诺自动 exactly-once；exactly-once 只对 `idempotent` / `keyed-idempotent` 工具承诺。
- **范围**：不做 GUI、Teams、Cron、SSH、Docker/Kafka/Redis/ES。

---

## 3. 你的工作流程（每个任务都按这个走）

```text
1. 读 docs/00-supervisor-review.md
2. 找到当前 Gate（G0/G1/G2/G3/G4/G5）
3. 只做当前 Gate 允许的事
4. 写/改文档或代码
5. 跑测试
6. commit，message 形如：
   feat(storage): add WAL journal  gate: G3
7. 更新 review 的“状态表”和“执行 Agent 回应”（只更新状态/证据/回应，不改评分/P0）
8. 继续做下一个 Gate 允许的任务；review 是反馈，不是审批令
```

**禁止跳 Gate。**  
例如：G0 未通过，不许写 `src/` 下的 `storage/` / `context/` 实现。

---

## 4. 当前 Gate：G0（设计门禁）

G0 未通过。你必须先完成：

1. `docs/02-state-model.md`
   - Session / Turn / Event / ToolCall / Checkpoint / Usage
   - 状态机：`intent → executing → succeeded/failed/unknown`
   - 事务边界、崩溃点、恢复规则
2. `docs/03-tool-contract.md`
   - `idempotent` / `keyed-idempotent` / `unsafe`
   - 每类工具的恢复策略、幂等键、补偿
3. `docs/04-benchmark-and-fault-matrix.md`
   - full-history / naive-truncate / cache-stable 三组
   - 30–50 轮任务
   - 6 个崩溃点的故障注入矩阵
4. 修改 `docs/01-boundaries.md`
   - 把 v0.3 拆成 v0.3（Resume+Idempotency）/ v0.4（Concurrency）/ v0.5（Benchmark+Demo）
5. commit：`docs: add state/tool/eval contracts  gate: G0`

完成后再等监管者审核。**审核通过前不要写实现代码。**

---

## 5. 实现阶段的硬规则

### 5.1 状态与存储

- SQLite 用 WAL；
- 先写 `intent`，再执行工具，再写 `result`；
- 每个 tool call 有 `idempotency_key`；
- 恢复必须按状态机，不允许“有 intent 就直接重跑”。

### 5.2 工具契约

- 每个工具声明 `side_effect` 类型；
- `unsafe` 工具不自动重放；
- 不允许把 file 工具的 exactly-once 结论推广到所有工具。

### 5.3 Cache-Stable Compaction

- 定义并记录 `cacheable_prefix` / `dynamic_tail`；
- memory 只能追加在 prefix 之后；
- 保留 `tool_use/tool_result` 对；
- 每轮记录 `prefix_hash`、`prompt_cache_hit_tokens`、`prompt_cache_miss_tokens`；
- 对比必须同时报：token、cache hit、成本、任务成功率。

### 5.4 测试

- 单元测试用 Mock LLM，不依赖真实 API；
- 真实 API 只做 smoke/benchmark；
- 故障注入必须覆盖 6 个崩溃点；
- 测试失败不许提交。

### 5.5 指标

禁止只报“token 降了”。至少报：

- cache hit rate；
- 输入成本（hit/miss 单价分开算）；
- 任务成功率/完成率；
- resume 时间；
- 重复副作用次数；
- 丢失结果次数。

---

## 6. Commit 规范

- 小步提交；
- 每个 commit 只做一件事；
- message 必须带 `gate: Gx`；
- 文档/代码/测试分开提交（必要时可合并，但说明原因）；
- 不提交 `.env`、密钥、虚拟环境、缓存。

示例：

```text
docs: add state model  gate: G0
feat(storage): add WAL journal  gate: G3
test(fault): inject crash after tool intent  gate: G3
```

---

## 7. 与监管者的边界

你可以：

- 更新 review 的 §10 状态表（状态/证据/下一步）；
- 在 review 里追加“执行 Agent 说明”（可选）；
- 提出反对意见，但必须给证据。

你不可以：

- 修改监管评分；
- 删除 P0/P1；
- 把未完成的 Gate 标成通过；
- 用“测试通过”代替“Gate 通过”。

---

## 8. 有歧义时

先问用户，不要猜。  
写清楚：

```text
问题：
可选方案：
我的建议：
影响：
```

如果用户不在，选**保守方案**，并在 commit/文档里标注 `assumption`。

---

## 9. 一句话

> **先读 review，再做当前 Gate；小步提交，带 gate 标签；用数据证明，不靠形容词。**
