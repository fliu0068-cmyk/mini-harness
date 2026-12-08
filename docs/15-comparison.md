# 15 · 对标与定位：Temporal / DBOS / LangGraph vs mini-harness

> 对应门禁：**G6 / P0-2**（`docs/14-v0.6-optimization-plan.md` §4）
> 官方文档访问日期：**2026-12-08**（外部产品会演进；引用处标注 URL，建议每 6 个月复核）
> 本文目的：如实说明本项目与成熟 durable execution / agent 系统的关系，避免面试时把
> "已有概念的单机实现"讲成"新范式"。

---

## 1. 一句话定位

> **mini-harness 不是新的 durable execution 范式，也不声称比 Temporal / DBOS /
> LangGraph 更好。** 它是一个单机、极简依赖的教学/作品集实现，价值在于把两件常被
> "讲概念"带过的事做成可测证据：① 工具级副作用契约（三类 + probe + unsafe 人工边界）；
> ② prompt-cache-aware 的上下文压缩。生产或分布式场景应使用上述成熟方案。

三个不宣称：

- 不宣称"首次提出 / 原创范式 / 业界最佳"；
- 不宣称在可靠性、吞吐、生态上超过任何成熟系统；
- 不宣称生产可用；单机 SQLite、无高可用、无集群恢复。

---

## 2. 对比表（≥7 个维度）

| 维度 | Temporal | DBOS | LangGraph | mini-harness |
| --- | --- | --- | --- | --- |
| 形态 / 依赖 | 独立 orchestration service + workers + 外部数据存储（常见 Cassandra/Postgres + Elasticsearch） | Python/TS 等语言库 + Postgres；无独立编排 server | Python（及 JS）图/agent 库 + checkpointer 存储（内存/SQLite/Postgres 等） | 单进程 Python 库 + CLI，单文件 SQLite |
| 持久化单元 | Workflow Event History（事件历史） | Workflow 输入/输出 + 每个 step 的输出（Postgres） | 每个 super-step 的 graph state 快照 + per-task writes，按 `thread_id` 组织 | `sessions/turns/events/tool_calls/checkpoints/usages` 6 张表 |
| 恢复模型 | 从头 replay 事件历史，重建状态后继续 | 从最后一个已完成 step 继续；未 checkpoint 的 step 重跑 | 从最近 checkpoint / 未完成 super-step 恢复 | checkpoint + event replay + **工具幂等账本** |
| 工具 / 步骤副作用 | Activity 建议 idempotent；可能被执行多次；记录为 completed 后不重复 replay | step 完成后不再重跑；**step 本身仍要求 idempotent**（重试/恢复语义） | 节点重试/中断由用户配置；副作用幂等由用户代码保证 | 显式三类契约：`idempotent` / `keyed-idempotent`（SHA-256 probe）/ `unsafe`（不自动重放） |
| 人类介入 | Signal / Update / 活动重试等机制 | 队列、workflow 状态与外部系统 | `interrupt()` + `Command(resume=...)` | `waiting_human` 状态 + CLI `resolve` 审计事件 |
| Agent 上下文 / prompt cache | 不负责（编排层） | 不负责（durable workflow 层） | 有 memory/store，但不把 prompt 前缀稳定性作为持久化目标 | **核心**：冻结 core prefix、LCP 缓存命中、分档成本、压缩策略对照 |
| 并发 / 队列 | Task Queue + Worker 并发模型 | Durable Queue（Postgres 支撑） | 由图执行器决定；checkpointer 负责状态 | 固定 worker + 有界队列（进程内），429/529 有界退避 |
| 运维 / 可观测 | 成熟：UI、指标、Cloud/自建 | 控制平面（Conductor）/控制台/指标 | LangSmith 等可观测生态 | CLI 输出 turn 行/summary/stats；无外部依赖 |
| 适用边界 | 生产分布式长流程 | Postgres 应用内的 durable workflow | LangGraph agent 应用 | 单机学习/演示/作品集；不可当生产平台 |

