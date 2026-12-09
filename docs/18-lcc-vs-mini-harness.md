# LCC vs mini-harness：横向同能力 + 纵向时间线

> 目的：避免把 LCC 的“教学章节”与 mini-harness 的“runtime 交付物”做错位对比。  
> 方法：纵向看 LCC s01→s17 的演进；横向只比较同一能力、相近成熟度的实现。  
> 结论先行：mini-harness 不是 LCC 的功能全集，而是**选承重结构 + 重写可靠性**。

---

## 0. 先纠正三个口径

### 0.1 “LCC s01 不能换 provider / 不能测试 / 不能观测 / 不能扩展”说得太绝对

更准确的说法：

| 说法 | 更准确的表述 |
|---|---|
| 不能换 provider | s01 没有 provider seam，模块级 `client = Anthropic(...)` 写死；要换得改代码。不是“物理上不能”，是“没有抽象边界”。 |
| 不能测试 | LCC 有测试，且测试会用 `FakeAnthropic` / monkeypatch 替换 client；s01 本身没有内置 Mock 和指标，但可以打补丁测试。 |
| 不能观测 token | s01 不打印 usage/cache；LCC 后续/测试有部分 usage 处理，但没有 mini-harness 这种每轮统一 metrics。 |
| 不能扩展 | s02 已经用 `TOOLS + TOOL_HANDLERS` 扩展工具；s04 已经有 hooks。扩展是有的，只是没有 mini-harness 的 `ToolSpec` 契约。 |

所以正确的对比不是：

> LCC s01 vs mini-harness v0.1

而是：

> **LCC s01/s02/s03/s04/... 各自最接近的那一章** vs **mini-harness 对应能力**。

### 0.2 “单一 bash”应该对比 LCC s02，不是 s01

- LCC s01：1 个 bash，直接调用 `run_bash()`。
- LCC s02：5 个工具，`TOOLS` 列表 + `TOOL_HANDLERS` dispatch map。
- mini-harness：`ToolRegistry` + `ToolSpec` + 排序后的 schema + side-effect 契约。

因此正确横向对比是：

> **LCC s02 的工具列表/dispatch** ↔ **mini-harness v0.1 的 ToolRegistry/ToolSpec**。

不是拿 s01 的单 bash 去比 mini 的内置工具集。

### 0.3 “核心亮点 = 每次都命中 provider 缓存，让价格低”只对了一半

准确理解：

- **目标**：通过冻结 `system + tools + pinned` 前缀、只压缩尾部，让 provider 的 prefix cache 更可能命中；
- **结果**：命中率提高 → 输入成本下降；
- **但不是承诺“每次命中”**：provider cache 是 best-effort，受 TTL、请求顺序、provider 实现影响；
- **benchmark 的 Mock LCP 是模拟**：它验证“前缀是否稳定”这个逻辑，不代表真实 provider 命中率；
- 真实 API 只做小样本对照，不能把 Mock 数字当成线上账单。

所以更准确的说法是：

> 不是“每次都命中”，而是“**尽量不要自己把缓存前缀打碎**，并用指标证明前缀稳定/成本下降”。

---

## 1. 两条轴

### 1.1 纵向：LCC 章节时间线 vs mini-harness 版本线

| LCC 章节 | LCC 主题 | mini-harness 对应 | 关系 |
|---|---|---|---|
| s01 | Agent Loop | v0.1 | 保留并抽成 runtime 控制核心 |
| s02 | Tool Use | v0.1 | 工具列表 → ToolRegistry + ToolSpec |
| s03 | Permission | v0.1 + v0.3 | hook + 持久化 permission 状态 |
| s04 | Hooks | v0.1 | HookManager，PostToolUse 错误落 event |
| s05 | Todo | — | 主动不搬 |
| s06 | Subagent | — | 主动不搬 |
| s07 | Skill Loading | — | 主动不搬 |
| s08 | Context Compact | v0.2 | 深度重写为 cache-stable |
| s09 | Memory | v0.2（仅尾部注入） | 不做完整记忆系统 |
| s10 | Task System | — | 主动不搬 |
| s11 | Background Tasks | v0.4 | 工程化并发/取消/背压 |
| s12 | Cron | — | 超出边界 |
| s13 | Agent Teams | — | 超出边界 |
| s14 | MCP | — | 超出边界 |
| s15 | Integrated Harness | v0.6 | 只保留承重结构，不做功能全集 |
| s16 | Workflow Runtime / journal | v0.3 | 用 SQLite 状态机替代 JSONL journal |
| s17 | Goal Loop | — | 主动不搬 |

