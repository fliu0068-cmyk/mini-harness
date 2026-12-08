# 01 · 项目总览与边界（mini-harness）

> 创建日期：2026-12-08  
> 定位：轻量级模块化 Coding Agent 运行时（Python 3.12）

## 1. 一句话目标

基于极简 Agent Harness 循环，构建一个**模块化、可测试、可量化**的 Python 3.12 Coding Agent 运行时，重点解决长程多步任务中的两个核心工程问题：
1. **成本与上下文失控**：长对话 Token 膨胀、动态拼接破坏 Prompt Cache 前缀、裁剪破坏 `tool_use / tool_result` 配对；
2. **执行不可靠与并发失控**：中途 429/断网/崩溃只能从头重跑、重试导致副作用工具重复执行、后台命令无并发上限。

## 2. 目录结构（按职责分层）

```text
mini-harness/
├── docs/
│   └── 01-boundaries.md        # 本文档：定位、演进计划与边界
├── src/
│   └── mini_harness/
│       ├── loop/               # 主循环、LLM 客户端协议、指数退避重试
│       ├── tools/              # 工具注册表、文件/Bash 工具、后台限流执行器
│       ├── hooks/              # PreToolUse / PostToolUse / Stop 拦截与指标观测
│       ├── context/            # 保 Prompt Cache 的分级压缩、大输出外置、尾部记忆注入
│       └── storage/            # SQLite WAL 持久化、步级检查点、工具幂等账本
├── tests/                      # pytest 单元、故障注入与前后对比测试
├── benchmarks/                 # 可复现的对比评测脚本（v1 vs v2 数据报表）
└── pyproject.toml
```

## 3. 演进路线（每个版本走独立分支 + 红绿测试 + 量化数据）

| 版本 | 核心目标 | 验收标准（必须有实测数据） |
| :--- | :--- | :--- |
| **v0.1** | 搭建干净模块化底座（`loop / tools / hooks` + Mock/真实 LLM 适配 + 每轮 Token/耗时/缓存指标打印） | Mock 多轮任务与真实单轮任务均跑通，`pytest` 全绿 |
| **v0.2** | **亮点 1：保 Prompt Cache 分级上下文压缩 + 尾部临时记忆注入 + 大输出外置** | 固定 12–15 轮长程任务，对比 v0.1 与 v0.2：前缀漂移次数归 0、输入 Token 降幅、缓存命中率提升、`tool_use/tool_result` 配对 0 断裂 |
| **v0.3** | **亮点 2：SQLite WAL 步级断点续跑 + 工具幂等账本 + 后台并发限流与指数退避** | 故障注入脚本（429、超时、进程中断、高并发派发），对比 v0.1 与 v0.3：端到端完成率、崩溃续跑重复 Token 占比、副作用重复执行次数 = 0、并发严格 <= 上限 |

## 4. 明确不做什么（严守边界，防范围失控）

- **不做**桌面端 GUI / Web 前端 / 灵动岛（纯 CLI + 清晰终端报表）；
- **不做**多 Agent 团队群聊（Teams）、Cron 定时调度、远程 SSH 同步；
- **不做**重型外部中间件依赖（不用 Docker / Kafka / Redis / ES，全靠 Python 3.12 标准库 `sqlite3` + 模型 SDK + `pytest`）；
- **不追求**覆盖几十种工具，聚焦核心文件/Shell 工具与清晰的可扩展注册接口。