> 表内只描述"职责与取舍差异"，不做优劣判断。各系统的具体能力以其官方文档为准。

---

## 3. 三个系统（事实要点 + 官方来源）

### 3.1 Temporal

- Workflow 执行会产生 Command/Event 序列，写入 **Event History**；恢复时**从头 replay**
  事件历史把代码带回崩溃前状态，而不是恢复内存快照。
- Activity 是与外部世界交互的单元；已完成 Activity 的结果在 replay 时被复用、不重新执行。
- Activity **可能被重试/多次执行**：官方明确"Temporal guarantees the Activity will be
  observed as completed exactly once. However, the Activity may be executed multiple times"，
  因此建议 Activity **幂等**（例如用 idempotency key），并区分超时/重试策略。
- 来源（访问 2026-12-08）：
  - <https://docs.temporal.io/workflows>
  - <https://docs.temporal.io/activities>
  - <https://docs.temporal.io/activity-definition>（Idempotency / Activity retry policy 段）

### 3.2 DBOS

- 定位是 **Postgres-backed durable workflows library**：安装库、连接 Postgres、给
  workflow/step 加注解；没有独立编排 server。
- Workflow 输入与每个 step 的输出 checkpoint 到 Postgres；恢复时从**最后一个完成的 step**
  继续，未完成的 step 重跑；官方同样要求 workflow 确定性、step 幂等。
- 架构文档给出每 step 一次 DB 写、workflow 首尾各一次 DB 写的成本模型，并说明分布式
  部署需要共享 Postgres + 可选控制平面（Conductor）。
- 来源（访问 2026-12-08）：
  - <https://docs.dbos.dev/why-dbos>
  - <https://docs.dbos.dev/architecture>

### 3.3 LangGraph

- Checkpointer 在**每个 super-step** 保存 graph state 快照，按 `thread_id` 组织；另存
  per-task writes，用于"同一 super-step 内其它节点失败时，已完成节点不重跑"。
- 提供 durability 模式：`exit` / `async` / `sync`，在性能与"崩溃时 checkpoint 是否已持久化"
  之间取舍；`sync` 在下一步开始前确认写入。
- 人工介入用 `interrupt()`，恢复用 `Command(resume=...)`；重试边界与幂等由 fault-tolerance
  文档描述，最终仍要求用户保证副作用幂等。
- 来源（访问 2026-12-08）：
  - <https://docs.langchain.com/oss/python/langgraph/checkpointers>
  - <https://docs.langchain.com/oss/python/langgraph/persistence>
  - <https://docs.langchain.com/oss/python/langgraph/fault-tolerance>
  - <https://docs.langchain.com/oss/python/langgraph/interrupts>

---

## 4. mini-harness 与它们的关系（不吹"差异优势"）

**相同的概念（不是本项目发明）**：持久化、checkpoint、replay/recover、步骤幂等、
人类介入挂起。这些在 Temporal / DBOS / LangGraph 中都有成熟实现。

**本项目自己的取舍**：

1. **粒度到 tool call，而不是 step/activity 级**：`intent → executing → result` 三段落库，
   每个 tool call 带 `idempotency_key` 与 `probe_meta`；恢复时按状态机处理，而不是整体重放。
2. **把 `unsafe` 的边界显式化**：不承诺自动 exactly-once，只挂起 `waiting_human` 等人工
   `resolve`，并写审计事件；exactly-once 只对带确定性 probe 的 `idempotent` /
   `keyed-idempotent` 工具承诺。
3. **把 prompt-cache 前缀稳定性作为一等目标**：core prefix 冻结、大输出外置、摘要压缩、
   分档成本与 LCP 命中率对照。这是 agent 上下文层的工程问题，durable execution 系统
   通常不负责；**但这不等于它们做不到，只是职责不同。**
4. **真实进程级崩溃证据**：除 in-process F1–F9 外，另做真实 `SIGKILL` + 新进程
   `cli resume` 的 15 次实验（`docs/16`、`benchmarks/bench_v06_real_sigkill.py`）。