**关键**：mini-harness 的版本顺序不是 LCC 章节顺序。  
v0.2 对应 s08，v0.3 对应 s16 的恢复问题，v0.4 对应 s11；这是按“工程依赖”排序，不是按教程顺序。

### 1.2 横向：相同能力对比

| 能力 | LCC 的实现 | mini-harness 的实现 | 真实差异 |
|---|---|---|---|
| Agent 循环 | s01 `agent_loop()` | `AgentHarness._run_loop()` | 控制流 + metrics + 持久化 + Stop hook |
| 工具注册 | s02 `TOOLS` + dispatch map | `ToolRegistry` + `ToolSpec` | 工具契约、schema 排序、side_effect、幂等探测 |
| 权限 | s03 三档 permission + 交互 | hooks + `waiting_human` + DB 状态 | 可恢复、可审计；交互模型不同 |
| Hooks | s04 `HOOKS` 字典 | `HookManager` | 生命周期更完整，PostToolUse 异常可持久化 |
| 上下文压缩 | s08 四层压缩 + LLM 摘要 | `CacheStableStrategy` | 前缀冻结、artifact 外置、确定性摘要、指标 |
| 后台任务 | s11 线程 + 通知 | `BackgroundTaskManager` | 并发上限、进程组取消、背压、退避 |
| 恢复 | s16 JSONL journal | SQLite TX-1..TX-7 + 状态机 | 工具级事务 vs workflow 级 journal |
| 整机 | s15 集成多机制 | v0.6 runtime | 功能更少，但证据/边界更完整 |

---

## 2. 逐模块展开

### 2.1 s01 Agent Loop

**LCC 原版**

- 单文件；
- 模块级 `client = Anthropic(...)`；
- 一个 `bash`；
- `while` 里直接调用工具；
- 没有 max turns、metrics、store、hooks。

**mini-harness**

- `AgentHarness.run()` 负责 session、frozen tools、pinned user message；
- `_run_loop()` 负责每轮：准备 context → hash → LLM → 追加 assistant → 工具/结束；
- LLM 通过 `LLMClient` 协议注入，`MockLLMClient` 与 `AnthropicLLMClient` 二选一；
- 每轮记录 token/cache/cost/latency；
- 工具通过 `ToolRegistry`，不是直接 `run_bash`。

**为什么**

后面的 G2/G3/G4 都需要挂在循环上：

- 压缩需要知道 `pinned` / `history`；
- 恢复需要知道 turn 状态；
- 重试需要包住 LLM 调用；
- benchmark 需要每轮 metrics。

**新坑**

- `_run_loop` 变重，fresh/resume/persisted-turn 多路径；
- `AgentHarness` 有 god object 倾向；
- store 可选导致双路径测试；
- resume 边界复杂，G3 曾出现 R1（工具轮 checkpoint 被误判为完成）。

---

### 2.2 s02 Tool Use

**LCC 原版**

- `TOOLS` 列表 + `TOOL_HANDLERS` dict；
- 循环只改 dispatch，不改变 loop 形状；
- 没有副作用分类、没有幂等键、没有 `ToolSpec`。

**mini-harness**

- `ToolSpec`：name、handler、参数 schema、side_effect、max_retries、idempotency 支持；
- `ToolRegistry`：注册、查找、排序 schema（保证 core prefix 稳定）、执行；
- 工具分 `idempotent` / `keyed-idempotent` / `unsafe`；
- `build_probe_meta` 为文件工具生成内容哈希。

**为什么**

G3 的恢复不是“重跑工具”，而是要回答“这个工具能不能重放”。  
没有 side_effect 契约，就不能安全恢复。

**新坑**

- 契约让工具开发变重；
- `unsafe` 仍然只能挂起，不能真正 exactly-once；
- 工具 schema 排序/哈希对缓存有影响，工具新增会改变 core hash。

---

### 2.3 s03 Permission + s04 Hooks

**LCC 原版**

- s03：deny list + 用户交互 + 路径检查；
- s04：PreToolUse / PostToolUse / Stop / UserPromptSubmit 钩子；
- 权限结果主要在内存里，进程结束就没了。

**mini-harness**

- `HookManager` 管生命周期；
- `make_workspace_permission_hook` 做 workspace 路径/命令拦截；
- `waiting_human` + `tool_calls.permission_decision` 持久化；
- PostToolUse 异常写 `events(error)`，不覆盖 tool status。

**为什么**

恢复时不能重新问用户；必须知道“这个工具之前被拒绝/待批准”。  
所以权限状态必须进 DB。

**新坑**

- 权限 hook 是子串 deny list，不是安全沙箱；
- `waiting_human` 需要人工 resolve，自动化程度低；
- 交互式 LCC 与 CLI 的权限模型不同。

