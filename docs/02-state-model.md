# 02 · 状态模型、事务边界与缓存前缀契约

> 对应门禁：G0（解决 P0-1、P0-3，覆盖 P1-2/P1-3/P1-4，已按审阅意见修正 C1/C2/C3/C5）  
> 最后更新：2026-12-08

---

## 1. 存储选型决策（P1-2）

- **唯一事实源**：**SQLite 单库（`PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON;`）**。
- **不双写 JSONL**：事件流直接存 SQLite 的 `events` 表（append-only），避免 JSONL 与 SQLite 双写不一致。需要人工阅读或外部调试时，通过 CLI 导出 JSONL 视图。
- **大输出外置**：超过阈值的 `tool_result` 正文写本地 `.artifacts/{session_id}/{call_id}.txt`（先写 `.tmp` 再 `os.replace` 原子落盘），SQLite `tool_calls` 表中同步保存 `artifact_path`、`artifact_bytes`、`artifact_sha256` 及 `result_text` 截断预览。

---

## 2. 核心实体与表结构（ER 契约）

### 2.1 `sessions`（会话）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `session_id` | TEXT | PK | UUIDv4 / ULID |
| `workdir` | TEXT | NOT NULL | 绑定工作目录绝对路径 |
| `model` | TEXT | NOT NULL | 模型标识 |
| `system_prompt_hash` | TEXT | NOT NULL | 冻结的 system prompt SHA-256 |
| `tools_schema_hash` | TEXT | NOT NULL | 冻结的 tools schema SHA-256 |
| `status` | TEXT | NOT NULL | `active` / `waiting_human` / `completed` / `failed` / `aborted` |
| `current_turn_index` | INTEGER | NOT NULL DEFAULT 0 | 最新 turn 序号 |
| `last_checkpoint_id` | TEXT | FK -> `checkpoints.checkpoint_id` (nullable) | 最近完整检查点 |
| `created_at` | TEXT | NOT NULL | ISO-8601 UTC |
| `updated_at` | TEXT | NOT NULL | ISO-8601 UTC |

### 2.2 `turns`（单轮循环）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `turn_id` | TEXT | PK | UUID |
| `session_id` | TEXT | NOT NULL, FK -> `sessions.session_id` | 所属会话 |
| `turn_index` | INTEGER | NOT NULL, UNIQUE(`session_id`, `turn_index`) | 从 1 递增 |
| `status` | TEXT | NOT NULL | `pending` / `llm_calling` / `tool_phase` / `waiting_human` / `completed` / `failed` |
| `core_prefix_hash` | TEXT | NULLABLE | 本轮冻结核心前缀（`system + tools + pinned`）SHA-256 |
| `full_prefix_hash` | TEXT | NULLABLE | 本轮完整 `cacheable_prefix`（含 `stable_history`）SHA-256，仅用于调试/报表 |
| `llm_request_id` | TEXT | NULLABLE | 服务端返回的 request id（便于排障） |
| `stop_reason` | TEXT | NULLABLE | `end_turn` / `tool_use` / `max_tokens` / `error` |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `updated_at` | TEXT | NOT NULL | 更新时间 |

### 2.3 `events`（Append-only 不可变事件日志）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `event_id` | TEXT | PK | UUID |
| `session_id` | TEXT | NOT NULL, FK -> `sessions.session_id` | 所属会话 |
| `turn_id` | TEXT | NULLABLE, FK -> `turns.turn_id` | 所属轮次 |
| `seq` | INTEGER | NOT NULL, UNIQUE(`session_id`, `seq`) | 会话内严格单调递增序号 |
| `event_type` | TEXT | NOT NULL | `user_input` / `llm_response` / `tool_intent` / `tool_blocked` / `tool_result` / `compaction` / `checkpoint_saved` / `human_decision` / `error` |
| `payload_json` | TEXT | NOT NULL | 规范化 JSON 负载 |
| `created_at` | TEXT | NOT NULL | 事件时间 |

