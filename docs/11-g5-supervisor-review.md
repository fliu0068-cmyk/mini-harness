# 11 · G5 独立监管终审（v0.5 README + Demo + Benchmark 汇总 + 收尾硬化）

> 评审者：G5 supervisor（独立于 v0.5 执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.5-benchmark-demo`
> 评审快照：HEAD `2c527f0`（`feat(v0.5): docs demo and hardening  gate: G5`）
> 对照基线：G4 终审 HEAD `20da0cb`（`docs/09`，G4.PASS）、G3 终审 HEAD `5aa3c49`（`docs/07`，G3.PASS）
> 评审日期：2026-12-08
> 评审方式：读 README / `docs/00-10` / `scripts/demo.py` / `tests/test_v05_hardening.py` + `git show 2c527f0` + 全量测试 + 一键 demo + 三个版本 benchmark 复跑 + **仓库外旧树对照**（`git archive 20da0cb` + HEAD 的 hardening 测试）
> 工作纪律：本轮只新增 `docs/11-g5-supervisor-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-10`、`README.md`；未 commit；不替执行者自证。

---

## 0. 结论

**CONDITIONAL PASS（G5 有条件通过，暂不宣布 G5.PASS）**

核心结果真实、可复现：`pytest` 66 passed、demo 4/4 PASS、v0.2/v0.3/v0.4 的**不变式与归档数字全部独立复现**，旧树回归测试确实在 v0.4 代码上失败（6 failed / 1 passed），v0.5 未越界改 G3/G4 核心、未改 storage/loop/context。没有发现伪造 benchmark 数字、没有把 Mock 宣称为线上缓存行为、没有夸大 exactly-once 范围。

但 G5 的验收条件是“端到端 demo 可复现；**文档与真实实测数据完全对齐**”（`docs/01` §3 v0.5 行）。独立复核发现 **4 类文档级不诚实/不可复现问题**（见 §4 Must），因此不能直接 PASS：

1. README 把故障矩阵的“同进程内重建 AgentHarness 实例”写成“**新进程** `resume`”——事实不成立；
2. README §5.1 标为“真实 Mock 输出示例”的 CLI 输出在 HEAD 上**不可复现**（hash/token 数与本机实跑不符，命令参数也未给全）；
3. v0.5 响应把 G4 评审的 **S5（内存有界）与 S6（测试覆盖缺口）混为一谈**，宣称“S5/S6 已修”，但 `docs/09` 的 S6 有 6 项建议入库的覆盖中只补了 2 项，其余仍只在一次性探针里；
4. `docs/00` §10.1 声称 C2/C4/C5 “均写入 README 已知边界”，实际上 C5（后台工具 schema description）没有写入 README。

这些 Must **全部是文档级修复**，不涉及 `src/`、测试或 benchmark 行为；修完并复核后可由 Lead 宣布 G5.PASS，不需要重开实现工作。

---

## 1. 环境与复现

系统 `python3` 为 3.9.6 且无 pytest；沿用前几轮评审使用的仓库外 venv（Python 3.12.16 / pytest 9.2.0 / Darwin 27.0.0），未在仓库内建 venv、未修改仓库：

```bash
VENV=/tmp/mh_g3_venv/bin/python
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

# 全量测试（独立复跑 4 次）
PYTHONPATH=src:. $VENV -m pytest -q

# 一键 demo（确定性 Mock；无网络、无 API key）
$VENV scripts/demo.py
$VENV scripts/demo.py --real-smoke   # 缺凭据应 SKIP，不应失败

# v0.2 / v0.3 / v0.4 benchmark
PYTHONPATH=src:. $VENV benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. $VENV benchmarks/bench_v02_summary_compaction.py
PYTHONPATH=src:. $VENV benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. $VENV benchmarks/bench_v04_concurrency_backoff.py