---

### 2.4 s08 Context Compact（重点）

#### LCC 原版

四层压缩管线：

```text
tool_result_budget → snip_compact → micro_compact → fit_tool_results → compact_history
```

特点：

- 按字符数（`CONTEXT_CHAR_LIMIT = 50000`）；
- 直接修改 `messages`；
- `snip_compact` 归档到 `.transcripts`；
- `micro_compact` 把旧 tool result 落盘并缩短；
- `compact_history` **调 LLM 生成摘要**，用一条 summary 替换整段历史；
- `reactive_compact` 在 prompt too long 时重试一次。

它解决的是：**上下文窗口不够**。

#### mini-harness

`CacheStableStrategy` 的不变量：

1. `core_prefix = system + sorted tools + pinned` 永不修改；
2. 大 tool result 在进入 history 前原子外置；
3. memory 只追加在 dynamic tail；
4. 只折叠旧 turn，保留最近 turn；
5. `tool_use/tool_result` 成对；
6. 权限拒绝记录永久保留。

实现：

- `context/artifacts.py`：tmp → `os.replace`，`ArtifactPointer(path, bytes, sha256, preview)`；
- `context/compactor.py`：
  - `_split_atomic_turns` 保证不切断 tool pair；
  - `_summarize_groups` 生成累积 summary；
  - `max_summary_lines` 头尾保留 + 中间合并；
  - `watermark` 只压缩旧 history；
- `types.py`：`core_prefix_hash` / `full_prefix_hash`；
- 每轮 metrics：core/full 是否变、cache hit/miss、cost、broken pairs。

#### 为什么

LCC 的压缩目标是“塞得进去”；  
mini-harness 的目标是：

> **降低 token/成本的同时，不破坏缓存前缀、不破坏工具配对、不丢关键约束。**

#### 新坑

- mini 的 summary 是**确定性启发式**，不是 LLM 摘要：可测试、零 API 成本，但语义保真度不如 LCC；
- artifact 没有 TTL/GC，长任务会积累文件；
- `watermark` 假设 history append-only，未来分支/回滚会坏；
- `core_prefix_hash` 只是 proxy，不等于 provider 真实 cache 命中；
- 压缩可能降低任务成功率，必须同时报成功率。

#### 结果

v0.2 36 轮 Mock：

| 策略 | 输入 token | 成本 | 成功率 |
|---|---:|---:|---:|
| full-history | 334,876 | $0.013760 | 100% |
| naive-truncate | 89,437 | $0.017879 | 0% |
| cache-stable | 48,192 | $0.002696 | 100% |

- token -85.6%，成本 -80.4%；
- prefix 100%，cache hit 92.14%；
- tool pair 0 断裂。

---

### 2.5 s11 Background Tasks

**LCC 原版**

- 后台线程跑命令；
- 完成通知注入；
- 没有严格并发上限/背压/进程组取消语义。

**mini-harness**

- `BackgroundTaskManager`：固定 worker + 有界队列；
- `max_concurrency` / `max_pending`；
- 独立进程组，cancel/超时 `SIGTERM → SIGKILL`；
- `bash_background` = `unsafe` + `max_retries=0`，不自动重放；
- 429/529 重试独立成 `RetryPolicy`。

**为什么**

后台任务会引入：

- 并发失控；
- 取消残留；
- 无限重试；
- 崩溃后重复副作用。

这些必须工程化，而不是“开个线程”。

**新坑**

- 进程内资源：harness 被 SIGKILL 时 OS 孤儿进程不在承诺范围；
- 结果无人 collect 会丢；
- 队列/完成记录需要保留上限。

---

### 2.6 s15 / s16：整机与 journal

**LCC s15**

- 把 todo、subagent、skill、task、background、MCP 等机制接回一个 harness；
- 功能完整，但不是可靠性运行时。

**LCC s16**

- workflow runtime；
- append-only JSONL journal；
- `agent()` 调用按 key 缓存，resume 时短路；
- 解决的是 **workflow 级重复执行**。

**mini-harness**

- 不做 s15 功能全集；
- v0.3 用 SQLite WAL + 6 表 + TX-1..TX-7 + 工具状态机；
- 解决的是 **tool call 级副作用一致性**；
- v0.6 用真实 SIGKILL 验证新进程 resume。

**关键区别**

> s16 journal 是“workflow 步骤缓存”；mini-harness 是“工具调用状态机 + 副作用账本”。  
> 两者都叫 resume，但粒度、失败语义、幂等边界不同。

---

### 2.7 主动不搬的章节