> 约束：`events` 表禁止 `UPDATE` / `DELETE`；所有状态推进均通过追加新事件体现。

### 2.4 `tool_calls`（工具调用与幂等账本）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `call_id` | TEXT | PK | UUID |
| `session_id` | TEXT | NOT NULL, FK -> `sessions.session_id` | 所属会话 |
| `turn_id` | TEXT | NOT NULL, FK -> `turns.turn_id` | 所属轮次 |
| `tool_use_id` | TEXT | NOT NULL, UNIQUE(`session_id`, `tool_use_id`) | LLM 返回的 `tool_use.id` |
| `tool_name` | TEXT | NOT NULL | 工具名 |
| `side_effect` | TEXT | NOT NULL | `idempotent` / `keyed-idempotent` / `unsafe` |
| `idempotency_key` | TEXT | NOT NULL, UNIQUE(`session_id`, `idempotency_key`) | 幂等键（生成规则见 `03-tool-contract.md`） |
| `args_json` | TEXT | NOT NULL | 规范化参数 JSON（`sort_keys=True`） |
| `status` | TEXT | NOT NULL | `intent` / `waiting_human` / `blocked_by_hook` / `executing` / `succeeded` / `failed` / `unknown` |
| `permission_decision` | TEXT | NULLABLE | `allow` / `deny_policy` / `deny_user` / `pending_human` |
| `result_text` | TEXT | NULLABLE | 写回上下文的结果文本（或外置指针） |
| `artifact_path` | TEXT | NULLABLE | 大输出外置路径 |
| `artifact_bytes` | INTEGER | NULLABLE | 大输出原始字节数（C2） |
| `artifact_sha256` | TEXT | NULLABLE | 大输出原始内容 SHA-256（C2） |
| `error_text` | TEXT | NULLABLE | 错误详情 |
| `attempt_count` | INTEGER | NOT NULL DEFAULT 0 | 执行次数 |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `updated_at` | TEXT | NOT NULL | 更新时间 |

### 2.5 `checkpoints`（可恢复快照）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `checkpoint_id` | TEXT | PK | UUID |
| `session_id` | TEXT | NOT NULL, FK -> `sessions.session_id` | 所属会话 |
| `turn_id` | TEXT | NOT NULL, FK -> `turns.turn_id` | 对应的轮次 |
| `event_seq` | INTEGER | NOT NULL | 覆盖到的最大 `events.seq` |
| `messages_json` | TEXT | NOT NULL | 当前已组装、保证 `tool_use/tool_result` 完整配对的消息列表 |
| `core_prefix_hash` | TEXT | NOT NULL | 当前冻结核心前缀（`system + tools + pinned`）SHA-256 |
| `full_prefix_hash` | TEXT | NOT NULL | 当前完整 `cacheable_prefix` SHA-256 |
| `compaction_state_json` | TEXT | NOT NULL | 外置产物映射、摘要水位线、pinned 索引 |
| `created_at` | TEXT | NOT NULL | 落盘时间 |