# 旧树对照（仓库外，不改仓库）
git archive 20da0cb | tar -x -C /tmp/mh_v04_old
cp tests/test_v05_hardening.py /tmp/mh_v04_old/tests/
cd /tmp/mh_v04_old && PYTHONPATH=src:. $VENV -m pytest -q tests/test_v05_hardening.py
```

开始时 `git status --porcelain` 为空；结束时仅新增本文件（untracked），无已跟踪文件改动；`git rev-parse HEAD` = `2c527f049af606e1130c9b133387da073da2b3cc`。

---

## 2. 独立复现证据

### E1 全量测试：66 passed（复跑 4 次，无 flaky）

```text
66 passed in 3.10s
66 passed in 3.07s
66 passed in 3.18s
66 passed in 4.19s
```

按文件收集条数：`test_cli.py` 3 + `test_context_compaction.py` 9 + `test_fault_injection_f1_f9.py` 14 + `test_g3_must_fixes.py` 6 + `test_mock_and_loop.py` 5 + `test_tools_and_hooks.py` 5 + `test_v04_background_concurrency.py` 7 + `test_v04_backoff.py` 10 + `test_v05_hardening.py` 7 = **66**，与 README “66 条”一致。测试不 import `AnthropicLLMClient`、无网络调用，符合“全部确定性 Mock”。

### E2 一键 demo：4/4 PASS、确定性、无网络/无 key

```text
$ /tmp/mh_g3_venv/bin/python scripts/demo.py      # 0.89s，exit 0
deterministic sections passed: 4/4
demo: PASS
```

- Section 1（v0.2 三组对照）数字与归档**逐项一致**：cache-stable `48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / broken 0`；
- Section 2（F5 崩溃→resume）：`crash injected=True`、崩溃后账本 `executing`、恢复后 `succeeded`、`write_file` 实际执行 **1 次**、`final_text=RESUME_DEMO_OK`、`integrity=ok`；
- Section 3a：`9/9` 成功，manager 峰值 `3 == max_concurrency`、子进程日志独立重算峰值 `3`；
- Section 3b：`max_retries=4` → provider calls `5`、retries `4`、jitter 带宽内、干净失败。
- 换 cwd 并用 `env -i` 最小环境复跑：仍 4/4 PASS（`scripts/demo.py` 用 `__file__` 定位仓库根，不依赖调用目录/环境变量）。
- 连续两次运行，除墙钟/`resume_ms` 外输出逐字节一致（脚本自身无随机输出）。
- `$VENV scripts/demo.py --real-smoke`：缺凭据时打印 `[SKIP] ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN not set`，**demo 仍 exit 0、4/4 PASS**——满足“缺凭据 SKIP 而非失败”。

### E3 v0.2 benchmark：两项均与 README / docs/10 / 归档逐位一致

```text
bench_v02_compaction（36 轮 × 3 策略 × 3 次）:
full-history   334,876 tok / 100.00% prefix / 95.27% hit / $0.013760 / 100% / 0 broken
naive-truncate  89,437 tok /  54.29% prefix / 33.52% hit / $0.017879 /   0% / 0 broken
cache-stable    48,192 tok / 100.00% prefix / 92.14% hit / $0.002696 / 100% / 0 broken / artifacts=4 / compactions 1/1/1

