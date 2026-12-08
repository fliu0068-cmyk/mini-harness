# 09 · G4 独立监管评审（v0.4 Concurrency + Backoff + Backpressure）

> 评审者：G4 supervisor（独立于 v0.4 执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.4-concurrency-backoff`
> 评审快照：HEAD `56137d9`（`feat(v0.4): concurrency and backoff  gate: G4`）
> 对照基线：G3 终审 HEAD `5aa3c49`（`docs/07`，G3.PASS）
> 评审日期：2026-12-08
> 评审方式：读合同/代码 + 全量测试 + 四个 benchmark 脚本复跑 + **仓库外独立探针** `/tmp/probe_g4_supervisor.py`（119 项断言，含真实子进程/线程/SQLite/CLI）+ **G3 HEAD 旧树对照**（`git archive 5aa3c49`）
> 工作纪律：本轮只新增 `docs/09-g4-supervisor-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-08`；未 commit；仓库工作区保持干净。

---

## 0. 结论

**PASS（G4 通过）**

G4 的三条硬条件全部被独立硬证明，没有发现会使 Gate 不成立的 Must：

1. **并发上限严格 `max_concurrency`**：不是“检查后放行”的软限流。固定 worker 线程数 + 有界 `queue.Queue(maxsize=max_pending)`；独立探针用三种互不依赖的口径验证（manager 计数、`_run_task` 插桩计数、子进程日志重算）峰值都 `<= max_concurrency` 且能达到上限，20/20 成功；
2. **取消/超时杀整个进程组、无残留/Zombie**：真实子进程（shell + `sleep` 孙进程、忽略 SIGTERM 的 shell、排队任务、`shutdown(wait=False)`、超时路径）取消后：所有 pid 被回收、所有 pgid `killpg(...,0)` 均 ESRCH、worker 线程全部退出、无遗留进程；
3. **429/529 重试上界**：`max_retries ∈ {0,1,3,7,40}` 全部满足 provider calls = `max_retries + 1`、sleep 次数 = `max_retries`；单次 delay `<= max_delay_s`；非重试异常 1 次调用立即抛出；`429/529` 可重试，`400/401/403/404/408/500/502/503` 不可重试。

独立证据合计：**59 pytest 全绿（连跑 3 次）**、v0.4 benchmark 连跑 3 次均为 PASS、F1–F9 11/11、G2 两项 benchmark 数值与归档完全一致、独立探针 **119/119 PASS**。

**剩余 Must：无。** 剩余项均为 Should/Could（见 §5），不阻塞 G4；其中 S1/S2/S3 建议在 v0.5 收尾前处理或至少书面接受。

---

## 1. 环境与复现

系统 `python3` 为 3.9.6 且无 pytest；沿用前几轮评审留下的仓库外 venv（Python 3.12.16 / pytest 9.2.0 / Darwin 27.0.0），未修改仓库、未在仓库内建 venv：

```bash
VENV=/tmp/mh_g3_venv/bin/python
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

# 全量测试（连跑 3 次）
PYTHONPATH=src:. $VENV -m pytest -q

# v0.4 benchmark（连跑 3 次，均 exit 0）
PYTHONPATH=src:. $VENV benchmarks/bench_v04_concurrency_backoff.py

# G3 故障矩阵回归
PYTHONPATH=src:. $VENV benchmarks/bench_v03_fault_matrix.py

# G2 两项 benchmark 回归
PYTHONPATH=src:. $VENV benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. $VENV benchmarks/bench_v02_summary_compaction.py

