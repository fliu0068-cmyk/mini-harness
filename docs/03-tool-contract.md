# 03 · 工具契约与幂等/恢复策略

> 对应门禁：G0（解决 P0-2，已按审阅意见补齐 C2 外置指针格式、C3 超时矩阵与 C5 权限挂起联动）  
> 最后更新：2026-12-09

---

## 1. 核心原则（反过度承诺边界）

1. **所有工具必须显式声明契约**，未注册契约的工具禁止执行。
2. **严禁把所有工具包装成“可幂等”**，也**严禁把文件工具的 exactly-once 结论推广到任意外部或 Shell 工具**。
3. **只有 `idempotent` 和 `keyed-idempotent` 两类工具承诺自动恢复下的「重复副作用 = 0」**；`unsafe` 工具在崩溃或超时导致状态不明时只记录账本并标记 `unknown`，交由人工确认或手动补偿，绝不自动重放。

---

## 2. 工具副作用三分类

| 分类 (`side_effect`) | 定义 | 典型工具 | 自动重放 | 恢复策略 |
| :--- | :--- | :--- | :--- | :--- |
| **`idempotent`** | 纯只读操作，执行 1 次与执行 N 次对外部世界状态完全无影响 | `read_file`、`glob`、`grep`、只读 HTTP GET | 允许 | 处于 `intent` 或 `unknown` 时均可安全重放 |
| **`keyed-idempotent`** | 有状态写入，但可通过幂等键或目标状态哈希确定性判断“是否已生效” | `write_file`、`edit_file`、带 `Idempotency-Key` 的外部写 API | **受控重放**（先查账本/状态，再决定是否执行） | 1. 账本已有 `succeeded` → 直接返回缓存结果；<br>2. 处于 `unknown` → 先执行状态探测（`probe`），已生效则补记 `succeeded` 不重复执行，未生效则重放 |
| **`unsafe`** | 产生不可逆或难以自动探测的外部/系统副作用 | `bash`、发邮件、支付、无幂等键的 POST/DELETE | **禁止自动重放** | 处于 `intent`（未开始）可经确认后执行；一旦进入 `executing` 后崩溃或超时转为 `unknown`，**强制挂起 `waiting_human`**，由人工确认结果或执行补偿 |

---

## 3. 统一工具契约 Schema

每个注册进 `ToolRegistry` 的工具必须提供如下元数据：

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str                                          # 唯一工具名
    description: str                                   # 给模型看的简明描述（冻结在 tools_schema 中）
    input_schema: dict                                 # JSON Schema（用于参数校验与发给 LLM）
    side_effect: Literal["idempotent", "keyed-idempotent", "unsafe"]
    supports_idempotency_key: bool                     # 元数据标记；内置 keyed 工具均绑定 probe（注册期仅校验 flag=True）
    compensatable: bool                                # 是否提供补偿处理器（如回滚备份）
    timeout_s: float                                   # 单次执行硬超时（秒）
    max_retries: int                                   # 仅针对瞬时错误（如网络/临时锁）的重试上限；unsafe 必须为 0