### 2.6 `usages`（成本与缓存指标）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `usage_id` | TEXT | PK | UUID |
| `session_id` | TEXT | NOT NULL, FK -> `sessions.session_id` | 所属会话 |
| `turn_id` | TEXT | NOT NULL, FK -> `turns.turn_id` | 所属轮次 |
| `provider` | TEXT | NOT NULL | `deepseek` / `anthropic` / `mock` |
| `model` | TEXT | NOT NULL | 模型名 |
| `core_prefix_hash` | TEXT | NOT NULL | 本轮核心前缀（`system + tools + pinned`）哈希（C1） |
| `full_prefix_hash` | TEXT | NOT NULL | 本轮完整 `cacheable_prefix` 哈希（允许 append 增长，C1） |
| `core_prefix_changed` | INTEGER | NOT NULL | `0`（与上轮核心前缀一致）/ `1`（核心前缀发生变化，C1） |
| `full_prefix_changed` | INTEGER | NOT NULL | `0`（与上轮完整前缀一致）/ `1`（追加或压缩导致变化，仅调试/报表，C1） |
| `input_tokens` | INTEGER | NOT NULL | 总输入 token |
| `output_tokens` | INTEGER | NOT NULL | 总输出 token |
| `prompt_cache_hit_tokens` | INTEGER | NULLABLE | 服务端返回的缓存命中 token（不可得时为 NULL） |
| `prompt_cache_miss_tokens` | INTEGER | NULLABLE | 服务端返回的缓存未命中 token（不可得时为 NULL） |
| `estimated_cost_usd` | REAL | NOT NULL | 按 hit/miss 分别计价的估算成本 |
| `latency_ms` | INTEGER | NOT NULL | 本次 LLM 调用耗时 |
| `created_at` | TEXT | NOT NULL | 记录时间 |

---

## 3. 状态机定义

### 3.1 `ToolCall` 状态机（含 C3 超时与 C5 `waiting_human`）

```text
               ┌──(PreToolUse 策略/用户直接拒绝)──► blocked_by_hook (终态，恢复时绝不重试)
               │
               ├──(PreToolUse 需人工确认)─────────► waiting_human ──┬──(人工拒绝)──► blocked_by_hook
               │     (permission_decision=pending_human)            └──(人工允许)──► executing
intent ────────┤
               └──(PreToolUse 放行，开始执行)─────► executing ──┬──(正常返回)──────────────────────────────────► succeeded (终态)
                                                                ├──(明确失败无副作用 / idempotent 重试耗尽)───► failed (终态)
                                                                └──(进程崩溃 / keyed-idempotent 或 unsafe 超时)► unknown (需恢复判定)
```

合法转移约束（代码层强制校验，非法转移抛 `InvalidStateTransitionError`）：
- `intent → blocked_by_hook | waiting_human | executing`
- `waiting_human → blocked_by_hook | executing | intent | succeeded | failed`（由 `resolve` 人工决议触发；`intent` 仅表示人工批准重试）
- `executing → succeeded | failed | unknown`（`keyed-idempotent` 与 `unsafe` 超时必须转 `unknown`，禁止直接标 `failed`）
- `unknown → succeeded | failed | executing | intent`：
  - `succeeded/failed`：通过幂等探测或人工 `resolve` 确认/补偿后推进；
  - `executing`：仅当幂等探测判定 `not_applied`、确认真实副作用未发生时，允许重新执行一次；
  - `intent`：仅人工 `resolve --retry` 明确批准后重置，等待 resume 执行；
- `blocked_by_hook`、`succeeded`、`failed` 为终态，禁止再次进入 `executing`。

### 3.2 `Turn` 状态机

```text
pending ──► llm_calling ──┬──(无 tool_use，Stop 放行)──► completed
                          ├──(LLM 不可恢复失败)────────► failed
                          └──(含 tool_use)────────────► tool_phase ──┬──(全部工具终态 + checkpoint 落盘)──► completed
                                                                     └──(含 waiting_human 或 unsafe unknown)► waiting_human
```

---

## 4. 事务边界（SQLite `BEGIN IMMEDIATE`）

所有多表写入均使用 `BEGIN IMMEDIATE` 事务，避免 WAL 模式下读事务升级写事务时触发 `SQLITE_BUSY`：