bench_v02_summary_compaction（artifacts=0，纯摘要）:
full-history   289,791 tok / 100.00% / 94.48% / $0.012509 / 100% / denial 100% / compactions 0/0/0
naive-truncate 127,520 tok /  22.86% / 18.24% / $0.030210 /   0% / denial   0% / compactions 26/26/26
cache-stable   100,918 tok / 100.00% / 79.52% / $0.008401 / 100% / denial 100% / compactions 5/5/5
```

与 `benchmarks/results/v02-compaction-report.md`、`docs/10` §2.1/§2.2、`README` §7 完全一致；-85.6% / -80.4% / -65.2% / -32.8% 等百分比复算无误。

### E4 v0.3 故障矩阵：11/11 PASS，不变式成立；resume 耗时存在正常抖动

独立复跑 4 次：**11/11 PASS（exit 0）**、`unsafe_auto_replays=0`、全部 `integrity_check=ok`、`dup/lost` 按 G3 已接受口径报 `N/A (0/11 measured)`。`docs/10` §6 #4 的 N/A 口径诚实，未把未测项写成 0。

`avg_resume_ms` 四次实测：**1.90 / 2.97 / 1.69 / 1.68 ms**（脚本排除 `resume_ms=0` 的 F8）。`README` §2/§7 与 `docs/10` §0/§3/§5 写“**≈1.6 ms**”，是归档单次值；量级正确但点值偏乐观，建议改为区间（见 §5 Should-1）。

### E5 v0.4 benchmark：连跑 3 次 Overall PASS，与归档一致

```text
A 20 命令 / max_concurrency=4：manager peak 4、child-log peak 4、peak == cap（v0.5 S7 硬断言）、START/END 20/20、20/20 成功
B 取消 4 × sleep 60：residual process groups 0、active workers 0、latency 0.005s
C 429/529 always-fail（max_retries=5）：calls 6 / retries 5 / sleep [0.4099, 0.5125, 1.275, 2.4464, 6.9459] / exhausted；529 flaky：calls 3 / retries 2 / success
D 背压（max_concurrency=2, max_pending=2）：12/12 完成、深度峰值 2、block=False 拒绝 1
```

三次复跑墙钟 **0.844 / 0.867 / 0.885 s**；`docs/10` §4 A 写“0.88–0.98 s”，`docs/09` 记录 0.837–0.98 s——属同一抖动带，不构成虚假，但 `docs/10` 的区间应放宽（§5 Should-1）。

### E6 旧树回归有效性：6 failed / 1 passed，S1 失败原因与文档一致

`git archive 20da0cb`（v0.4 HEAD）+ 当前 `tests/test_v05_hardening.py`：

```text
6 failed, 1 passed in 0.97s
FAILED test_submit_shutdown_race_never_strands_pending_task
FAILED test_bash_cancel_returns_settled_terminal_status
FAILED test_backpressure_rejection_is_notified_and_retrievable
FAILED test_retained_tasks_and_completions_are_bounded
FAILED test_default_retention_keeps_completed_tasks
FAILED test_cli_rejects_invalid_v04_arguments
```

S1 的单测在旧树上**重复 3 次均失败**，失败断言正是文档写的 `task stranded in 'pending'`。这证明 v0.5 的 S1/S3/S4/S5/CLI 回归测试不是“测试绿但漏洞仍在”。（唯一在旧树上也通过的是 `test_shutdown_is_idempotent_and_rejects_late_submit`，与“6 failed / 1 passed”的声明一致。）

### E7 CLI 与 README §5.1 示例对照（发现不一致，见 §4 Must-2）

按 README §5.1 的命令/参数在当前 HEAD 实跑：

```text
实际：turn=1 core_hash=24eafd65 in_tok=549 ...
      turn=2 core_hash=24eafd65 in_tok=606 ...
      session_id=readme_demo status=completed turns=2 total_in=1155 total_out=44 cache_hit_rate=47.53% total_cost_usd=0.000204
