# 01 · 项目总览与边界（mini-harness）

> 创建日期：2026-12-08  
> 定位：轻量级模块化 Coding Agent 运行时（Python 3.11+，CLI 优先）  
> 关联设计契约：
> - 监管审阅与门禁：`docs/00-supervisor-review.md`
> - 状态模型与缓存前缀：`docs/02-state-model.md`
> - 工具契约与幂等分类：`docs/03-tool-contract.md`
> - 评测基准与故障矩阵：`docs/04-benchmark-and-fault-matrix.md`

---

## 1. 一句话目标

基于极简 Agent Harness 循环，构建一个**模块化、可测试、可量化**的 Python Coding Agent 运行时，重点做深两个工程正确性问题：
1. **Cache-Stable Context Compaction（缓存友好的上下文压缩）**：在 30–50 轮长程任务中控制上下文膨胀，同时保护 Prompt Cache 前缀稳定性、保持 `tool_use / tool_result` 完整配对，且不牺牲任务成功率；
2. **Crash-Consistent Tool Execution（崩溃一致的工具执行与恢复）**：基于 SQLite WAL 状态机与三类工具副作用契约，实现步级断点续跑、对 `idempotent / keyed-idempotent` 工具防重复副作用，以及对 `unsafe` 工具的人工确认/补偿边界。

---

## 2. 目录结构（按职责分层）

```text
mini-harness/
├── AGENTS.md                           # 执行 Agent 入口协议
├── docs/
│   ├── 00-supervisor-review.md         # 监管审阅、P0/P1 与 Gate 状态表
│   ├── 01-boundaries.md                # 本文档：定位、演进计划与边界
│   ├── 02-state-model.md               # 状态机、SQLite WAL 事务边界、缓存前缀定义
│   ├── 03-tool-contract.md             # 工具三分类、幂等键与恢复/补偿契约
│   └── 04-benchmark-and-fault-matrix.md # 三组对照基准、6 崩溃点矩阵、CLI 报表契约
├── src/
│   └── mini_harness/
│       ├── loop/                       # 主循环、LLM 客户端协议、Mock LLM、指数退避
│       ├── tools/                      # ToolSpec 注册表、文件/Bash 工具、后台限流执行器
│       ├── hooks/                      # PreToolUse / PostToolUse / Stop 拦截与指标观测
│       ├── context/                    # Cache-Stable 分级压缩、大输出外置、尾部记忆注入
│       ├── storage/                    # SQLite WAL 持久化、步级检查点、工具幂等账本
│       └── cli.py                      # run / resume / resolve / stats CLI 入口
├── tests/                              # pytest 单元、故障注入与回归测试（全部基于 Mock LLM）
├── benchmarks/                         # 可复现的三组对照与故障压测脚本
└── pyproject.toml
```

---

## 3. 演进路线（严格按 Gate 推进，v0.3 已拆分为 v0.3 / v0.4 / v0.5）

| 版本 | 对应 Gate | 分支 / Tag 计划 | 核心目标 | 验收标准（必须有实测数据） |
| :--- | :---: | :--- | :--- | :--- |
| **G0 设计** | **G0** | `main` (`docs` commits) | 补齐 `02-state-model` / `03-tool-contract` / `04-benchmark`，拆分 v0.3 | 监管 Agent 审阅通过 G0；通过前不写 `storage/` 与 `context/` 实现 |
| **v0.1** | **G1** | `feat/v0.1-baseline` / `v0.1.0` | 干净模块化底座（`loop / tools / hooks / cli` + 确定性 Mock LLM + 真实 API 适配 + 每轮 Token/耗时/`core_prefix_hash` 打印） | Mock 多轮 + 真实 API 单轮 smoke 跑通；`pytest` 全绿；CLI 固化 `run / resume / resolve / stats` 契约 |
| **v0.2** | **G2** | `feat/v0.2-cache-compaction` / `v0.2.0` | **亮点 1：Cache-Stable 上下文压缩 + 大输出外置 + 尾部临时记忆注入** | 30–50 轮任务三组对照（`full-history` / `naive-truncate` / `cache-stable`），每组跑 3 次取中位数；必报 `core_prefix` 稳定率、LCP cache hit rate（不可得标 N/A）、输入成本、任务成功率不下降、`tool_use/tool_result` 配对 0 断裂 |
| **v0.3** | **G3** | `feat/v0.3-resume-idempotency` / `v0.3.0` | **亮点 2：SQLite WAL 步级断点续跑 + 三类工具契约与幂等账本** | 故障注入覆盖全部 6 个崩溃点 + 权限拒绝恢复 + 超时矩阵（F1–F9）；`idempotent/keyed-idempotent` 重复副作用 = 0、`unsafe` 自动重放 = 0、丢失结果 = 0、报 `resume` 耗时 |
| **v0.4** | **G4** | `feat/v0.4-concurrency-backoff` / `v0.4.0` | **并发限流 + 退避 + 背压**：后台任务 `Semaphore` 上限、进程组取消、429/529 带抖动指数退避与重试上限 | 并发峰值严格 `<= max_concurrency`；退避间隔与最大重试上限验证通过；无无限重试 |
| **v0.5** | **G5** | `feat/v0.5-benchmark-demo` / `v0.5.0` | **收尾与可复现交付**：完整 README、一键复现 demo 脚本、Benchmark 报表与诚实已知边界说明 | 端到端 demo 可复现；文档与真实实测数据完全对齐 |

---

## 4. 已确认决策与明确边界（严守防范围失控）

- **时间与质量**：不设截止日期，严格按 G0 → G5 推进，不赶工牺牲正确性。
- **API 与测试分工**：Mock LLM 用于单元测试与故障注入；真实 API 用于 smoke 与 benchmark。
- **交付形态**：**CLI 优先**，CLI 跑通前不做桌面端 GUI / Web 前端 / 灵动岛。
- **工具幂等边界**：`unsafe` 工具只记录账本 + 人工确认/补偿，**不承诺自动 exactly-once**；绝不把文件工具的 exactly-once 推广到所有工具。
- **明确不做**：多 Agent 团队群聊（Teams）、Cron 定时调度、SSH/WSL 远程同步、重型外部中间件（Docker / Kafka / Redis / ES）。
