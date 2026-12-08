# 04 · 评测基准、故障注入矩阵与 CLI 契约

> 对应门禁：G0（解决 P0-4，覆盖 P1-1、P1-5、P1-7，已按审阅意见修正 C1/C3/C4）  
> 最后更新：2026-12-08

---

## 1. 确定性 Mock LLM 协议（P1-1 / C1 修正）

为了保证单元测试与故障注入测试 **100% 确定、0 API 费用、毫秒级运行**，先定义统一 `LLMClient` 接口与 `MockLLMClient`：

- **统一接口**：`complete(request: LLMRequest) -> LLMResponse`
  - `LLMRequest`：`system_prompt`、`tools`、`messages`、`metadata(turn_index, core_prefix_hash, full_prefix_hash)`
  - `LLMResponse`：`content_blocks`、`stop_reason`、`usage(input_tokens, output_tokens, cache_hit_tokens, cache_miss_tokens)`、`request_id`
- **`MockLLMClient` 能力**：
  1. **剧本回放（Scripted Turns）**：按预设序列返回 `tool_use` 或 `text`，支持模拟 30–50 轮长任务与大 `tool_result`；
  2. **模拟服务端前缀缓存（C1 修正）**：内部维护上一轮完整请求的规范化字节串，严格按**最长公共前缀（Longest Common Prefix, LCP）长度**计算 `cache_hit_tokens` 与 `cache_miss_tokens`（绝不用整段哈希相等判定；末尾正常 append 新轮次时旧前缀照常命中，修改/截断前置消息则从漂移点往后全部 miss）；
  3. **可控故障注入钩子**：支持在指定轮次/指定调用注入 `RateLimitError(429)`、`ServiceUnavailable(529)`、`TimeoutError`、`SimulatedCrashError`（模拟 `kill -9` 在 6 个崩溃点中断进程）。
- **使用分工**：
  - 单元测试 & 故障注入 CI：**全部用 `MockLLMClient`**；
  - 真实 API（DeepSeek / Anthropic）：**用于 smoke test 与 v0.2/v0.5 真实 benchmark**。

---

## 2. Benchmark A：Cache-Stable Compaction 三组对照评测（对应 G2 / v0.2）

### 2.1 三组对照策略

| 策略名 | 实现方式 | 预期现象 |
| :--- | :--- | :--- |
| **`full-history`** | 全量保留历史消息和大 `tool_result`，不压缩、不截断 | 核心前缀稳定、LCP 缓存命中高，但总输入 token 随轮次平方级膨胀，极易撞上下文上限或费用暴涨 |
| **`naive-truncate`** | 超过阈值时从头部暴力滑窗截断旧消息，或将动态记忆直接拼在 `system_prompt` / 历史中部 | 表面 token 下降，但反复破坏缓存前缀（LCP 命中率暴跌），且易丢失早期约束导致任务成功率下降 |
| **`cache-stable`**（本方案） | 冻结 `core_prefix`（`system + tools + pinned`）；大 `tool_result` 外置落盘；memory 仅追加在末尾；超阈值只对旧轮次做阶段性结构化摘要并严格保留 `tool_use/tool_result` 对 | 同时兼顾低总 token、高 LCP cache hit、低输入成本与不下降的任务成功率 |

### 2.2 任务规模与运行口径

- **任务长度**：**30–50 轮**多步编码/排障任务（严禁只跑 12–15 轮）。
- **必须包含的真实负载**：
  - 至少 3 次超大 `tool_result`（读取大代码文件或 5,000+ 字符测试/构建日志）；
  - 在第 1–3 轮给出必须到第 35–45 轮依然遵守的**早期硬约束**（如特定命名规则、禁止修改某目录、必须包含某边界单测），用于检验是否“省了 token 但做错了题”；
  - 中途触发记忆召回注入（检验是否破坏核心前缀）。