**边界**：本项目没有分布式、没有高可用、没有多租户、没有生产级可观测；单文件 SQLite
只验证单机单写者场景。生产选型时，这些恰恰是 Temporal / DBOS / LangGraph 的强项。

---

## 5. 为什么这个项目"不用"它们（面试可直接用）

> 不是为了证明它们不好，而是为了学习目标与演示成本：
>
> 1. 这个项目的目标是**亲手实现并证明**崩溃一致的恢复语义，直接调 Temporal/DBOS 会把
>    要展示的 WAL、TX 边界、状态机、probe 全部藏到框架里；
> 2. 单机 CLI + 零外部依赖（SQLite 以外）让 demo 与 CI 可复现，不需要 Postgres/server；
> 3. 如果目标是生产级长流程/分布式，**应当直接采用成熟方案**，而不是用本项目。
>
> 因此这里的"不用"是范围选择，不是技术判断。

---

## 6. 12 条"本人必须能讲"的面试问答

> 每题 3–6 行；答不上来的项应视为 v0.6 剩余风险。

1. **为什么用 SQLite WAL？**
   WAL 让写事务先追加到 WAL 文件，崩溃后新进程可重放已提交事务并恢复一致状态；
   同时读写不互相阻塞。项目用 `journal_mode=WAL`、`synchronous=FULL`、`foreign_keys=ON`，
   用吞吐换崩溃后的持久性。单文件、零外部依赖，适合单机 CLI。

2. **TX-1..TX-7 分别做什么？为什么这样切？**
   TX-1 开 turn；TX-2 标记 LLM 调用中；TX-3 落 LLM 响应；TX-4 落 PreToolUse 拒绝；
   TX-5 标记工具 `executing` 并递增 attempt；TX-6 落工具结果；TX-7 落 checkpoint、
   turn=completed、session 指针。切分原则是"先 intent、再执行、再 result"，
   让每个崩溃点都有明确、可判定的恢复动作。

3. **状态机如何防止非法恢复？**
   `ToolCall` 状态为 `intent → executing → succeeded/failed/unknown`（`blocked_by_hook`、
   `waiting_human` 为挂起/拒绝态）。所有转移经 `_validate_transition` 校验，非法转移抛
   `InvalidStateTransitionError`；`resolve` 也只接受 `unknown/waiting_human` 的人工决议。

4. **为什么 `unsafe` 工具不能承诺 exactly-once？**
   SIGKILL 发生在执行中时，客户端不知道命令是否执行、执行到哪一步、是否有部分副作用。
   自动重放可能重复发邮件/重复扣款。所以只标 `unknown` + 挂起 `waiting_human`，
   由人确认 `resolve --as succeeded|failed|--retry`，并写审计事件。

5. **`keyed-idempotent` 的 probe 怎么工作？**
   TX-5 前根据参数计算并保存 `probe_meta`（如 write_file 的 `expected_sha256`）。
   恢复时读磁盘/资源比对：命中 → 补记 `succeeded`，不再执行；明确未发生 → 允许重放一次；
   状态冲突 → 标 `failed`，不猜。F5/F8 与 v0.6 真实 kill 的 r1 都验证了这条路径。

6. **为什么不用 Temporal？**
   Temporal 需要独立 orchestration service、workers 与外部存储，并要把代码组织成
   workflow/activity；适合生产分布式长流程。本项目目标是亲手实现恢复语义、保持单机零依赖，
   所以实现了一个极小版本；生产场景会直接选 Temporal 这类成熟系统。

7. **DBOS 和 Temporal 的主要差别？**
   DBOS 是"库 + Postgres"：没有独立编排 server，workflow/step 状态 checkpoint 到 Postgres，
   恢复从最后一个完成 step 继续；Temporal 是独立编排服务 + worker + Event History replay。
   本项目形态上更接近 DBOS 的"库 + 数据库 checkpoint"思路，但范围小得多。

