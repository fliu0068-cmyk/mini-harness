# mini-harness

[![ci](https://github.com/fliu0068-cmyk/mini-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/fliu0068-cmyk/mini-harness/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![version](https://img.shields.io/badge/version-0.6.0-blue)

一个用 Python 写的轻量 Coding Agent 运行时，CLI 优先。

它基于一个很小的 Agent 循环（参考 LCC 的教学实现），重点把三件工程问题做扎实：

- 上下文压缩时，尽量不破坏 Prompt Cache 前缀；
- 进程中断 / 崩溃后，能从 SQLite 恢复，工具副作用不重复；
- 后台命令有并发上限，LLM 的 429/529 有界退避。

这**不是**一个新 Agent 框架，也**不是**生产级系统。它是一个个人工程练习：代码可读、测试可跑、数据可复现，边界写清楚。

## 快速开始

需要 Python 3.11+（当前 CI 覆盖 3.11 / 3.12）。

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 安装为 CLI（或先 pip install . 再直接调用）
.venv/bin/mini-harness --version        # 0.6.0

# 一条命令的确定性 demo（Mock，无网络/无 key）
.venv/bin/python scripts/demo.py

# 测试
PYTHONPATH=src:. .venv/bin/pytest -q

# 构建 wheel 并安装验证（可选）
.venv/bin/python -m build
.venv/bin/pip install --force-reinstall dist/*.whl
```

Demo 会依次展示：

1. cache-stable 压缩与 full-history / naive-truncate 的 token/成本对比；
2. 工具执行后崩溃，resume 只执行一次；
3. 后台并发上限；
4. 429/529 的重试次数与退避上界。

## 三个实现点

### 1. Cache-Stable Context Compaction

- 冻结 `system + tools + pinned` 作为核心前缀，动态内容只追加在尾部；
- 超大 tool result 外置到 artifact，上下文保留指针和摘要；
- 只对旧轮次做结构化摘要，保留 `tool_use/tool_result` 配对与权限拒绝记录；
- 每轮记录 core/full prefix hash、cache hit/miss、token 和成本。

36 轮 Mock 对照（3 次中位数）：

| 策略 | 输入 token | 成本 | 成功率 |
| --- | ---: | ---: | ---: |
| full-history | 334,876 | $0.013760 | 100% |
| naive-truncate | 89,437 | $0.017879 | 0% |
| cache-stable | 48,192 | $0.002696 | 100% |

### 2. Crash-Consistent Resume

- SQLite WAL，6 张表，TX-1..TX-7 事务边界；
- 工具分成 `idempotent` / `keyed-idempotent` / `unsafe`；
- 先写 intent，再执行，再写 result；
- `unsafe` 工具崩溃/超时后只挂起 `waiting_human`，不自动重放。

F1–F9 故障注入（11 个用例）11/11 通过；按已测量/行为断言，文件工具重复副作用 0，丢失结果 0。

v0.6 另加**真实进程级崩溃**证据：真实 `SIGKILL` worker + 新 OS 进程 `cli resume`，
F5/F4c/F6 三类边界 × 5 次 = **15/15**，`dup=0 / lost=0 / orphan=0 / integrity ok`
（`docs/16-v0.6-real-crash-evidence.md`）。

### 3. Bounded Concurrency + Backoff

- `BackgroundTaskManager` 固定 worker 数 + 有界队列，并发不超过 `max_concurrency`；
- 后台命令独立进程组，取消/超时杀整组；
- 429/529 指数退避 + jitter，最大重试次数是硬上界，不会无限重试。

## 为什么不直接用 Temporal / DBOS / LangGraph

它们都是成熟的 durable execution / agent 框架；本项目**不是**新范式，也不宣称更好：

- **Temporal**：独立编排服务 + workers，靠 Event History replay 恢复；
- **DBOS**：库 + Postgres，从最后一个完成的 step 恢复；
- **LangGraph**：checkpointer 在每个 super-step 保存 graph state，配合 `interrupt()`。

本项目是单机 SQLite 的极小实现，只聚焦两件事：工具级副作用契约、prompt-cache-aware 压缩。
生产/分布式场景应直接使用上述成熟方案。差异表、官方来源与 12 条面试问答见
[mini-harness-docs · docs/15](https://github.com/fliu0068-cmyk/mini-harness-docs/blob/main/docs/15-comparison.md)。

## 常用命令

```bash
# 运行
PYTHONPATH=src .venv/bin/python -m mini_harness.cli run "..." \
  --strategy cache-stable --workdir . --db /tmp/demo.db --session-id demo --mock

# 恢复
PYTHONPATH=src .venv/bin/python -m mini_harness.cli resume demo --db /tmp/demo.db

# 统计
PYTHONPATH=src .venv/bin/python -m mini_harness.cli stats demo --db /tmp/demo.db
```

真实 API（可选）：设置 `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` / `MODEL_ID`，或写入 `.env`。

## 目录

```text
src/mini_harness/
  loop/       Agent 循环、LLM 适配、429/529 重试
  tools/      工具注册、内置文件/Shell 工具、后台任务
  hooks/      PreToolUse / PostToolUse / Stop
  context/    上下文压缩与 artifact 外置
  storage/    SQLite 持久化、状态机、checkpoint
  cli.py      run / resume / resolve / stats
scripts/demo.py               一键 demo
tests/                        pytest
benchmarks/                   可复现 benchmark
docs/                         核心设计/证据（评审、计划与历史见外部档案）
```

更多细节：

- 完整评审/计划/历史档案：<https://github.com/fliu0068-cmyk/mini-harness-docs>
- 设计边界：`docs/01-boundaries.md`
- 状态/事务：`docs/02-state-model.md`
- 工具契约：`docs/03-tool-contract.md`
- Benchmark：`docs/10-benchmark-report.md`
- 对标定位：[mini-harness-docs · docs/15](https://github.com/fliu0068-cmyk/mini-harness-docs/blob/main/docs/15-comparison.md)
- 真实崩溃证据：`docs/16-v0.6-real-crash-evidence.md`
- 最终评审：[mini-harness-docs · docs/13](https://github.com/fliu0068-cmyk/mini-harness-docs/blob/main/docs/13-g5-final-review.md)

## 已知边界

- `write_file` 恢复会比较执行前状态和当前状态；若发现冲突或旧账本缺少原始状态，则等待人工确认。探测与重放之间仍存在外部并发修改窗口；文件被外部改动后又恢复为原状态也无法识别，因此不保证并发场景下绝不覆盖。
- 恢复时的状态提示目前只验证了机制；尚无真实模型对照证明它能减少重复操作或提升任务完成率。
- Mock 不是真实模型；真实 API 只做小样本 smoke/对照。
- `idempotent` / `keyed-idempotent` 才承诺恢复时不重复副作用；`unsafe` 工具不承诺 exactly-once。
- harness 自身被 SIGKILL 时，OS 层子进程不在承诺范围。
- 只重试 429/529，其他 5xx/网络错误立即抛出。
- 单机单文件 SQLite，不是分布式存储。
- `naive-truncate` 是刻意设计的反例，不是推荐策略。

## License

未添加 LICENSE 文件；代码默认保留所有权利（all rights reserved），不授予复用/分发许可。  
可以阅读、学习和在面试中讨论；如需复用，请先联系作者。

## 状态

v0.6：67 个测试通过，demo 4/4，真实 SIGKILL 15/15，wheel 可安装（`pip install dist/*.whl`）。  
Release：[v0.6.0](https://github.com/fliu0068-cmyk/mini-harness/releases/tag/v0.6.0)（wheel + sdist）。  
CI：GitHub Actions（Python 3.11 / 3.12）跑测试、demo、benchmark、wheel 构建与安装 smoke。
这是一个学习/作品集项目，适合说明“我理解 Agent runtime 的哪些部分”，不代表生产可用。