- **重复次数**：每组策略在同一任务集上**至少跑 3 次，取中位数**（同时记录 min/max 区间）。
- **计价口径**：
  - 显式记录运行时间（标注是否处于 DeepSeek peak / off-peak 时段，以及测试当日官方单价）；
  - 输入成本必须把缓存命中与未命中分开计算：
    $$\text{InputCost} = \frac{\text{cache\_hit\_tokens}}{10^6} \times P_{\text{hit}} + \frac{\text{cache\_miss\_tokens}}{10^6} \times P_{\text{miss}}$$
  - 降级口径（P1-7）：若某 provider 不返回 `cache_hit_tokens`，报表该列明确填 `N/A`，并改报 `prefix_stable_rate` 与总输入成本，**严禁编造缓存命中率**。

### 2.3 必报指标表（禁止只报“token 降了”）

| 指标 | 定义 | G2 验收门槛 |
| :--- | :--- | :--- |
| `total_input_tokens` | 整次任务累计输入 token（中位数） | 明显低于 `full-history` |
| `prefix_stable_rate` | `core_prefix_changed == 0` 的轮次占比（基于 `system + tools + pinned`，C1） | 显著高于 `naive-truncate` |
| `cache_hit_rate` | `prompt_cache_hit_tokens / (hit + miss)`（基于 LCP / 服务端回报） | 显著高于 `naive-truncate`（不可得时标 `N/A`） |
| `estimated_input_cost` | 分档计算的真实输入费用（USD） | 低于 `full-history` 与 `naive-truncate` |
| `task_success_rate` | 自动化单测/约束检查通过率 | **不得低于 `full-history` 基线** |
| `pair_broken_count` | `tool_use / tool_result` 配对断裂次数 | **必须为 0** |

---

## 3. Benchmark B：故障注入矩阵（对应 G3 / v0.3，含 C3 超时用例 F8/F9）

通过可控崩溃/超时钩子（在事务边界前/后抛出 `SimulatedCrashError` 模拟进程强杀，重启新实例连接同一 SQLite 文件执行 `resume`），逐项覆盖全部 **6 个崩溃点 + 权限恢复 + 超时语义**：

| 用例 ID | 崩溃点 / 场景 | 工具类型 | 预期恢复行为 | 量化断言 |
| :--- | :--- | :--- | :--- | :--- |
| **F1** | **LLM 请求前崩溃** | — | 重启后重发同一轮 LLM 请求 | 丢失结果 = 0；重复副作用 = 0 |
| **F2** | **LLM 返回后、TX-3 落库前崩溃** | — | 视为未收到响应，重启重发；若已过 TX-3 则直接读库不重调 | 流程完整继续；丢失结果 = 0；过 TX-3 后 LLM 重复调用 = 0 |
| **F3** | **tool `intent` 后、执行前崩溃** | `idempotent` / `keyed-idempotent` / `unsafe` | 确认 `attempt_count == 0`，重启后正常执行一次 | 重复副作用 = 0；丢失结果 = 0 |
| **F4a** | **tool 执行中崩溃** | `idempotent` (`read_file`) | 标 `unknown` 后自动安全重放 | 成功完成；丢失结果 = 0 |
| **F4b** | **tool 执行中崩溃** | `keyed-idempotent` (`write_file`/`edit_file`) | 标 `unknown` → 探测目标文件哈希 → 未写入则重放，已写入则补记 `succeeded` | 文件内容正确；**重复副作用 = 0** |
| **F4c** | **tool 执行中崩溃** | `unsafe` (`bash`) | 标 `unknown` → 挂起 `waiting_human`，**绝不自动重放** | 自动重放次数 = **0**；人工 `resolve` 后可继续 |
| **F5** | **tool 执行后、TX-6 落库前崩溃** | `keyed-idempotent` (`write_file`) | 磁盘文件已更新但账本仍为 `executing` → 恢复探测命中目标哈希 → 补记 `succeeded` | **重复写入次数 = 0**；丢失结果 = 0 |
| **F6** | **checkpoint 写入中（TX-7 中断）** | — | SQLite WAL 事务回滚，状态退回上一个完整状态，`resume` 从事件+账本重建并补写 checkpoint | SQLite `PRAGMA integrity_check` = `ok`；丢失结果 = 0 |
| **F7** | **PreToolUse 拒绝后崩溃恢复**（P1-4） | 任意被拒工具 | `blocked_by_hook` 已持久化，恢复后直接沿用拒绝结果 | 恢复后偷偷重试次数 = **0** |
| **F8** | **`keyed-idempotent` 工具超时**（C3） | `write_file` / `edit_file` | 超时转 `unknown` → 触发 `probe` 校验目标哈希 → 已写完补记 `succeeded`，未写完重放 | **重复副作用 = 0**；禁止直接标 `failed` |
| **F9** | **`unsafe` 工具超时**（C3） | `bash` | 超时终止子进程组，转 `unknown` 并挂起 `waiting_human` | 自动重放次数 = **0**；人工 `resolve` 后可继续 |