| LCC | 不搬理由 |
|---|---|
| s05 Todo | 产品功能，不服务 runtime 可靠性论点 |
| s06 Subagent | 需要独立 messages/权限/成本模型，范围大 |
| s07 Skill | 属于上下文/知识加载，不是本项目的核心不变量 |
| s09 Memory | 只保留尾部注入接口；完整记忆系统需要独立评测 |
| s10 Task System | 任务图/持久化是另一套状态模型 |
| s12 Cron | 超出 CLI runtime 边界 |
| s13 Teams | 多 Agent 协作，范围完全不同 |
| s14 MCP | 外部工具协议，不是核心可靠性问题 |
| s17 Goal Loop | 目标判定器/停止条件，是另一条产品线 |

---

## 3. 额外 benchmark：LCC 没有、mini-harness 补的

LCC 有教学测试（包括 FakeAnthropic、compaction 单测），但没有统一“工程证据矩阵”。  
mini-harness 补了：

| benchmark | 证明什么 |
|---|---|
| `bench_v02_compaction.py` | 36 轮三策略 token/cache/cost/成功率/broken pairs |
| `bench_v02_summary_compaction.py` | 纯摘要压缩路径，避免只测 artifact |
| `bench_v03_fault_matrix.py` | F1–F9 崩溃/超时/权限恢复 |
| `bench_v04_concurrency_backoff.py` | 并发上限、取消残留、429 上限、背压 |
| `bench_v06_real_sigkill.py` | 真 SIGKILL + 新进程 resume |
| `scripts/demo.py` | 一条命令复现核心机制 |
| CI | 3.11/3.12 测试、demo、benchmark、wheel 安装 |

**局限**

- Mock LCP 不是 provider cache；
- 场景是合成任务，不是真实用户任务；
- 成本是估算，不是账单；
- 没有和 Temporal/DBOS/LangGraph 做性能对比（也不应该做“优于”结论）。

---

## 4. 评估你的理解

### 4.1 你说得对的地方

1. **s01 的对比不公平**：应该拿 s02 的工具列表对比 ToolRegistry/ToolSpec。
2. **“不能换 provider/不能测试/不能扩展”太绝对**：LCC 有 FakeAnthropic + hooks + dispatch；mini 的差异是**显式 seam 和契约**，不是“从 0 到 1”。
3. **核心亮点确实和 provider 缓存/成本有关**：cache-stable 的目的就是别自己打碎前缀，让缓存更可能命中。
4. **Mock 是模拟**：LCP cache 是测试替身，不是真实 provider 命中；真实 API 只做小样本。

### 4.2 需要修正的地方

1. **不是“每次命中”**：是“尽量不破坏前缀，提高命中概率”；provider 仍可能不命中。
2. **不是“只做模拟”**：Mock 用于可重复验证；真实 API 是补充证据，但目前样本小，不能过度宣称。
3. **不是“所有功能都对比 s01”**：要按能力找 LCC 的最接近章节；s01 只适合对比“最小 loop”。

---

## 5. 一句话档案

> **LCC 是“机制教材”，mini-harness 是“选了 8 个承重机制、按可靠性重写的 runtime”。**  
> 纵向看 LCC s01→s17 的功能演进；横向只看同能力：s01↔loop、s02↔ToolRegistry、s03/s04↔hooks/permission、s08↔CacheStable、s11↔BackgroundTaskManager、s16↔SQLite state machine。  
> 不搬 s05/s06/s07/s09/s10/s12/s13/s14/s17，是范围选择，不是能力缺失。

---

## 6. 面试追问预演

1. **“为什么不用 LCC 的 s08，直接改？”**  
   因为 s08 优化目标是窗口；我们的目标是 cache 前缀 + 成本 + 配对 + 可测。目标函数不同，不能只改参数。

2. **“LCC 也有 hooks/tools，为什么说你们重写？”**  
   LCC 有 dispatch/hooks，但没有 ToolSpec 的副作用契约、没有持久化权限状态、没有每轮 cache metrics。重写的是契约和证据，不是“从无到有”。

3. **“Mock cache 能证明什么？”**  
   证明前缀稳定性逻辑；不能证明 provider 真实命中。真实命中要靠真实 API 对照，且 provider 是 best-effort。

4. **“为什么不搬 subagent/teams？”**  
   它们需要独立 messages、权限、成本和调度模型；会稀释“单 runtime 可靠性”的论点。

5. **“s16 journal 和你们 SQLite 有什么区别？”**  
   s16 是 workflow 级 append-only cache；我们是 tool-call 级状态机 + 副作用账本，粒度更细，恢复语义不同。
