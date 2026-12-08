# 17 · G6 独立监管评审（v0.6 真实崩溃证据 / 对标定位 / 工程门面）

> 评审者：G6 supervisor（独立于 v0.6 执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.6-credibility`
> 评审快照：HEAD `f9a4c18`（`docs: record v0.6 CI run evidence  gate: G6`，已 push）
> 关键提交：`78b43a7`（v0.6 规划）/ `92c89bc`（v0.6 实现）/ `f9a4c18`（CI 证据）
> 对照基线：G5 终审 HEAD `5336475`（`docs/13`，G5.PASS）
> 评审日期：2026-12-08
> 评审方式：读 `docs/14` / `docs/15` / `docs/16` / README / CHANGELOG / CI + `git show 92c89bc`、`git show f9a4c18` + 全量测试 + demo + **独立复跑 3 次真实 SIGKILL** + **仓库外独立进程级探针** + v0.2/v0.3/v0.4 回归 + **从 `git archive f9a4c18` 干净树独立 build/安装 smoke** + **`gh` 核对远端 CI run** + 逐条核对 `docs/15` 官方引用
> 工作纪律：本轮只新增 `docs/17-g6-supervisor-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-16`、`README.md`、CI；未 commit；不替执行者自证。

---

## 0. 结论

**PASS（G6 通过；3 个 P0 的核心交付与"真实证据"要求均独立复现）**

| P0（`docs/14`） | 判定 | 独立证据摘要 |
| :--- | :---: | :--- |
| **P0-1 真实进程级崩溃证据** | **PASS** | 真实 `os.kill(SIGKILL)` 子进程（`waitpid rc=-9` 15/15）+ **新 OS 进程** `cli resume`（pid 均不同 15/15）；3 次独立复跑均 15/15、`dup=0/unsafe_replay=0/lost=0/integrity ok=15/15/orphan=0/retries=0`；仓库外独立探针（不 import 该 benchmark）逐场景重现 r1/r2/r3 行为 |
| **P0-2 对标与定位** | **PASS** | `docs/15` 9 个维度、12 条问答；9 条官方 URL 全部 HTTP 200；逐条抽查 Temporal/DBOS/LangGraph 的事实声明可在官方文档找到对应表述（含 Temporal 原句、DBOS per-step 写成本模型、LangGraph super-step/pending writes/durability 模式）；无"首个/独创/优于"等正向过度承诺 |
| **P0-3 工程门面** | **PASS（License pending）** | 远端 CI run `48067500490`（`92c89bc`）与 HEAD run `48067788866`（`f9a4c18`）py3.11/py3.12 均 **success**（含 v0.6 real-kill、build+twine、干净 venv 安装 smoke）；从干净 `git archive` 独立 build 出 sdist+wheel、`twine check` PASSED、新 venv 安装后 `--version=0.6.0`、`stats/run` exit 0；版本 5 处一致 0.6.0。**LICENSE 未加（用户待确认，未伪造已闭环）；v0.6.0 tag/GitHub Release 未建（执行者明确留待 G6 后 Lead 收尾）** |

**核心判断：**

- 真实崩溃证据是**真的**：父进程真实 `SIGKILL`、子进程 `waitpid rc=-9`、resume 由**另一个 OS 进程**通过真实 CLI 完成；暂停点只在 `benchmarks/v06_crash_worker.py` 的测试子类中，`src/` 无 `pause` hook、恢复状态机零改动。
- 对标文档**客观、有官方出处、不过度承诺**；README 仍为 145 行（≤150），无正向 SOTA/首个/独创表述。
- CI、wheel 构建与干净安装**均独立复验**，不是只读执行者报告。
- **剩余 Must（G6 证据/表述层）：无。**
- 两项**明确未闭环、且未被伪装成已闭环**的事项按任务要求单列：**LICENSE 待用户决策**；**v0.6.0 tag/GitHub Release 待 Lead 在 G6.PASS 后收尾**。这两项不影响 G6 的"真实证据/可信度/可安装门面"结论，但在对外"发布/release"表述前必须落实。

---

## 1. 环境与独立复现

```bash
VENV=/tmp/mh_g3_venv/bin/python          # Python 3.12.16 / pytest 9.2.0（仓库外 venv）
NEW=/tmp/mh_g6_venv                      # 本轮独立 build venv
INSTALL=/tmp/mh_g6_install               # 本轮干净安装 venv（Python 3.12.16）
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