8. **LangGraph checkpointer 和你的 checkpoint 有什么区别？**
   LangGraph 在**每个 super-step** 存 graph state 快照（按 thread_id），另有 per-task
   writes 支持同一步内已完成节点不重跑，并有 `exit/async/sync` 持久化模式；本项目存的是
   turn/event/tool_call 关系行 + 工具账本，恢复按工具状态机而不是整图快照。两者都要求
   副作用幂等，只是抽象层级不同。

9. **F1–F9 和 v0.6 的真实 SIGKILL 有什么区别？**
   F1–F9 在**同一进程**抛 `SimulatedCrashError`，验证状态机与事务回滚逻辑；v0.6 用真实
   `SIGKILL`（父进程 `waitpid rc=-9`）杀死 worker，再由**新 OS 进程**执行
   `mini_harness.cli resume`，覆盖 F5/F4c/F6 三类边界各 5 次，15/15 通过。两者互补，
   不能互相替代或混报。

10. **缓存压缩为什么不能只报 token 降幅？**
    暴力截断能降 55%–73% 的 token，但会破坏 Prompt Cache 前缀，使缓存命中率从 ~95% 掉到
    ~18%–33%，输入成本反而上升，还会丢掉第 1 轮的硬约束导致任务失败。所以项目同时报
    core/full prefix hash、cache hit/miss、分档成本、任务成功率与 tool pair 断裂数。

11. **为什么 36 轮而不是 12 轮？**
    短任务里上下文还没膨胀、缓存效果不明显，容易得出"压缩没用/有用"的错误结论。
    项目按 `docs/04` 的评测契约跑 36 轮（30–50 轮区间），每组 3 次取中位数，并包含
    大 tool_result、动态记忆与早期硬约束，避免只测"理想路径"。

12. **这个项目哪些是现有概念，哪些是你做的？AI 参与了多少？**
    持久化、checkpoint、replay、幂等、human-in-the-loop 都是已有概念；循环骨架参考 LCC
    教学实现，durable execution 概念来自上述系统。本人做的是把它收敛成单机可测实现：
    三类工具契约、TX 边界、probe、cache-stable 压缩、F1–F9 与真实 SIGKILL 证据。
    v0.4/v0.5 的部分代码/文档有 AI Agent 辅助，经独立评审与本人复核；能讲清楚的边界是
    "实现取舍与证据"，不是"发明了新范式"。

---

## 7. 引用与维护

| # | 来源 | URL | 访问日期 |
| ---: | --- | --- | --- |
| 1 | Temporal Workflows（Event History / replay） | <https://docs.temporal.io/workflows> | 2026-12-08 |
| 2 | Temporal Activities（执行/重试） | <https://docs.temporal.io/activities> | 2026-12-08 |
| 3 | Temporal Activity Definition（Idempotency / Retry） | <https://docs.temporal.io/activity-definition> | 2026-12-08 |
| 4 | DBOS Why DBOS | <https://docs.dbos.dev/why-dbos> | 2026-12-08 |
| 5 | DBOS Architecture（recovery / cost） | <https://docs.dbos.dev/architecture> | 2026-12-08 |
| 6 | LangGraph Checkpointers（super-step / pending writes） | <https://docs.langchain.com/oss/python/langgraph/checkpointers> | 2026-12-08 |
| 7 | LangGraph Persistence（checkpointer vs store） | <https://docs.langchain.com/oss/python/langgraph/persistence> | 2026-12-08 |
| 8 | LangGraph Fault tolerance（retry / idempotency） | <https://docs.langchain.com/oss/python/langgraph/fault-tolerance> | 2026-12-08 |
| 9 | LangGraph Interrupts（HITL） | <https://docs.langchain.com/oss/python/langgraph/interrupts> | 2026-12-08 |

**维护要求**：外部产品文档会变化；每 6 个月或每次引用前复核 URL 与结论。若发现表述已过时，
优先删改本文，不在面试中引用过期结论。本文不做性能对比，也不给"哪个更好"的结论。