README 示例：core_hash=baeba2c4；in_tok=548 / 601；total_in=1149；cache_hit_rate=47.69%；total_cost_usd=0.000202
```

`core_prefix_hash = system + tools + pinned`。v0.5 提交把 `bash_cancel` 的 description 改长（`git show 2c527f0 -- src/mini_harness/tools/background.py` 可见），tools schema 进入 core prefix；再叠加 turn 2 的 glob 结果会随工作区文件数变化，说明该示例**至少不是当前树 + §5.1 文档命令的产物**（示例里的 `session_id=readme_demo` 也与 §5.1 命令的 `--session-id demo` 不一致），属开发中间态/旧工作区残留输出。

### E8 CLI 其余契约（与 docs/04 / README 一致）

- `run --mock --strategy cache-stable`：2 轮完成、退出码 0、每轮字段与汇总字段齐全；
- `stats --mock-demo`：输出 10 列（`strategy | runs | median_in_tok | prefix_stable_rate | cache_hit_rate | median_cost_usd | success_rate | broken_pairs | dup_side_effects | lost_results`），`dup/lost` 为 `N/A`；
- `resume demo --db ...`：打印 `loaded_checkpoint_seq/replayed_events/pending_tool_calls/unknown_unsafe_calls/resume_ms`，退出码 0；
- 非法 v0.4 参数：`mini-harness run task --max-concurrency 0` → argparse 报错、**exit 2**（C1 真实生效）。

### E9 版本边界：未越界、未改坏 G3/G4

- `git diff --stat 20da0cb..2c527f0 -- src/` 只有 `src/mini_harness/cli.py`（+65/-6，纯参数校验）与 `src/mini_harness/tools/background.py`（+128/-23，S1/S3/S4/S5/S6 硬化）；**`storage/`、`loop/`、`context/`、`tools/builtins.py` 零改动**；
- 没有新增计划外功能；`stats()` / `drain_completions()` 属于 S5/S6 有界化的必要 API，不是新特性；
- G2 两项数值逐位一致；G3 F1–F9 11/11；G4 benchmark 连跑 3 次 PASS —— 未改坏前序 Gate。

---

## 3. 重点审查项逐条回答（任务 B1–B6）

### B1 README 是否准确（定位 / 安装 / CLI / 指标 / 已知边界）

**基本准确，但有 4 处不实/过期/缺失内容**（详见 §4）：

- 定位诚实：明确“不是新 Agent 框架、LCC 启发”、“明确不做 GUI/Teams/Cron/SSH/中间件”；
- 指标真实：v0.2/v0.3/v0.4 表内**所有 benchmark 数字与实跑一致**，`Mock 数据不等于线上 provider 行为` 写进了 §7；
- 已知边界覆盖了 unsafe/exactly-once、SIGKILL 孤儿、429-529 范围、Mock vs 真实、单机 SQLite、naive-truncate 反例、`ToolSpec.timeout_s`、单机实测等——**但不含 C5（后台工具 schema description）**，与 `docs/00` §10.1 的“均写入”不符；
- 不准确处：①“新进程 resume”；②§5.1 示例输出不可复现；③S5/S6 行把 `docs/09` 的 S6（测试覆盖）错写成“无界增长”；④§9 已知边界缺 C5。

### B2 demo 是否真的一条命令可跑、无网络、输出与文档一致、缺凭据 SKIP

**成立**（E2）：`.venv/bin/python scripts/demo.py` / `python3 scripts/demo.py` 一条命令 ~0.9s 跑完 4/4；确定性 Mock、无网络、无 API key；`env -i` 与换 cwd 仍通过；`--real-smoke` 缺凭据 SKIP 且不拖垮 demo。与 `docs/00` §10.1 G5 描述、`README` §6、`docs/10` §5 一致。

一个小问题：README §6 写 `python scripts/demo.py`，本机 `PATH` 上没有 `python`（只有 `python3`/venv），照抄会 `command not found`；`docs/10` 用的 `.venv/bin/python` 是稳的（§5 Should-2）。

### B3 docs/10 汇总是否正确、方法可复现、边界诚实、与 G2/G3/G4 归档一致

**成立**（E3/E4/E5）：数据来源标注为“`benchmarks/results/` 归档 + 本轮实跑”，四张表与归档逐项一致；复现命令可执行；§6 七条诚实边界（Mock vs 真实、单机单次、naive 反例、N/A 口径、SIGKILL、429/529、benchmark≠测试）与实现一致，未见伪造/估算数字。

保留意见：v0.3 resume 点值 `≈1.6 ms` 与独立复跑 1.68–2.97 ms 有差（§5 Should-1）；`docs/10` §2.3 真实 API 表 naive `turns=4` 与标题“5 轮”未说明（§5 Should-3）；真实 API 三组数字本环境无凭据/网络，未独立复跑，只能核对“与归档一致、docs/10 未夸大其用途”，未发现造假迹象。

### B4 v0.5 Should 修复是否真实闭环

| 项 | 独立判断 | 证据 |
| :--- | :---: | :--- |
| **S1** submit/shutdown TOCTOU | **真实闭环** | lifecycle in-flight 计数 + 旧树单测 3 次稳定 `task stranded in 'pending'`，当前树通过 |
| **S2** 429/529 文案 | **闭环（文档）** | `docs/00` §10.1 / `docs/08` §2.3 / README §9-3 均披露 `ServiceUnavailableError` 类名回退 |
| **S3** `bash_cancel` 终态 | **真实闭环** | 工具内 bounded `collect`，返回 `status=<final> cancel_requested=<bool>`；新单测在旧树失败、当前树通过 |
| **S4** 背压拒绝通知 | **真实闭环** | `_notify_completion_locked` 覆盖拒绝路径，`wait_for_any` 可见；新单测旧树失败 |
| **S5** `_tasks`/`_completions` 有界 | **真实闭环** | `max_retained_tasks` + prune + `drain_completions()` + `stats()`，单测旧树失败、当前树通过 |
| **S6** 测试覆盖缺口 | **未真实闭环，且被错标** | `docs/09` §5.6 列 6 项；v0.5 只新增“shutdown 后 submit”“bash_cancel 输出语义”2 项 pytest；“超时进程组残留 / 重复·终态 cancel / `bash_background`+SQLite 崩溃不重放 / 旧 schema 逐字节”仍只在 G4 探针（`docs/09` S2b/S3/S13/S14），仓库测试未覆盖。README/docs/00 却把它写成“S5/S6 `_tasks`/`_completions` 无界增长 已修复” |
| **S7** benchmark 硬断言 | **真实闭环** | benchmark A + `test_v04_background_concurrency` 均断言 `peak == max_concurrency`，串行实现会 FAIL |
| **S8** timeout 口径 | **闭环（文档）** | `docs/08` §1.7 明确区分工具级崩溃/超时 vs 后台任务自身 timeout |
| **C1** CLI 校验 | **真实闭环** | argparse type 校验，非法值 exit 2；新单测旧树 `DID NOT RAISE`、当前树通过 |

结论：S1/S3/S4/S5/S7/C1 是**真实修复 + 可失败回归**；S2/S8 是文档收敛；**S6 是本次唯一的“宣称闭环但不闭环”**，且被错误归并到 S5（见 §4 Must-3）。

### B5 是否越界新增功能、是否改坏 G3 resume / G4 并发退避

**未越界、未改坏**（E9）：src 仅 cli.py（校验）与 background.py（硬化）；storage/loop/context/builtins 未动；66 tests、F1–F9 11/11、v0.4 benchmark 3/3 PASS、G2 两项数值逐位一致。background.py 的改动限定在 lifecycle 等待、完成通知、保留窗口、取消 settle、benchmark 硬断言，均属 S1/S3/S4/S5/S6/S7 范围。

### B6 是否存在“测试全绿但文档/边界不诚实”

**存在，但集中在文档层**：测试与 benchmark 本身诚实（E1–E6）；不诚实点在 README/docs/00 的 4 处表述（§4），不影响代码不变式，但恰好击中 G5 的验收面（文档对齐/可复现）。

---

## 4. Must（阻塞 G5 PASS；全部为文档级，不需改 `src/`）

### M1 README “新进程 `resume`”与实现不符

- 位置：`README.md:55`。
- 事实：`benchmarks/bench_v03_fault_matrix.py` 在**同一 Python 进程内**用 `FaultInjector` 抛 `SimulatedCrashError`，随后新建 `AgentHarness(...).resume(...)`；该脚本不 import、也不使用 `subprocess`/`multiprocessing`。`docs/10:104` 自己写的是“模拟 SIGKILL 后**新实例** resume”，是准确的；README 升格成“新进程”即不实。
- 要求：改为“同进程内重建实例（模拟进程崩溃）”，或真的用子进程跑一遍再写“新进程”。二者选一，不许保留现文案。

### M2 README §5.1 “真实 Mock 输出示例”不可复现

- 位置：`README.md:151-157`。
- 事实（E7）：按 §5.1 命令/参数实跑为 `core_hash=24eafd65`、`in_tok=549/606`、`total_in=1155`、`total_cost=0.000204`；README 写 `baeba2c4`、`548/601`、`1149`、`0.000202`。v0.5 改过 `bash_cancel` 工具描述（core prefix 内容变化），且 turn 2 的 glob 结果会随工作区文件数变化——该示例不是 HEAD + 文档命令可复现的输出；示例中的 `session_id=readme_demo` 也与命令里的 `--session-id demo` 不一致。
- 要求：用 HEAD 实跑结果替换，并给出**完整可复制命令**（prompt、`--strategy`、`--workdir`、`--session-id`、`--mock` 全写出来）；或者不写具体 hash/token、明确标为“示意输出（数值随工作区文件变化）”。不得继续标“真实输出”却不可复现。

### M3 S5/S6 归类错误 + S6 未闭环

- 位置：`README.md:276`、`docs/00-supervisor-review.md:655`、`docs/00:574`、`docs/00:15`。
- 事实：`docs/09` §5 的 S6 是**测试覆盖缺口（Gate 证据应入库）**，列了 6 项；S5 才是内存增长。v0.5 把两者合并写成“`_tasks`/`_completions` 无界增长 已修复”，并把“6 failed / 1 passed”中 `_bounded` 单测的失败当作 S6 闭环证据。实际只补了 2/6（shutdown 后 submit、`bash_cancel` 输出语义），其余 4 项仍只在 G4 `/tmp` 探针。
- 要求：拆开编号、按 `docs/09` 原义写；S6 要么补 pytest（推荐至少补“超时进程组残留”“重复/终态 cancel”两条最便宜且确定性高的），要么显式写“S6 仍为 probe-only，书面接受，不阻塞 G5”。不许再写“S5/S6 已修”。

### M4 C2/C4/C5 “均写入 README”不成立

- 位置：`docs/00-supervisor-review.md:659`、`README.md:280`。
- 事实：README §9 已知边界含 C4（`ToolSpec.timeout_s`，第 7 条）与 C2（单机/墙钟，第 10 条），**不含 C5**（`bash_background`/`bash_collect` schema 缺 description/参数说明）。README 表格行虽写了“C2/C4/C5 … 见上”，但“上”文没有 C5。
- 要求：在 README §9 增加 C5 一条（“后台工具 schema 的 description/参数说明可读性未打磨，非正确性问题”），或把 `docs/00` 的“均写入”改成“C2/C4 写入 README，C5 书面接受于本回应”。

> 以上 4 项修完，G5 的“文档与真实实测数据完全对齐”条件即满足；**无需重跑 benchmark，只需重跑 pytest + demo 确认文档改动未带入代码变化**。

---

## 5. Should（建议在 G5 收口前顺手改；不阻塞代码正确性）

1. **计时点值改区间**：`README` §2/§7 与 `docs/10` §0/§3/§5 的“平均 resume ≈1.6 ms”建议改为“≈1.7 ms（实测 1.68–2.97 ms，单机抖动）”；`docs/10` §4 A 的墙钟“0.88–0.98 s”建议改为“≈0.84–0.98 s”。归档 per-case resume 值建议注明“来自 G3 归档表”。
2. **README §6 命令可移植性**：`python scripts/demo.py` 在本机不存在 `python` 命令；建议写 `.venv/bin/python scripts/demo.py`（或 `python3`），并在 §4 注明“需 Python 3.11+，本机系统 python3 为 3.9 时请用 python3.12 建 venv”。
3. **真实 API 表脚注**：`docs/10` §2.3 标题“5 轮”但 `naive-truncate` 行 `turns=4`；加一句“naive-truncate 因头部截断提前结束于第 4 轮”。
4. **README 文档索引补全**：§10 索引表遗漏 `docs/05/06/07/09`（架构树里有 07/09），建议补齐，避免“文档索引不可信”的观感。
5. **demo §3a 标题去掉未演示的能力**：标题写“structural cap + bounded backpressure”，但 `max_pending=16`、9 个任务，整个 demo 没有触发一次背压拒绝；建议标题只写 concurrency cap，或补一个 `block=False` 拒绝的小断言（不改 src，只改 demo）。
6. **`docs/10` §3 F3 的 tool_class**：docs/10 写 `keyed-idempotent`，归档报告该格为 `-`；以脚本为准补注一句即可。

---

## 6. Could（可选，不阻塞）

1. 把 G4 探针里 4 条 S6 缺口中最有价值的“超时进程组残留”“重复/终态 cancel”固化为 pytest（与 §4 M3 的补测试建议合并即可，成本低）。
2. `pyproject.toml` 版本仍是 `0.1.0`，而 README 说“当前版本 v0.5”；可改为 `0.5.0`（不影响 Gate，但对外展示一致性更好）。
3. README §5.1 CLI 示例补 `--strategy` 之外的 `--max-turns` 等默认值说明，减少“为什么我只跑 2 轮”的疑问。

---

## 7. G5 Gate 逐项对照

| G5 验收（`docs/00` §6 / `docs/01` §3 / 用户任务） | 结论 | 依据 |
| :--- | :---: | :--- |
| README 存在且覆盖定位/架构/安装/CLI/指标/边界 | **通过（有 Must 修正）** | `README.md` 303 行；M1–M4 为文字修正 |
| 一键 demo 可复现、确定性、无网络/无 key | **PASS** | E2：4/4、0.89s、`env -i`/换 cwd 通过 |
| `--real-smoke` 缺凭据 SKIP 而非失败 | **PASS** | E2：`[SKIP]` + demo 仍 exit 0 |
| benchmark 汇总（v0.2/v0.3/v0.4）与归档/实跑一致 | **PASS** | E3–E5：v0.2 逐位一致；v0.3 不变式一致（计时抖动）；v0.4 不变式一致 |
| 方法可复现 | **PASS** | `docs/10` §1 命令均可执行（`.venv/bin/python` 路径） |
| 已知边界诚实 | **CONDITIONAL** | 边界本身诚实；M1/M3/M4 是表述不实 |
| v0.5 未越界、未改坏 G2/G3/G4 | **PASS** | E9 |
| 旧树回归测试真实可失败 | **PASS** | E6：6 failed / 1 passed，S1 3 次稳定失败 |
| 文档与真实实测数据完全对齐 | **CONDITIONAL** | M2 示例不可复现；计时点值偏乐观 |
| 不伪造指标 / 不把 Mock 说成生产 | **PASS** | E3–E5、`docs/10` §6；未发现伪造或 Mock→生产的越界表述 |

**综合：CONDITIONAL PASS。** 代码与证据链足以支撑“工程正确性”的对外讲述；文档层 4 处不实必须先修，才满足最终门禁的字面条件。

---

## 8. 是否可以对外展示 / 投递

- **内部评审/面试前自用**：可以。证据链完整：66 tests、demo 4/4、F1–F9 11/11、v0.4 并发/退避不变式、G2 数字逐位可复现、旧树对照能证明测试有效。
- **对外展示 / 简历投递 / 发给面试官**：**暂缓，先修 M1–M4**。原因不是数据假，而是 README 里有 4 处“细看会被追问”的表述：①“新进程”会被问“怎么起子进程的”；②示例 hash 对不上会被认为编造；③“S5/S6 已修”会被对照 `docs/09` 发现 S6 未闭环；④“C5 已写入 README”会被指没写。这 4 点修完（纯文档），**可以对外展示**；核心 benchmark 数字与 demo 不需要改。
- 不应对外的说法：不要写“G5 已 PASS/项目已收尾”，本文件结论是 **CONDITIONAL PASS**，G5.PASS 需 Lead 在 Must 修复后另行记录。

---

## 9. 下一步只做什么

1. **只改文档，不改 `src/`/`tests/`/`benchmarks` 的行为**：
   - `README.md`：M1（第 55 行“新进程”）、M2（151–157 行示例重跑替换 + 补全命令）、M3（第 276 行 S5/S6 拆开）、M4（第 280 行/已知边界补 C5）；顺手做 Should-1/2/4。
   - `docs/00-supervisor-review.md`：仅修 §10.1 的 G5 回应中 S5/S6 与 C2/C4/C5 措辞（这是执行 Agent 被允许更新的“状态/证据/回应”区，不改评分/P0/Gate 结果）。
   - `docs/10-benchmark-report.md`：Should-1/3 的计时区间与真实 API 轮数脚注。
   - `scripts/demo.py`：仅把 §3a 标题改准确或补一个背压拒绝断言（Should-5，可选）。
2. **验证（修完后）**：重跑 `PYTHONPATH=src:. pytest -q` 必须仍 66 passed；`scripts/demo.py` 必须仍 4/4 PASS；确认 `git diff` 无 `src/` 行为改动。无需重跑三个 benchmark（文档改动不触碰数据）。
3. **由 Lead 复核 Must 是否全部关闭**，再在 `docs/00` 状态表/`README` 版本行写 **G5.PASS**；执行 Agent commit message 建议 `docs: fix G5 review findings  gate: G5`。
4. **不要做**：不新增功能、不改 G3 resume/G4 并发语义、不把 S6 的“探针证据”删掉充数、不为了示例好看手改 hash/token。

---

## 10. 监管变更记录

- 2026-12-08：新增本文件。独立复核 HEAD `2c527f0`：**CONDITIONAL PASS**。核心证据全部复现（66 tests、demo 4/4、F1–F9 11/11、G2 两项逐位一致、v0.4 不变式一致、旧树 6 failed/1 passed），未发现伪造 benchmark 或 Mock→生产越界；但 README 的“新进程 resume”、不可复现的 CLI 示例、S5/S6 错标 + S6 未闭环、C2/C4/C5 表述不实，共 4 项 Must（均为文档级）阻塞 G5.PASS。其余 Should/Could 不阻塞。