```

约束校验（注册期强校验，实现在 `ToolSpec.__post_init__`）：
- `side_effect == "unsafe"` 时，`max_retries` 必须为 `0`，否则注册直接报错；
- `side_effect == "keyed-idempotent"` 时，`supports_idempotency_key` 必须为 `True`；
- `timeout_s` 必须为正数。

说明：注册期**不强制**绑定 probe；`ToolRegistry.probe()` 在未注册 probe 时返回
`ProbeResult("not_applied", "no probe registered")`。内置 `write_file` / `edit_file`
都显式绑定了 probe；"keyed 必须绑定 probe"在本项目是契约约定 + 代码审查约束，不是注册期强校验。

---

## 4. 幂等键（`idempotency_key`）生成规范

```text
canonical_args   = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
idempotency_key  = sha256(f"{session_id}|{turn_id}|{tool_use_id}|{tool_name}|{canonical_args}")
```

设计要点：
- **包含 `turn_id` 与 `tool_use_id`**：
  - 同一轮、同一次 `tool_use_id` 在崩溃恢复或重试时，算出**完全相同的 `idempotency_key`**；
    恢复路径复用已存在的 `tool_calls` 行（不会重复插入），`UNIQUE(session_id, idempotency_key)` 在 DB 层兜底。
    注意：`SQLiteStore.get_tool_call_by_idempotency_key()` 是预留查询接口，主循环当前未用它做"按键查账本"；
    实际的恢复去重来自"复用 turn/call 行 + 状态机 + probe"。
  - 如果模型在**后续不同轮次**主动再次修改同一文件，会产生新的 `turn_id` 和 `tool_use_id`，不会错误命中旧轮次的结果。
- `tool_calls` 表对 `(session_id, idempotency_key)` 建 `UNIQUE` 约束，数据库层兜底防重复插入。

---

## 5. 内置工具契约清单

| 工具名 | `side_effect` | `supports_idempotency_key` | `compensatable` | `timeout_s` | `max_retries` | 崩溃点 4/5 与超时 (`unknown`) 探测与恢复细节 |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `read_file` | `idempotent` | False | False | 10s | 1 | 无副作用，直接重放 |
| `glob` | `idempotent` | False | False | 10s | 1 | 无副作用，直接重放 |
| `grep` | `idempotent` | False | False | 15s | 1 | 无副作用，直接重放 |
| `write_file` | `keyed-idempotent` | True | True（仅元数据标记；当前不自动创建 `.bak`、不执行自动补偿） | 15s | 1 | 采用“写临时文件 + `os.replace` 原子替换”；恢复探测比对目标文件当前 SHA-256 与预期写入内容 SHA-256：一致即补记 `succeeded`，不一致则重放 |
| `edit_file` | `keyed-idempotent` | True | True（仅元数据标记；当前不自动创建 `.bak`、不执行自动补偿） | 15s | 1 | 写前记录原文件哈希 `before_hash` 与预期替换后哈希 `after_hash`；恢复探测若当前文件哈希 == `after_hash` 则补记 `succeeded`（不重复替换），若 == `before_hash` 则安全重放；若都不匹配（被外部篡改）则标 `failed` 交人工 |
| `bash` | `unsafe` | False | False | 60s | 0 | 崩溃或超时后无法保证命令未产生外部/文件系统副作用，**一律标 `unknown` 并挂起 `waiting_human`**，人工核对后通过 `resolve` 决议 |
| `bash_background`（v0.4） | `unsafe` | False | False | 60s | 0 | 后台命令，进程组独立；崩溃/超时同样**一律标 `unknown` 并挂起 `waiting_human`**，绝不自动重放；提交/收集/取消见 `docs/08` §1.7 |
| `bash_collect`（v0.4） | `idempotent` | False | False | 10s | 1 | 按 `task_id` 只读查询后台任务状态/输出，可安全重放 |
| `bash_cancel`（v0.4） | `unsafe` | False | False | 10s | 0 | 终止后台任务整个进程组；保守按 `unsafe` 登记，不自动重放；重复取消幂等（终态返回 `False`） |

> 说明：v0.4 并发限流引入的后台命令执行（`bash_background`）沿用 `unsafe` 契约，不自动重放。
> 后台工具仅在调用方显式传入 `BackgroundTaskManager` 时注册（`register_builtin_tools(..., background_manager=...)`）；
> 未传入时工具集合与 v0.2/v0.3 完全一致，以保证旧 benchmark 基线不漂移。

---

## 6. 大输出外置指针契约（C2）与超时处理矩阵（C3）

### 6.1 大输出外置指针格式（C2）
当工具返回文本超过外置阈值（默认 4,000 字符）时，先原子写入 `.artifacts/{session_id}/{call_id}.txt`，同时将 `artifact_path`、`artifact_bytes`、`artifact_sha256` 写入 `tool_calls` 表，写回上下文的 `result_text` 严格采用如下指针格式：

```text
[artifact: .artifacts/<session_id>/<call_id>.txt | bytes=<N> | sha256=<hex>]
<前 500 字符预览>
```

### 6.2 超时处理矩阵（C3）

| 位置 / 工具类型 | 超时后状态转移 | 允许动作 | 禁止动作 |
| :--- | :--- | :--- | :--- |
| **`idempotent` 工具超时** | `executing → failed`（未达 `max_retries` 时可重试） | 瞬时超时允许重试（上限 `max_retries=1`），耗尽后标 `failed` 回报模型 | 无副作用风险 |
| **`keyed-idempotent` 工具超时** | `executing → unknown` | **必须转 `unknown` 并执行 `probe` 探测目标状态**：已生效补记 `succeeded`，未生效再按策略重放 | **严禁直接标 `failed` 或盲目重放** |
| **`unsafe` 工具超时** | `executing → unknown`（同时 `turn/session → waiting_human`） | 尝试终止子进程组，保留账本并挂起等待人工 `resolve` | **严禁自动重试或自动标 `failed`** |
| **`PostToolUse` 钩子超时/失败** | **不改变 `tool_calls.status`**（保持 `succeeded`） | 记录 `events(error)` 并回退安全截断文本 | **严禁把已成功的工具覆盖为 `failed` 触发重复执行** |

---

## 7. Hooks 与工具契约的联动规则（P1-3 / P1-4 / C5）

1. **`PreToolUse`（策略与权限拦截）**：
   - 在 TX-5（进入 `executing`）**之前**执行；
   - 被策略（如越界路径、黑名单命令）或用户明确拒绝时，走 TX-4 写入 `status = blocked_by_hook` 与 `permission_decision = deny_policy | deny_user`；
   - 需要人工异步确认时，走 TX-4 写入 `status = waiting_human` 与 `permission_decision = pending_human`；
   - **恢复规则**：恢复扫描到 `blocked_by_hook` 时，直接把已落库的拒绝消息作为 `tool_result` 返还给模型，绝不绕过权限重跑；扫描到 `waiting_human` 时继续挂起等待决议。
2. **`PostToolUse`（指标、脱敏与大输出外置）**：
   - 在工具执行成功之后运行；
   - 若 `PostToolUse` 钩子自身超时或抛异常，按 §6.2 处理，绝不覆写已成功的工具状态。

---

## 8. `unsafe` 工具与待确认调用的人工决议流程

当 `resume(session_id)` 发现 `tool_calls` 中存在 `status = unknown`（`unsafe`）或 `status = waiting_human` 的记录时：
1. 停止当前 `Turn` 推进，将 `turn.status` 与 `session.status` 置为 `waiting_human`；
2. CLI 打印完整上下文：`call_id`、`tool_name`、`args_json`、`status`、`started_at`，退出码 `3`；
3. 等待用户通过显式子命令决议（CLI 详细契约见 `04-benchmark-and-fault-matrix.md` §5）：
   - `mini-harness resolve <session_id> <call_id> --as succeeded --note "..."`：人工确认已执行，补录结果并继续；
   - `mini-harness resolve <session_id> <call_id> --as failed --note "..."`：人工确认未生效或已手工回滚，以失败结果回报模型由其决定下一步；
   - `mini-harness resolve <session_id> <call_id> --retry`：仅在用户明确签字确认可重跑（或批准 `waiting_human` 权限）时，推进执行。
4. 所有人工决议均写入 `events(human_decision)`，保证可审计。