**v0.3 必报汇总指标**：
- F1–F9 全覆盖通过率（必须 100%）；
- `idempotent` / `keyed-idempotent` 工具重复副作用次数（必须 **= 0**）；
- `unsafe` 工具在 `unknown` 状态下自动重放次数（必须 **= 0**）；
- 丢失结果次数（必须 **= 0**）；
- `resume` 平均恢复耗时（ms，从打开 SQLite 到恢复内存上下文并继续执行）。

---

## 4. Benchmark C：并发限流与退避压测（对应 G4 / v0.4）

- **并发上限测试**：单轮派发 20 个后台耗时命令，配置 `max_concurrency = 4`，全程采样活跃子进程数，断言 **`max_active <= 4`** 且支持 `cancel` 终止进程组无残留。
- **429/529 退避测试**：Mock 连续注入 429，断言退避间隔符合带抖动指数退避（如 `0.5s → 1s → 2s`），达到 `max_retries` 后干净失败退出，**无无限重试死循环**。

---

## 5. CLI 输出与报表字段契约（P1-5 / C1 / C4）

v0.1 起即固化 4 个核心子命令的输出字段与退出码，后续版本向后兼容：

1. **`mini-harness run "<prompt>" [--strategy cache-stable] [--db path]`**
   - 每轮打印：`turn | core_hash[:8] | core_changed | full_hash[:8] | in_tok | out_tok | cache_hit | cache_miss | cost_usd | latency_ms | tools_called`
   - 结束汇总：`session_id | status | turns | total_in | total_out | prefix_stable_rate | cache_hit_rate | total_cost_usd`
   - 退出码：`0` 正常完成，`1` 运行失败，`3` 挂起等待人工决议（`waiting_human`）。
2. **`mini-harness resume <session_id> [--db path]`**
   - 启动时打印：`session_id | loaded_checkpoint_seq | replayed_events | pending_tool_calls | unknown_unsafe_calls | resume_ms`
   - 若存在 `unsafe unknown` 或 `waiting_human` 调用，打印待决议清单并提示 `resolve` 命令（退出码 `3`）。
3. **`mini-harness resolve <session_id> <call_id> (--as succeeded|failed | --retry) [--note "..."] [--db path]`（C4）**
   - 作用：对处于 `unknown`（如 `unsafe` 崩溃/超时）或 `waiting_human`（待权限确认）的工具调用记录人工决议，并原子写入 `events(human_decision)` 审计事件。
   - 输出字段：`session_id | call_id | tool_name | prev_status | new_status | decision | audit_event_seq | next_action`
   - 退出码：`0` 决议记录成功，`2` 参数错误或目标 `call_id` 不处于可决议状态（如已终态）。
   - 示例：`mini-harness resolve sess_01 call_09 --as failed --note "verified command had no effect"`
4. **`mini-harness stats <session_id> [--db path]`**
   - 输出单会话或批量对比汇总表（Markdown / JSON 可选），固定包含：
     `strategy | runs | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | dup_side_effects | lost_results`