| 事务编号 | 触发点 | 同事务内写入的表 | 目的 |
| :--- | :--- | :--- | :--- |
| **TX-1** | 接收用户输入 | `events(user_input)` + `turns(pending)` + `sessions.updated_at` | 保证用户输入不丢失 |
| **TX-2** | 发起 LLM 调用前 | `turns(status=llm_calling, core_prefix_hash, full_prefix_hash)` | 标记调用开始与双前缀哈希 |
| **TX-3** | 收到 LLM 响应后 | `events(llm_response)` + `usages` + 批量 `tool_calls(status=intent)` + `events(tool_intent)` + `turns(status=tool_phase 或 completed)` | **原子落盘模型响应与全部工具意图**，保证不会丢响应或只写一半意图 |
| **TX-4** | PreToolUse 拦截拒绝或挂起 | `tool_calls(status=blocked_by_hook 或 waiting_human, permission_decision, result_text)` + `events(tool_blocked)` | **权限决策持久化**（P1-3/P1-4/C5），拒绝后恢复绝不偷偷重试，待确认时挂起等待人工决议 |
| **TX-5** | 工具开始执行前 | `tool_calls(status=executing, attempt_count+1)` | 崩溃时能区分“未开始（`intent`）”还是“执行中（`executing`）” |
| **TX-6** | 工具执行结束后 | `tool_calls(status=succeeded/failed/unknown, result_text, artifact_path, artifact_bytes, artifact_sha256)` + `events(tool_result)` | 原子落盘结果与大输出元数据（C2）；PostToolUse 失败只记 `events(error)`，**绝不覆盖已成功的 `tool_calls.status=succeeded`**（P1-3） |
| **TX-7** | 本轮工具全结束写 Checkpoint | `checkpoints` + `events(checkpoint_saved)` + `turns(status=completed)` + `sessions(last_checkpoint_id)` | 检查点写入中崩溃时整个事务回滚，状态退回上一个完整状态 |

---

## 5. 崩溃点与精确恢复规则（对应 P0-4 故障矩阵）

启动 `resume(session_id)` 时，先读最近一次 `Checkpoint`，再回放 `event_seq` 之后的 `events` 与当前未完成 `Turn` 下的 `tool_calls`，按以下规则恢复：

| # | 崩溃点 | 重启后数据库状态 | 恢复规则 | 边界/诚实说明 |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **LLM 请求前** | `turn.status = pending` 或 `llm_calling`（无 `llm_response` 事件） | 直接重试 LLM 请求，无任何工具副作用。 | 无副作用。 |
| **2** | **LLM 返回后、TX-3 落库前** | `turn.status = llm_calling`，`events` 中无 `llm_response` | 视为未收到响应，重新发起同一轮 LLM 请求。 | **诚实边界**：客户端在 TX-3 落库前强杀，服务端已完成的那一次推理费用无法撤回；恢复后不会丢流程，也不会触发任何未落库的工具调用。若响应已过 TX-3 落库，则直接读取落库结果，绝不重复调 LLM。 |
| **3** | **tool `intent` 后、执行前** | `tool_call.status = intent`，`attempt_count = 0` | 确认工具尚未执行；按正常流程过 `PreToolUse` → TX-5 推进为 `executing` → 执行。 | **禁止无脑重跑**：若该 `idempotency_key` 在本会话中已有终态记录，直接复用结果。 |
| **4** | **tool 执行中** | `tool_call.status = executing` | 先推进为 `unknown`，再按 `03-tool-contract.md` 分三类处理：<br>- `idempotent`：安全重放；<br>- `keyed-idempotent`：按幂等键探测目标状态（如核对文件哈希/查询结果），已生效则补记 `succeeded`，未生效则重放；<br>- `unsafe`：保持 `unknown`，置 `turn/session = waiting_human`，挂起等人工 `resolve`。 | `unsafe` 工具绝不自动重放。 |
| **5** | **tool 执行后、TX-6 落库前** | `tool_call.status = executing`（实际已执行完成，但进程在 TX-6 提交前崩溃） | 与崩溃点 4 在磁盘表现一致，统一进入 `unknown` 探测流：对 `keyed-idempotent` 通过幂等账本/目标状态校验判断是否已生效（避免重复副作用），对 `unsafe` 挂起人工确认。 | 对 `write_file`/`edit_file` 通过内容哈希探测可精确识别“已写完未落库”，实现 0 重复副作用。 |
| **6** | **checkpoint 写入中** | TX-7 未提交，SQLite WAL 自动回滚 | `sessions.last_checkpoint_id` 仍指向上一个有效检查点；`resume` 从旧检查点 + `events`/`tool_calls` 完整重建当前轮结果并重新执行 TX-7。 | 事务原子性保证不会出现半截 Checkpoint。 |