# 本轮独立探针（仓库外，不 import 仓库测试代码）
PYTHONPATH=src:. $VENV /tmp/probe_g4_supervisor.py
# 输出存档：/tmp/probe_g4_supervisor.out -> SUMMARY: 119/119 checks passed
```

开始时 `git status --porcelain` 为空；结束时仅新增 `docs/09-g4-supervisor-review.md`（untracked），无已跟踪文件改动；`git rev-parse HEAD` = `56137d9c37b5a19eee6d1da1c36904b65249a864`。

---

## 2. G4 条件逐项验收

| G4 条件（`docs/00` §6） | 结论 | 依据 |
| :--- | :---: | :--- |
| 并发峰值严格 `<= max_concurrency` | **PASS** | 结构性固定 worker；独立探针 S1/S10；benchmark A 连跑 3 次峰值 4/4；20/20 成功 |
| 429/529 退避 | **PASS** | `RetryPolicy` + `RetryingLLMClient`；独立探针 S12；benchmark C |
| 无无限重试 | **PASS** | 循环上界 `range(max_retries+1)`；n=40 仍 calls=41/sleeps=40；非重试立即抛 |
| 取消/超时进程组无残留（`docs/04` §4） | **PASS** | 独立探针 S2/S2b/S2c/S6；benchmark B；无 Zombie、无残留 pgid |
| 背压有界（`docs/08` §1.4） | **PASS** | 独立探针 S8（深度峰值 1/1，拒绝 2 次均 terminal）；benchmark D |
| 旧工具 schema 不漂移 | **PASS** | 独立探针 S14：未注入 manager 时 schema/specs 与 G3 HEAD `5aa3c49` **逐字节相同** |
| 不改 G3 resume / 不越界 v0.5 | **PASS** | `git diff 5aa3c49..HEAD -- src/mini_harness/loop/agent.py src/mini_harness/storage src/mini_harness/context` 为空；无 README/demo 等 v0.5 交付物 |

---

## 3. 独立复现证据

### E1 全量 pytest：59 passed（连跑 3 次）

```text
59 passed in 3.10s
59 passed in 2.99s
59 passed in 2.98s
```

与 `docs/08` §3.1 及 `docs/00` §10.1 G4 回应的 **59 passed** 一致。新增 17 条测试条数与文件函数数核对一致（`test_v04_background_concurrency.py` 7 条 + `test_v04_backoff.py` 10 条）。

### E2 v0.4 benchmark：连跑 3 次全部 PASS（exit 0）

```text
A. 20 commands / max_concurrency=4 : succeeded 20/20；manager peak 4；child-log peak 4；START/END 20/20
B. cancel 4 x sleep 60             : cancelled 4/4；residual process groups 0；active_after 0；latency ~0.005s
C. 429 always-fail / max_retries=5 : provider calls 6；retries 5；delay [0.4099, 0.5125, 1.275, 2.4464, 6.9459]（均在 [0.5*raw, raw] 内、<=8）；exhausted
   529 always-fail / max_retries=5 : 同上（同 seed）
   529 flaky (2 then OK)          : calls 3；retries 2；success OK