# 全量测试（复跑 2 次）
PYTHONPATH=src:. $VENV -m pytest -q

# demo
$VENV scripts/demo.py

# v0.6 真实 SIGKILL（独立复跑 3 次；一次带 --report 到 /tmp）
PYTHONPATH=src:. $VENV benchmarks/bench_v06_real_sigkill.py
PYTHONPATH=src:. $VENV benchmarks/bench_v06_real_sigkill.py --report /tmp/g6_report_check.md

# 回归
PYTHONPATH=src:. $VENV benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. $VENV benchmarks/bench_v02_summary_compaction.py
PYTHONPATH=src:. $VENV benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. $VENV benchmarks/bench_v04_concurrency_backoff.py

# 干净树独立 build + 干净 venv 安装 smoke（不在仓库内 build，不弄脏工作区）
git archive f9a4c18 | tar -x -C /tmp/mh_g6_build
cd /tmp/mh_g6_build
$NEW/bin/python -m build --outdir /tmp/g6_dist
$NEW/bin/python -m twine check /tmp/g6_dist/*
$NEW/bin/python -m venv /tmp/mh_g6_install
/tmp/mh_g6_install/bin/pip install /tmp/g6_dist/mini_harness-0.6.0-py3-none-any.whl
/tmp/mh_g6_install/bin/mini-harness --version
/tmp/mh_g6_install/bin/mini-harness stats --mock-demo
/tmp/mh_g6_install/bin/mini-harness run "sanity" --strategy cache-stable --workdir /tmp \
  --db /tmp/g6_inst.db --session-id g6_inst --mock

# 远端 CI（gh 已登录；不是只看执行者报告）
gh run view 48067500490 --json headSha,headBranch,status,conclusion,jobs
gh run view 48067788866 --json headSha,headBranch,status,conclusion,jobs
```

本轮开始/结束时 `git status --porcelain` 均为空（除新增本文件），HEAD = `f9a4c18`，与 `origin/feat/v0.6-credibility` 一致。

---

## 2. P0-1：真实 SIGKILL 证据（独立验证，非报告转述）

### 2.1 代码审计：确实是 OS kill + 新 OS 进程，不是 in-process FaultInjector

- `benchmarks/bench_v06_real_sigkill.py`：父进程 `subprocess.Popen` 启动 worker；`os.kill(proc.pid, signal.SIGKILL)`；`proc.wait()` 断言 `returncode == -9`；随后 `subprocess.Popen([sys.executable, "-m", "mini_harness.cli", "resume", ...])` 作为**新进程**执行恢复，并断言 `resume_proc.pid != proc.pid`。
- worker `benchmarks/v06_crash_worker.py`：`PausingStore(SQLiteStore)` 仅在 worker 本地覆写 `tx6_record_tool_result` / `tx7_save_checkpoint`（在真实事务方法体**之前**写 READY + sleep），`src/mini_harness/` **未改**；r2 的 `bash` 子进程先产生副作用再 `sleep 60`，父进程轮询到副作用后 kill，并 `killpg` 清理孤儿。
- 计数口径写在磁盘：worker 在每次 handler 执行前 `append+fsync` 执行日志，父进程在 kill + resume 后统计真实执行次数（`dup_side_effects`/`unsafe_auto_replays` 不是内存计数）。
- 与 in-process F1–F9 明确分开：`docs/16` §5 写"互补、不替代、不混报"；`docs/10` 的 F1–F9 未被重写或包装。

### 2.2 独立复跑 3 次：均 15/15 PASS、retries=0

```text
run1: pass=15/15 sigkill_confirmed=15 restart_new_pid=15
      dup_side_effects=0 unsafe_auto_replays=0 lost_results=0 integrity_ok=15/15 orphan_processes=0 retries=0
      Resume latency (ms): min 57.234 / median 59.431 / max 117.15
run2: 同上 15/15；latency min 56.459 / median 59.734 / max 119.681
run3: 同上 15/15；latency min 57.688 / median 59.477 / max 111.414
exit code 均为 0；--report 模式额外写出含 15 行逐案证据的 Markdown
```

逐案输出（run1 截取）显示每行 `killed pid`、`waitpid rc=-9`、`resumed pid`（不同）、scenario 状态、exec count、integrity、retries；15 行无 FAIL、无 `retries>0`。归档 `benchmarks/results/v06-real-sigkill-report.md` 与 `docs/16` 的四项汇总一致（resume µs 级差异属单机抖动，不算伪造；归档还保留了 111 ms 离群值，未挑最好一次）。

### 2.3 仓库外独立探针（不 import benchmark 逻辑）

我另写 `/tmp/probe_g6_real_kill.py`：直接用 `subprocess.Popen` 起 worker、等 READY、自己 `os.kill(pid, SIGKILL)`、自己起 `-m mini_harness.cli resume`、直接查 SQLite/文件。三场景结果：

| 场景 | worker 被 kill 前存活 | wait rc | resume pid 不同 | 恢复后关键状态 | 结果 |
| :--- | :---: | :---: | :---: | :--- | :---: |
| r1（F5-real） | true | **-9** | true | `tool_calls.status=succeeded`、`attempt_count=1`、文件内容=payload、`write_file` 执行 1 次 | PASS |
| r2（F4c-real） | true | **-9** | true | `tool=unknown`、`session=waiting_human`、resume rc=3、副副作用行=1、`bash` 执行 1 次、shell 组已清理 | PASS |
| r3（F6-real） | true | **-9** | true | `session=completed`、checkpoint=1、`llm_response` 事件=1、`final_text` 保留 | PASS |

每案 `PRAGMA integrity_check = ok`；汇总 `INDEPENDENT_PROBE: PASS`。这证明证据不是只靠 benchmark 自己的断言"自证"。

### 2.4 孤儿 / 重复 / 丢失 / integrity

- 三次 benchmark + 独立探针结束后 `ps` 检查无残留 `v06_crash_worker` / `sleep 60` / `cli resume` 进程；无 `/tmp/mh_v06_sigkill_*` 残留目录。
- r2 的 shell/sleep 由父进程 `killpg` 清掉（benchmark 与独立探针均验证 `_pid_alive` 为 false）。
- r1 `dup_side_effects=0`（handler 磁盘日志只 1 行）；r2 `unsafe_auto_replays=0`（bash 只执行 1 次、不自动重放）；r3 不重复调 LLM（`llm_response` 事件恰 1 条）、`final_text` 不丢。

**P0-1 判定：PASS。**

---

## 3. 回归证据（全量独立跑）

### E1 pytest：67 passed（2 次）

```text
67 passed in 5.11s
67 passed in 5.01s
```

按文件条数：`3+9+14+6+5+5+7+10+7+1 = 67`（前 66 条与 G5 一致，`test_v06_real_sigkill.py` 1 条为 v0.6 新增真实 SIGKILL 回归）。pytest 中该条会启动真实子进程 + SIGKILL + 新进程 resume（POSIX），非 POSIX 明确 skip。

### E2 demo：4/4 PASS

```text
deterministic sections passed: 4/4
demo: PASS   (exit 0)
```

### E3 既有 benchmark：exit code 0，数字与归档一致

| 脚本 | 关键数字 | exit |
| :--- | :--- | :---: |
| `bench_v02_compaction` | full 334,876/$0.013760；naive 89,437/$0.017879；cache-stable 48,192/$0.002696、hit 92.14%、artifacts=4、compactions 1/1/1 | 0 |
| `bench_v02_summary_compaction` | cache-stable 100,918/$0.008401、hit 79.52%、compactions 5/5/5 | 0 |
| `bench_v03_fault_matrix` | 11/11、unsafe replay 0、avg_resume 1.58 ms、integrity ok（dup/lost 仍按已接受口径 N/A） | 0 |
| `bench_v04_concurrency_backoff` | Overall PASS、manager peak 4 / child-log peak 4、cancel residue 0、calls 6 / retries 5 | 0 |

与 `docs/10`、`README`、`benchmarks/results/` 归档一致，**未因 v0.6 改动退化**。

---

## 4. P0-3：构建 / 安装 / CI（独立复验）

### E4 干净树 build + twine + 新 venv 安装 smoke

从 `git archive f9a4c18`（不含本地 `dist/`、`.venv/`）独立构建：

```text
BUILD_EXIT=0
Successfully built mini_harness-0.6.0.tar.gz and mini_harness-0.6.0-py3-none-any.whl
twine check:
  Checking mini_harness-0.6.0-py3-none-any.whl: PASSED
  Checking mini_harness-0.6.0.tar.gz: PASSED
```

全新 venv（Python 3.12.16）安装 wheel：

```text
import mini_harness; __version__ = 0.6.0
importlib.metadata.version('mini-harness') = 0.6.0
mini-harness --version      -> mini-harness 0.6.0 (exit 0)
mini-harness stats --mock-demo -> exit 0（输出 10 列表格）
mini-harness run ... --mock   -> exit 0（2 轮 completed）
```

wheel 内容只含 `mini_harness/` 与 dist-info（无 tests/benchmarks/demo 被打进包）；`dist/`、`build/`、`*.egg-info/` 均被 `.gitignore` 忽略，工作区保持干净。

### E5 版本一致性（5 处，0 冲突）

| 位置 | 值 |
| :--- | :--- |
| `pyproject.toml` | `version = "0.6.0"` |
| `src/mini_harness/__init__.py` | `__version__ = "0.6.0"` |
| CLI `--version` | `mini-harness 0.6.0` |
| README badge/status | `version-0.6.0` / 状态写 v0.6 |
| CHANGELOG | `## 0.6.0` |
| 安装后 wheel metadata | `0.6.0` |

### E6 远端 CI：独立用 `gh` 核对，green

```text
run 48067500490  headSha 92c89bc  branch feat/v0.6-credibility  push  conclusion success
  - test (py3.11): success，全部步骤 success（pytest / demo / 4 benchmark / v0.6 real SIGKILL /
    build + twine check / clean-venv wheel install smoke）
  - test (py3.12): success，全部步骤 success
run 48067788866  headSha f9a4c18（当前 HEAD）  conclusion success
  - test (py3.11): success；test (py3.12): success
```

即 **当前 HEAD 本身在远端 CI 全绿**（不仅是执行者引用的 `92c89bc` run）。CI 配置与 `docs/14` 建议一致：Python 3.11/3.12、`pip install -e ".[dev]"`、pytest、demo、4 个既有 benchmark、v0.6 real-kill、`python -m build` + `twine check`、干净 venv 安装 wheel 并 smoke；`permissions: contents: read`；push 到 `main`/`feat/**` 与 PR 均触发。

本地等价 CI 亦全部通过（见 E1–E4），CI 不依赖未提交文件（`git archive` 树可独立 build）。

---

## 5. P0-2：对标文档与 README（事实抽查 + 过度承诺扫描）

### E7 `docs/15` 客观性

- 9 个维度（形态/持久化单元/恢复模型/副作用/人类介入/上下文缓存/并发队列/运维可观测/适用边界），12 条面试问答；
- 9 个官方 URL 全部 HTTP 200（2026-12-08 访问），来源为 `docs.temporal.io` / `docs.dbos.dev` / `docs.langchain.com`；
- 独立抽查事实（非只抄表格）：
  - Temporal Activity **幂等建议**与"completed 后 replay 不重复执行、但可能被执行多次"：在 <https://docs.temporal.io/activity-definition.md> 找到原句 *"Temporal guarantees that the Activity will be observed as completed exactly once. However, the Activity may be executed multiple times..."*，与 `docs/15` §3.1 引用一致；
  - Temporal Event History **replay**：<https://docs.temporal.io/workflows.md> 明确 *"replays the Event History step by step, and uses that history to guide the code back to the exact state as before"*，与 `docs/15` "从头 replay" 一致；
  - DBOS **Postgres-backed 库 + 从最后完成 step 恢复**：<https://docs.dbos.dev/why-dbos> / <https://docs.dbos.dev/architecture> 明确；
  - DBOS **每 step 一次 DB 写 + workflow 首尾各一次写**：architecture 页原文 *"one database write per step ... plus two additional database writes per workflow"*，与 `docs/15` §3.2 一致；
  - LangGraph **每 super-step checkpoint、thread_id、per-task/pending writes、durability `exit/async/sync`**：<https://docs.langchain.com/oss/python/langgraph/checkpointers.md> 明确，与 `docs/15` §3.3 一致；
  - LangGraph fault tolerance 页明确要求副作用幂等，与 `docs/15` 表述一致。
- 定位口径：明确"不是新范式、不宣称更好、生产用成熟方案"，**没有**把 mini-harness 说成优于任何系统。

### E8 过度承诺扫描

```text
grep -rniE "首个|独创|novel|state-of-the-art|SOTA|全面超越|优于 Temporal|优于 DBOS|优于 LangGraph|世界第一|业界最佳|首创|颠覆" \
  README.md docs/15-comparison.md docs/16-v0.6-real-crash-evidence.md CHANGELOG.md
```

结果：仅命中 `docs/15:19` 的**否定句**（"不宣称'首次提出 / 原创范式 / 业界最佳'"），**无正向过度承诺**。README 明确写"不是新 Agent 框架，也不是生产级系统"。

### E9 README 简洁性与内容

- `README.md` **145 行**（≤150）；新增对标短节（Temporal/DBOS/LangGraph，各一句 + 链接 `docs/15`），未把 README 拉长成长文；
- 快速开始/版本/已知边界/状态保留；原版长 README 备份为 `docs/README-full.md`（已入库）；
- 状态行：`v0.6：67 个测试通过，demo 4/4，真实 SIGKILL 15/15，wheel 可安装`——与独立复现一致；
- 真 SIGKILL 文案与 in-process F1–F9 明确区分：README §2 写"v0.6 另加真实进程级崩溃证据"。

**P0-2 判定：PASS。**

---

## 6. 边界与越界检查

### E10 `src/` 与 G3/G4 核心零行为改动

```text
git diff 81c4287..f9a4c18 --stat
  ... 15 files changed, 1829 insertions(+), 3 deletions(-)
git diff 81c4287..f9a4c18 -- src/
  src/mini_harness/__init__.py  : 0.1.0 -> 0.6.0（1 行）
  src/mini_harness/cli.py       : 顶层 --version（4 行）
git diff 81c4287..f9a4c18 -- src/mini_harness/storage src/mini_harness/loop src/mini_harness/context
  （空）
git diff 81c4287..f9a4c18 -- tests/test_fault_injection_f1_f9.py tests/test_v04_*.py ...
  （既有测试/benchmark 无修改；v0.6 只新增文件）
```

- `storage/` 的 TX-1..TX-7、`loop/agent.py` 的恢复状态机、`context/` 压缩策略零改动；
- `src/` **无任何 `pause` / READY / 测试暂停 hook**（grep 只命中 "already" 等无关词）；
- 真实 kill 的暂停点 100% 在 `benchmarks/v06_crash_worker.py` 的 `PausingStore`（测试子类）里；
- 未改 v0.2/v0.3/v0.4 benchmark 与 `scripts/demo.py`；未新增计划外功能；
- 分支 `feat/v0.6-credibility` 与远端一致，工作区干净。

### E11 真实崩溃语义的诚实性

`docs/16` §2/§6 明确写明：kill 是真实的，但"何时 kill"依赖 worker 测试包装器；生产代码没有 pause hook；POSIX only；Mock LLM only；单机 SQLite；resume ms 不是 SLA；不扩大 unsafe 承诺。**未发现把 in-process 证据包装成真实 kill、或把真实 kill 说成生产级分布式 durable execution 的表述。**

---

## 7. 剩余 Must

**无（G6 证据 / 可信度 / 表述层）。**

3 个 P0 的核心验收均通过，且下列曾被重点怀疑的点都被独立证明：

1. 真实 SIGKILL 不是 in-process 伪造（进程级探针 + `waitpid=-9` + 新 pid resume）；
2. CI 不是"文档写了已通过"（`gh` 实查 run/jobs/steps，HEAD 亦 green）；
3. 安装不是"本地跑过就写"（从干净 archive 独立 build + 新 venv 安装 + CLI smoke）；
4. 对标不是"抄营销话术"（逐条 URL + 官方原文抽查 + 无正向过度承诺）；
5. README 没靠拉长篇幅堆证据（145 行）；
6. 没有越界改 G3/G4（`src/` 仅 2 个文件的版本/--version）。

**不属于 Must、但必须如实单列、不得伪造为已闭环：**

1. **LICENSE（待用户决策）**：仓库当前无 `LICENSE` 文件、`pyproject.toml` 无 license 字段、wheel metadata 无 license；`CHANGELOG.md` 与 `docs/00` §10.1 已明确"未添加，等用户确认 MIT"。这是任务明确允许的待决策项，**不构成 G6 证据不实**，但在正式开源/对外发布前必须由用户决定（默认 MIT 或其它）。
2. **v0.6.0 tag / GitHub Release（待 Lead 收尾）**：当前 `git tag` 仅 `v0.1-baseline`、`v0.2-cache`，`gh release list` 为空；`docs/00` §10.1 明确"未打 tag/Release，留给 G6 审阅后由 Lead 收尾"。G6 评审本身不要求执行者提前打 tag；但 `docs/14` §5.3 的"发布"指标（tag + Release）尚未落地，Lead 在记录 G6.PASS 后应完成，且在此之前不得对外宣称"v0.6.0 已发布"。

---

## 8. Should（不阻塞 G6.PASS；建议在对外发布/合并前处理）

1. **README 快速开始缺"需要 Python 3.11+"的显式说明**：本机系统 `python3` 是 **3.9.6**，照抄 `python3 -m venv .venv` + `pip install -e ".[dev]"` 会因 `requires-python >=3.11` 失败；建议在快速开始第一行写"Python 3.11+（实测 3.12）"（badge 只作提示不够）。
2. **README 状态行"wheel 可安装（`pip install dist/*.whl`）"缺构建步骤**：`dist/` 被 gitignore、不在仓库里；建议补 `python -m build` 或改为"可构建并安装 wheel"，与 `docs/14` 的安装验收一致。
3. **`pyproject.toml` 缺 `authors`（和待定的 `license`）字段**：`docs/14` §5.2 列了 `authors`；license 待用户决定后补，wheel METADATA 目前无 license 信息（与 LICENSE pending 一致，不算冲突）。
4. **`docs/00` 头部/快照仍停留在 G5（`5336475`/G5 PASS）**：记录 G6 时同步更新头部、状态表（v0.6 行→G6.PASS）、README 版本行；目前正文 §10.1 已有 v0.6 证据，仅头部滞后。
5. **README §2 的"文件工具重复副作用 0，丢失结果 0"建议加口径限定**：`docs/10` §3.4/§6 明确未 instrument 的用例按 `N/A` 报（"不把未测量写成 0"）；行为虽由各 case 断言，但公开 README 简写容易被读成"全部实测 0"，建议加"按已测量/行为断言"。
6. **CI badge 在合并到默认分支前不生效**：badge URL 指向 `main`，而 `ci.yml` 目前只在 `feat/v0.6-credibility`；合并后自动生效，如需展示当前分支可临时加 `?branch=feat/v0.6-credibility`。
7. **`docs/16` / 执行报告引用 CI run `48067500490`（`92c89bc`）**：当前 HEAD `f9a4c18` 也有 green run `48067788866`，可顺手补上最新 HEAD run 让证据链更直接。
8. **CHANGELOG 的 0.3–0.6 版本尚无对应 tag**：与"发布"待办合并处理即可。

---

## 9. Could（可选）

1. 版本 badge 可改为动态（shields 从 GitHub release/tag 读取），避免静态 badge 与 tag 不同步。
2. `Development Status :: 4 - Beta` 与"非生产级"定位略有张力，可考虑 `3 - Alpha` 或保留但确保 README 口径一致。
3. `docs/15` 可加"外部文档易演进，引用日期 2026-12-08，6 个月复核"的显式复核提醒（现已有维护段，可选强化）。
4. `docs/14` 计划里的 P1-E（docs 索引瘦身）与 P1-F（多进程 SQLite 边界）仍未做，属 v0.6 明确非目标，不阻塞。

---

## 10. 是否可对外展示 / 投递

- **可以对外展示（作品集/简历/面试演示）**：真实 SIGKILL 证据、CI、干净安装均可独立复现且已在评审中复验；`docs/15` 的定位诚实（"不是新范式、不宣称更好、生产用成熟方案"），不会因"新"被追问；README 145 行简洁，demo 一条命令 4/4。
- **对外表述边界**：
  - 可以说"v0.6 补了真实进程级 SIGKILL + 新进程 resume 证据、官方对标、CI 与可安装 wheel"；
  - 不要说"生产级 / 分布式 / 首个 / 优于 Temporal/DBOS/LangGraph / 已发布 v0.6.0"；
  - LICENSE 未定前，仓库虽 public 但默认"保留所有权利"，如要给人复制/二次使用，需先由用户选定 LICENSE。
- **建议顺序**：Lead 记录 G6.PASS → 更新 `docs/00` 头部/状态表 → 用户确认 LICENSE → Lead 补 v0.6.0 tag + GitHub Release（附 wheel/sdist）→ 再对外说"已发布 v0.6.0"。

---

## 11. 下一步（Lead 动作；不需要改代码）

1. **记录 G6.PASS**：`docs/00` 头部/§0/状态表 + README 版本行；把本文件 `docs/17-g6-supervisor-review.md` 与 `docs/14/15/16` 一并入库（`gate: G6`）。
2. **LICENSE 用户决策**：按用户选择加入 `LICENSE` 并补 `pyproject.toml` 的 `license`/`authors` 字段；在此之前不写成"已 MIT"。
3. **发布收尾**：推 `main` 合并后打 `v0.6.0` tag、建 GitHub Release（附 `dist/*.whl`、`dist/*.tar.gz` 与本报告）；该步骤失败/未做不影响 G6 可信度结论，但不得提前宣称已发布。
4. **可选 Should**：README 补 Python 3.11+ 与 build 步骤；`docs/00` 头部同步；README §2 加 N/A 口径限定。
5. **不要做**：不改 G3/G4 核心；不把 in-process F1–F9 说成真 kill；不因为要 Release 就手改归档数字/挑一次成功结果；不伪造 LICENSE 或 CI。

---

## 12. G6 Gate 逐项对照

| G6 验收（`docs/14` §8.2 + 用户任务） | 结论 | 依据 |
| :--- | :---: | :--- |
| P0-1 真实 SIGKILL 15/15、dup/lost/orphan/integrity | **PASS** | §2：3 次复跑 + 独立进程探针 + 逐案表 |
| 真实 kill 不是 in-process FaultInjector | **PASS** | §2.1/§6：代码审计 + `waitpid rc=-9` + 新 pid resume |
| 暂停点只在 benchmark worker，src 无 pause hook | **PASS** | §6 E10 |
| P0-2 对标客观、官方 URL、无过度承诺 | **PASS** | §5：9 URL 200 + 官方原文抽查 + grep 0 正向命中 |
| README ≤150 行、版本 0.6.0 多处一致 | **PASS** | 145 行；6 处 0.6.0 |
| P0-3 CI green（独立核查） | **PASS** | §4 E6：`92c89bc` + HEAD `f9a4c18` 的 run 均 success |
| P0-3 wheel build + 干净安装 | **PASS** | §4 E4：干净树 build/twine/新 venv smoke |
| 既有 benchmark / demo / pytest 不退化 | **PASS** | §3：67 passed、4/4、4 个 benchmark exit 0 且数字一致 |
| 未越界改 G3 resume / G4 核心 | **PASS** | §6 E10：src diff 仅版本/--version |
| LICENSE | **待用户决策（不伪造已闭环）** | 无 LICENSE、无 license 字段；CHANGELOG/docs/00 已披露 pending |
| tag / GitHub Release | **待 Lead 收尾（G6 后）** | 仅 v0.1/v0.2 tag，无 Release；docs/00 声明留待 G6 后 |

**综合：PASS（G6 证据与可信度）；LICENSE 待用户决策；tag/Release 待 Lead 后置收尾。**

---

## 13. 监管变更记录

- 2026-12-08：新增本文件。独立评审 HEAD `f9a4c18`（对照 `81c4287`/G5 与 `docs/14`）：
  - 独立复跑 3 次真实 SIGKILL → 均 15/15、`dup=0/unsafe=0/lost=0/integrity=15/15/orphan=0/retries=0`；仓库外独立进程探针重现 r1/r2/r3（`waitpid=-9`、新 pid resume、状态断言）。
  - 67 passed（2 次）、demo 4/4、4 个既有 benchmark exit 0 且与归档一致。
  - 从 `git archive f9a4c18` 干净树独立 build sdist+wheel、twine PASSED、新 venv 安装 wheel 后 `--version=0.6.0`、`stats/run` exit 0。
  - `gh` 核查 run `48067500490`（92c89bc）与 `48067788866`（f9a4c18）py3.11/py3.12 全 success；非只读报告。
  - `docs/15` 9 个官方 URL 全部 200，抽查 Temporal/DBOS/LangGraph 事实与官方原文一致；README 145 行，无正向过度承诺。
  - 未发现越界改 G3/G4；`src/` 无 pause hook。**结论：PASS**；剩余 Must 无；LICENSE 待用户决策、tag/Release 待 Lead 收尾，均未伪造已闭环。