**权限结果参与恢复（P1-4 / C5）**：
- `status = blocked_by_hook`：恢复时直接把已落库的拒绝文本作为 `tool_result` 拼回消息，绝不重新弹窗或偷偷重试。
- `status = waiting_human`：恢复时继续保持挂起（退出码 `3`），等待用户通过 `mini-harness resolve` 做出决议。

---

## 6. 缓存前缀边界契约（P0-3 / C1 修正）

每轮构造发往 LLM 的请求时，消息序列严格划分为三层（区分真正不可变的 `core_prefix` 与允许末尾 append 增长的 `cacheable_prefix`）：

```text
[ core_prefix ]       =  system_prompt (冻结)
                       + tools_schema (冻结、按 name 排序)
                       + pinned_messages (初始用户目标、显式约束)

[ cacheable_prefix ]  =  core_prefix
                       + stable_history (已固化的历史对话与摘要节点，仅允许在末尾 append，追加不破坏旧前缀缓存)

[ dynamic_tail ]      =  最新 user 消息
                       + 最近 N 条未折叠的 tool_use / tool_result 对
                       + memory 临时注入（只允许追加在 cacheable_prefix 之后、末尾之前，绝不插到前缀中间）
```

### 6.1 不可变与压缩规则

1. **绝不修改 `core_prefix`**：会话建立后，`system_prompt`、`tools_schema`（顺序固定）与 `pinned_messages` 禁止改动；禁止把实时时间戳或每轮变化的记忆塞进 `system_prompt` 或历史消息中间。
2. **绝不拆散的结构**：
   - `assistant(tool_use)` 与紧随其后的 `user(tool_result)` 必须成对保留或成对折叠；
   - `blocked_by_hook` 的权限拒绝结果不得被静默删除（防止模型遗忘拒绝并再次尝试）。
3. **可外置内容**：单条超过阈值（默认 4,000 字符）的 `tool_result` 写入 `.artifacts/`，在 `tool_calls` 中记录 `artifact_path / artifact_bytes / artifact_sha256`，上下文中保留标准指针（格式见 `03-tool-contract.md` §6.1）。
4. **可摘要内容**：仅当估算 token 超过软阈值时，对 `stable_history` 中早于最近 `K` 轮（默认 `K=3`）的旧轮次做阶段性结构化摘要；摘要动作记录为 `compaction` 事件（此时 `full_prefix_hash` 发生计划内变更，但 `core_prefix_hash` 保持不变）。
5. **双哈希指标与降级口径（C1 / P1-7）**：
   - 每轮同时计算并落库两个哈希：
     - `core_prefix_hash = sha256(canonical_json(core_prefix))`（衡量核心前缀是否被破坏，`core_prefix_changed` 据此计算）；
     - `full_prefix_hash = sha256(canonical_json(cacheable_prefix))`（允许因 append 正常增长，仅用于调试和报表追踪）。
   - **`prefix_stable_rate`** 定义为 `core_prefix_changed == 0` 的轮次占比（而非 `full_prefix_changed`，避免 `full-history` 因正常 append 被误判为 0% 稳定）；
   - 缓存命中率（含 Mock 模拟与真实服务端）严格基于**最长公共前缀（LCP）**匹配，绝不用整段哈希相等判定；
   - 若真实 provider 不提供 `prompt_cache_hit_tokens`，数据库记 `NULL`、报表填 `N/A`，改以 `prefix_stable_rate` 与总输入成本报告，**严禁伪造缓存命中率**。