D. backpressure (12 cmd, pending=2): completed 12/12；queue-depth peak 2；block=False rejection 1
Overall: PASS
```

三次复跑的关键不变式完全一致；墙钟在 0.837–0.98s 间波动（`docs/08` §4.7 已声明“单机单次实测、只验证不变式”，未伪造 SLA）。归档 `benchmarks/results/v04-concurrency-backoff-report.md` 的数值与本次复跑一致（除时间戳/墙钟抖动）。

### E3 G3 故障矩阵回归：11/11 PASS

```text
F1…F9 全部 PASS；total_unsafe_auto_replays=0；avg_resume_ms=1.60ms；全部 integrity ok
total_dup_side_effects=N/A (0/11 measured)；total_lost_results=N/A (0/11 measured)
```

与 `docs/07`/`docs/08` §3.3 一致；`N/A` 口径沿用 G3 已接受的 M4 最低诚实口径，未伪造 0。

### E4 G2 两项 benchmark 回归：数值与归档完全一致

```text
bench_v02_compaction:         cache-stable 48192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / artifacts=4 / compactions 1/1/1
bench_v02_summary_compaction: cache-stable 100918 tok / prefix 100% / hit 79.52% / cost 0.008401 / success 100% / denial 100% / compactions 5/5/5
```

### E5 独立探针：119/119 checks PASS

探针 `/tmp/probe_g4_supervisor.py` 不 import 仓库测试，自建临时目录/线程/真实子进程/真实 SQLite/CLI。逐组结果：

| 组 | 验证内容 | 结果 |
| :--- | :--- | :---: |
| S1 | 18 命令 / `max_concurrency=3`：manager 计数、`_run_task` 插桩、子进程日志三口径峰值均 `<=3` 且 `==3`；18/18 成功；worker 线程退出 | PASS |
| S2 | shell + `sleep` 孙进程 + 独立进程组：`cancel_all` 后全部 pid 回收、全部 pgid ESRCH、无 Zombie、active=0 | PASS |
| S2b | 超时路径 + `trap "" TERM`（忽略 SIGTERM）的 shell：timeout→failed、SIGKILL 整组、pid/pgid 全清、active=0 | PASS |
| S2c | RUNNING/Popen 窗口内 cancel：任务仍能进入终态且无残留 pid | PASS |
| S3 | 重复 cancel、终态 cancel：状态不被二次改写；终态 cancel 返回 `False`；returncode 被 `wait()` 回收 | PASS |
| S4 | 排队任务 cancel：命令从未执行、event 立即置位 | PASS |
| S5 | `shutdown(wait=True)`：6/6 排空为 succeeded，completed_count=6，worker 线程退出 | PASS |
| S6 | `shutdown(wait=False)`：4/4 terminal、active=0、无残留 pid/pgid、worker 线程退出 | PASS |
| S7 | shutdown 后 submit 抛 `RuntimeError`；二次 shutdown 幂等 | PASS |
| S8 | 有界背压：depth 采样峰值 1（=max_pending）、`block=False` / `submit_timeout_s` 均抛 `BackpressureError`、排队深度不越界、拒绝任务 terminal | PASS |
| S10 | 4 线程共 40 提交 + cancel 线程 + 消费线程并发 churn：无异常、0/40 非终态、峰值 4、active=0 | PASS |
| S16 | 8 提交线程 ×15（120 任务）+ 3 cancel 线程压力：无异常、全部终态、`submitted_count==completed_count==results()`、峰值 <=3、active=0、worker 退出 | PASS |
| S12 | 重试上界/退避：n∈{0,1,3,7,40} 全部 calls=n+1、sleeps=n；delay 上界/抖动带（25 seeds）；非重试异常 1 次；503 不重试；429/529 重试；sleep/clock/RNG 注入可测 | PASS |
| S13 | `bash_background` 与 G3 状态机：进程内崩溃（after_tool_before_tx6）/工具级 Timeout 均转 `unknown → waiting_human`，resume 后 **submit 次数仍为 1（未自动重放）**；正常路径 db `succeeded + unsafe` 且 marker 落库；权限 deny 时 `blocked_by_hook` 且 submit 次数 0 | PASS |
| S14 | 未注入 manager 时旧工具 schema 与 G3 HEAD 逐字节一致 | PASS |
| S15 | CLI `run --mock --db` + v0.4 flags 端到端 exit 0 | PASS |

---

## 4. 重点审查项逐条回答（任务 B1–B8 / C）

### B1 并发上限是否严格；背压是否清晰 —— 成立

- 结构性：`max_concurrency` 个固定 worker 线程消费 `queue.Queue(maxsize=max_pending)`；只有 worker 调 `_run_task`，无“检查-放行”窗口；`peak_active` 记录在锁内。
- 探针 S1 用三种口径同时验证（manager 计数 / `_run_task` 插桩 / 子进程日志），均 `<=3` 且实际达到 `3`；S10 在 cancel churn 下峰值仍 `<=4`。
- 背压：队列满时 `block=False` 立即 `BackpressureError`，`block=True` 最多等 `submit_timeout_s`；被拒任务标记 `cancelled` 并写 `error="background queue full (backpressure)"`，不会静默丢弃。S8 中队列深度采样峰值严格 `= max_pending`。语义清晰（唯一小缺口见 S4）。

### B2 取消/超时是否杀整组、是否有残留/Zombie、wait/shutdown 是否正确 —— 成立

- `start_new_session=True` 建独立进程组；`_terminate_process_group` 对整组 SIGTERM→等待 0.5s→SIGKILL→`wait()` 回收；排队任务从未创建进程。
- 探针覆盖：普通 shell+孙进程、忽略 SIGTERM 的 shell、超时路径、RUNNING/Popen 窗口 cancel、`shutdown(wait=False)`。全部无残留 pid/pgid、无 Zombie（`kill(pid,0)`/`killpg(pgid,0)` 生效）、worker 线程全部退出、换用 `ps` 复查无 stray 进程。
- `shutdown(wait=True)` 排空并回收（S5）；`wait=False` 取消并回收（S6）；终态 cancel 返回 `False`（S3）。

### B3 线程安全/竞态 —— 基本成立，但有两个边界发现（均 Should，见 §5）

- 已验证安全：并发 submit/cancel/collect churn 无异常、无丢失终态、峰值不超限（S10）；重复 cancel、满队列、异常路径（未知 id、空命令、Popen 失败路径代码审查）均不破坏状态机。
- **发现 1（S1/Should）**：`submit()` 的 `_closed` 检查在锁内，但 `queue.put` 在锁外；若与 `shutdown(wait=True)` 并发，存在 TOCTOU 可让 accepted 任务在 worker 全退出后才入队，永久 PENDING。探针 S11 用门闩确定性复现。CLI 单线程调用，生产路径未触发；库级并发语义未在文档声明。
- **发现 2（S4/Should）**：`BackpressureError` 拒绝的任务是 terminal，但没有投递到 `_completions` 通知队列（与 `_finish`/排队 cancel 路径不一致），`wait_for_any()` 观察不到它；且 `submit` 抛异常后调用方拿不到 task 对象，只能从 `results()` 找回。

### B4 `bash_background` 契约与 G3 兼容 —— 成立

- 单测（`tests/test_v04_background_concurrency.py`）+ 探针 S13c 确认 `side_effect="unsafe"`、`max_retries=0`、`supports_idempotency_key=False`；`compensatable=False` 由代码审查确认。
- 探针 S13：崩溃点 5（工具已执行、TX-6 前崩溃）后 resume → `unknown → waiting_human`，**submit 调用次数仍为 1**；工具级 Timeout 同样 `unknown/waiting_human` 且 resume 不再执行；无自动重放。
- 权限 hook 对 `bash_background` 生效（hook 已把 `bash_background` 加入 bash 分支），deny 后落库 `blocked_by_hook` 且命令从未提交（S13d）。
- `bash_collect`（idempotent/1）、`bash_cancel`（unsafe/0）契约与 `docs/03` 表一致；后台工具只在显式注入 manager 时注册，S14 证明未注入时与 G3 HEAD schema 逐字节相同。
- 小缺口见 S3（`bash_cancel` 返回瞬时陈旧状态）与 S5（manager 级 task timeout 与“工具崩溃/超时”的文档措辞边界）。

### B5 退避策略 —— 成立（一处文档口径需收敛，见 S2）

- 只对 `status_code ∈ (429, 529)` 重试；400/401/403/404/408/500/502/503 均不重试（S12 逐项断言）；无 status 时才用类名回退。
- 指数 `min(max_delay_s, base*2^i)` + jitter `[raw*(1-jitter_ratio), raw]`，`raw <= max_delay_s`，故 delay 上界硬成立（40 次重试、25 个 seed 验证）。
- 最大调用数 = `max_retries + 1`、最大 sleep 数 = `max_retries`；预算耗尽后记录 `delay_s=None`、`exhausted=True` 并原样抛出。
- `sleep`/`clock`/`rng` 均可注入；探针用 fake clock/sleep 验证 elapsed 与 total_sleep 精确匹配。
- 发现：无 status 时类名回退包含 `ServiceUnavailableError`（HTTP 503 家族），比“只重试 429/529”的 G4 措辞更宽；`docs/08` §2.3 已披露，但 `docs/00` §10.1 G4 回应只写了 RateLimit/Overloaded，文档内部不一致。

### B6 是否存在无限重试/无限队列/无限线程 —— 核心语义成立

- 重试：循环硬上界，n=40 也只能 41 次调用（S12）。
- 线程：固定 `max_concurrency` 个 worker，shutdown 后全部退出，无按任务创建线程的路径。
- 执行队列：`queue.Queue(maxsize=max_pending)` 有界（S8）。
- 但 `_completions` 通知队列无界且不会自动消费、`_tasks` 字典只增不删；对长生命周期 manager 是内存增长风险（S5/Should；CLI 每个 run 新建/销毁 manager，当前无生产影响）。

### B7 旧工具 schema 是否漂移 —— 不漂移

S14 用 `git archive 5aa3c49` 解出 G3 HEAD，分别 dump 未注入 manager 时的 `llm_schemas()`、`side_effect_map()`、每个 spec 的 `(side_effect, supports_idempotency_key, compensatable, timeout_s, max_retries)`：新旧 JSON 完全相等。`bench_v02_*`/`bench_v03_*` 均直接调用 `register_builtin_tools(registry, workdir)`（不传 manager），因此旧基线不受影响；复跑数值也证实未漂移。

### B8 是否越界 v0.5 / 是否改坏 G3、G2 回归 —— 未越界、未改坏

- HEAD 相对 `5aa3c49` 未改 `loop/agent.py`、`storage/`、`context/`；提交文件仅 v0.4 相关源码/测试/benchmark/文档（`cli.py`、`hooks/manager.py` 一行、`loop/retry.py`、`tools/background.py`、`tools/builtins.py`、两个 `__init__.py`、`docs/00/03/08`）。无 README/demo/PR 等 v0.5 收尾。
- 回归：59 pass；F1–F9 11/11；两 G2 benchmark 数值逐项一致。

### C 测试/报告是否硬断言、指标是否实测、N/A 是否诚实

- 新增 17 条测试全部为硬 `assert`（无 `print` 即通过）；失败路径用 `pytest.raises`。
- benchmark 以 exit code 0/1 作为硬判定；报告由脚本 `format_markdown()` 生成，本次复跑与归档数值一致；未发现“打印 PASS 但不校验”的情况。
- 唯一偏软处（S7/Should）：benchmark A 的 `cap_ok` 只断言 `<= max_concurrency`，一个串行实现也能让 benchmark PASS；真正证明“确有并发”的是单测 `peak >= 2` 与本次独立探针的 `peak == 3/4`。建议 benchmark 增加 `peak == max_concurrency`（或 `>=2`）硬断言，防止并发回归。
- N/A：只有 wall-clock 门槛用 `N/A`；G3 矩阵的 dup/lost 沿用 `N/A (0/11 measured)` 的已接受口径。未发现伪造指标。

---

## 5. 剩余问题

### Must（阻塞 G4）

**无。** 并发上限、取消残留、429/529 重试上界三项均被独立硬证明。

### Should（不阻塞 G4；建议 v0.5 前处理或书面接受）

1. **S1 `submit` 与 `shutdown` 并发 TOCTOU（线程安全边界）**：`submit()` 在锁内通过 `_closed` 检查后、`queue.put` 前若另一线程 `shutdown(wait=True)`，shutdown 可先完成并令 workers 退出，随后该任务入队永久 PENDING，`collect` 超时。探针 S11 确定性复现。影响面：仅并发调用 `submit`+`shutdown` 的库使用者；CLI 单线程，当前无生产影响。建议：①在 lifecycle 锁内完成“登记+入队/拒绝”或 shutdown 前二次处理队列；②退一步至少在 `docs/08` §1.1/§1.5 声明“shutdown 不得与 submit 并发”。
2. **S2 重试范围与文案不一致**：`is_retryable_error()` 在异常无 `status_code` 时按类名回退，包含 `ServiceUnavailableError`；`docs/08` §2.3 披露了它，但 `docs/00` §10.1 与 G4 文案只写 “429/529”。建议：要么从回退集合移除 `ServiceUnavailableError`（只保留 RateLimit/Overloaded），要么在 `docs/00` §10.1 同步写明。无安全/无界风险。
3. **S3 `bash_cancel` 返回瞬时陈旧状态**：`cancel()` 对运行中任务只置 `cancel_requested` 并发信号，终态由 worker 异步写入；探针实测 `bash_cancel` 立刻返回 `status=running`（随后才变 cancelled）。模型可能误判取消未生效并重复取消。建议工具实现里 `collect` 到终态（或返回 `cancel_requested=true`）。
4. **S4 背压拒绝任务无完成通知**：被 `BackpressureError` 拒绝的任务是 terminal，但未进入 `_completions`；`wait_for_any()` 观察不到，且 `submit` 已抛异常、调用方拿不到 task。建议补 `_completions.put` 或在文档明确“被拒任务只能经 results() 查询”。
5. **S5 长生命周期内存增长**：`_completions` 无界且不自消费、`_tasks` 只增不删；不违反“执行队列有界”，但长跑 manager 会累积。建议增加 `drain_completions()`/任务保留策略（或文档声明 manager 面向单次 run）。
6. **S6 测试覆盖缺口（Gate 证据应入库）**：仓库测试未覆盖“超时进程组残留”“重复/终态 cancel”“shutdown 后 submit”“`bash_background` + SQLite 真实崩溃恢复不重放”“`bash_cancel` 输出语义”“旧 schema 逐字节对照”。这些本轮已由 `/tmp` 探针独立证明，但建议把关键几条固化为 pytest，避免只靠一次性探针。
7. **S7 benchmark A 的并发断言偏软**：`cap_ok` 仅 `<=`；建议加 `peak == max_concurrency`（或至少 `>=2`）硬断言，避免串行回归仍显示 PASS。
8. **S8 文档口径边界**：`bash_background` 的“工具级崩溃/超时”与“后台任务自身 timeout（collect 时返回 `Error: timeout after ...`，工具调用本身成功）”是两回事；`docs/03`/`docs/08` 的“超时一律 unknown”措辞容易被误读。建议补一句区分。

### Could（不阻塞）

1. **C1 CLI 参数校验**：`--max-concurrency 0`、`--llm-jitter-ratio>1` 由 `BackgroundTaskManager`/`RetryPolicy` 抛 `ValueError`，CLI 表现为未捕获 traceback（exit 1）；建议 argparse `type`/`choices` 或友好报错。
2. **C2 benchmark 墙钟**：多次复跑 0.837–0.98s 波动；已声明单机单次、N/A，无需改。
3. **C3 `docs/00` 头部快照仍写 `0d25448`/G3**：G4 审阅后由 Lead 更新状态表/头部即可（本轮按纪律不改 `docs/00`）。
4. **C4 `ToolSpec.timeout_s` 仍未被执行层使用**（G3 已接受的历史 Should S4）：对 `bash_collect`/后台工具同样存在；v0.5 统一处理。
5. **C5 `bash_background`/`bash_collect` 的 schema 缺 `description`/参数说明**：模型可读性优化，非正确性。

---

## 6. 与执行 Agent 声明的一致性核对

| 执行 Agent 声明（`docs/08`/`docs/00` §10.1） | 本轮独立核对 | 结论 |
| :--- | :--- | :---: |
| 59 tests | 复跑 3 次均 59 passed | 一致 |
| Benchmark A 峰值 4/4、20/20 | 复跑 3 次均 4/4、20/20 | 一致 |
| Benchmark B 残留 0、active 0、latency 0.005s | 复跑一致；额外覆盖孙进程/忽略 SIGTERM/超时 | 一致 |
| Benchmark C calls=6/retries=5/sleep 序列/jitter 区间 | 数值与归档完全一致 | 一致 |
| Benchmark D 深度 2、拒绝 1 | 一致 | 一致 |
| F1–F9 11/11、unsafe replay 0、avg_resume≈1.5ms | 11/11、0、1.60ms | 一致 |
| G2 两项数值未退化 | 逐项一致 | 一致 |
| 未改 G3 resume / storage / 未做 v0.5 | `git diff` 证实 | 一致 |
| 旧工具 schema 未漂移 | 与 G3 HEAD 逐字节相同 | 一致 |
| “仅 429/529”（`docs/00` §10.1） | 代码另有 no-status `ServiceUnavailableError` 回退（`docs/08` §2.3 已写） | **文稿不一致（S2）** |
| 取消/超时无残留 | 独立探针确认 | 一致 |

---

## 7. 下一步只做什么

1. **Lead 记录 G4 结果**：在 `docs/00` §10 状态表与头部快照写入 **G4.PASS**，引用本文件；不改 `src/` 行为。
2. **进入 v0.5 收尾前，处理或书面接受 §5 的 Should**：优先 S1（shutdown 并发语义/文档）、S2（429/529 文案收敛）、S3（`bash_cancel` 状态）、S6/S7（把关键证据固化进 pytest/benchmark 硬断言）。这些不阻塞 G4，但请在 v0.5 的 README“已知边界”里如实呈现。
3. **不要重写 v0.4 已成立的并发/退避核心，也不要回头改 G3 resume 状态机**；v0.5 只做 README、一键 demo、报表汇总与已知边界，不要再扩 v0.4 范围。
4. 若后续把 `BackgroundTaskManager` 作为库 API 对外暴露，S1 的 `submit`+`shutdown` 竞态应升级为 Must 并在 v0.5 前修复。

> 说明：本轮只新增 `docs/09-g4-supervisor-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-08`，未 commit。

---

## 8. 监管变更记录

- 2026-12-08：G4 独立评审 `56137d9`（对照 G3 HEAD `5aa3c49`）。结论 **PASS（G4.PASS）**：并发上限、进程组取消/超时无残留、429/529 重试上界/无无限重试三项硬证明；59 tests、v0.4 benchmark 连跑 3 次 PASS、F1–F9 11/11、G2 两项数值一致、独立探针 119/119 PASS；未越界 v0.5，未改 G3 resume。剩余 Must 无；Should S1–S8、Could C1–C5 不阻塞 G4。
