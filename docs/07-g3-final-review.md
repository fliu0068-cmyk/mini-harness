# 07 · G3 第三轮独立终审（复核 R1 修复）

> 复审者：G3 supervisor（第三轮，独立于执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.3-resume-idempotency`
> 复审快照：HEAD `0d25448`（`fix(v0.3): fix R1 tool-turn checkpoint resume  gate: G3`）
> 对照：原 G3 实现 `caf8c69`；第一轮 `docs/05-g3-supervisor-review.md`（M1–M4）；第二轮 `docs/06-g3-rereview.md`（R1）；R1 修复提交 `0d25448`
> 复审日期：2026-12-08
> 复审方式：读代码 + 全量测试 + 故障矩阵 + **仓库外独立探针**（`/tmp/probe_g3_final.py`，真实 SQLite 文件）+ **旧提交对照**（`git archive 68d62f8`）
> 工作纪律：本轮只新增 `docs/07-g3-final-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-06`；未 commit。

---

## 0. 结论

**PASS（G3 通过）**

- **唯一剩余 Must（R1）已闭环**：工具轮 TX-7 已提交、下一轮 TX-1 之前中断的会话，`resume` 现在会**继续执行下一轮**（`llm_calls=1`、`final_text` 为最终答复、`session.status=completed`），不再返回 `completed` + 空 `final_text`、不再丢弃后续轮次。
- **修复未引入新回归**：纯文本回合崩溃点 6（`llm_calls=0`、`final_text` 保留）、已完成 session `resume` no-op、多轮工具会话完成后再 `resume` no-op、工具轮 checkpoint 后继续下一轮、H1/S1 窗口（TX-7 提交后 session 未 completed）均通过；M1–M4 仍闭环；42 tests、F1–F9 11/11、v0.2 两项 benchmark 全部未回退。
- **未越界 v0.4**：无并发/429/退避代码；`0d25448` 的代码改动仅 `src/mini_harness/loop/agent.py` 的 resume 判定（+12/−2 行），其余为回归测试与状态文档。
- **证据强度**：本轮新加的 R1 回归测试在旧提交 `68d62f8` 上确实**FAIL**（`assert '' == 'SECOND TURN DONE'`），在新提交上 PASS——证明该测试真实覆盖 R1，不是“测试绿但漏洞仍在”。
- 剩余项均为**Should/Could（不阻塞 G3 Gate）**：见 §5。G3 通过后允许进入 v0.4，但 v0.4 仍须独立过 G4。

---

## 1. 环境与复现方式

仓库未提交虚拟环境；系统 `python3` 无 `pytest`。沿用前两轮评审留下的临时 venv：

```bash
# Python 3.12.16 + pytest 9.2.0 + python-dotenv
/tmp/mh_g3_venv/bin/python --version
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python -m pytest -q
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v02_summary_compaction.py

# 本轮独立探针（仓库外，不依赖仓库测试代码）
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python /tmp/probe_g3_final.py

# 旧提交对照（解包到 /tmp，不改仓库）
git archive 68d62f8 | tar -x -C /tmp/mh_prev
# 把 HEAD 的 tests/test_g3_must_fixes.py 与同一探针复制到 /tmp/mh_prev 后运行
```

`git status --porcelain` 在复审开始前为空；本轮结束时仅 `docs/07-g3-final-review.md` 为新增 untracked，未 commit，未改动任何已跟踪文件。

---

## 2. 证据

### E1 全量测试：42 passed

```text
$ PYTHONPATH=src:. python -m pytest -q
..........................................                               [100%]
42 passed in 0.98s
```

与 `docs/00` 状态表及 `0d25448` 的提交说明一致（原 `68d62f8` 为 41 passed，新增 1 条 R1 回归测试；`tests/test_g3_must_fixes.py` 由 5 条增至 6 条）。

### E2 故障注入矩阵 F1–F9：11/11 PASS

```text
$ PYTHONPATH=src:. python benchmarks/bench_v03_fault_matrix.py
| F1 | Crash before LLM | - | PASS | N/A | 0 | N/A | 1.68 | ok |
| F2 | Crash after LLM before TX-3 | - | PASS | N/A | 0 | N/A | 1.77 | ok |
| F3 | Crash after intent before exec | keyed-idempotent | PASS | N/A | 0 | N/A | 1.59 | ok |
| F4a | Crash during idempotent tool | idempotent | PASS | N/A | 0 | N/A | 1.53 | ok |
| F4b | Crash during keyed-idempotent | keyed-idempotent | PASS | N/A | 0 | N/A | 1.38 | ok |
| F4c | Crash during unsafe tool | unsafe | PASS | N/A | 0 | N/A | 1.37 | ok |
| F5 | Crash after write before TX-6 | keyed-idempotent | PASS | N/A | 0 | N/A | 1.62 | ok |
| F6 | Crash mid-TX-7 checkpoint | - | PASS | N/A | 0 | N/A | 1.39 | ok |
| F7 | PreToolUse denial persisted across crash | blocked_by_hook | PASS | N/A | 0 | N/A | 1.43 | ok |
| F8 | keyed-idempotent timeout -> unknown -> probe | keyed-idempotent | PASS | N/A | 0 | N/A | 0.00 | ok |
| F9 | unsafe timeout -> unknown + human | unsafe | PASS | N/A | 0 | N/A | 2.06 | ok |

**Summary**: 11/11 passed, total_dup_side_effects=N/A (0/11 measured),
total_unsafe_auto_replays=0, total_lost_results=N/A (0/11 measured), avg_resume_ms=1.58ms
```

与归档 `benchmarks/results/v03-fault-matrix-report.md` 的列值/`N/A` 口径一致（耗时为正常抖动）。矩阵本身未含 R1 窗口（第二轮建议的 F10 仍未加，见 §5 Should S4），但 R1 已有独立单测覆盖且经旧提交对照验证有效（E6）。

### E3 独立探针：47/47 checks PASS（仓库外，真实 SQLite）

探针 `/tmp/probe_g3_final.py` 自建 SQLite 库与 harness，不 import 仓库测试。关键输出：

| 探针 | 场景 | 结果 |
| --- | --- | --- |
| **R1a** | 工具轮 `write_file`、TX-7 已提交、下一轮 TX-1 前中断 | 中断后 `turn=completed / cp=1 / session=active`；resume `status=completed, final_text='SECOND TURN DONE', llm_calls=1, turns=1, session=completed`；文件只写 1 次（`attempt_count=1`）；resume 所用 history 含上一轮 `tool_use`/`tool_result`（3 条消息） |
| **R1a-control** | 同一磁盘状态 + 空 LLM 脚本 resume | 抛 `MockLLMClient script exhausted` → 证明 resume 确实调用了 LLM，而非空转返回 |
| **R1b** | 连续两个工具轮，各自 TX-7 后中断（两次 resume） | 每次 resume 正确续跑；最终 `completed/THIRD TURN DONE`、每轮仅 1 次 LLM、3 个 turn 各 1 个 checkpoint、两个文件内容正确 |
| **F6-text** | 纯文本回合 TX-3 已提交、TX-7 回滚（`during_tx7_checkpoint`） | crash 后 `turn=completed / cp=0`；resume `llm_calls=0, final_text='FINAL ANSWER', cp 补写=1, session=completed` |
| **NOOP** | 已完成文本 session 再 resume | `llm_calls=0, final_text='DONE ONCE', status=completed` |
| **MULTI-NOOP** | 已完成多轮（工具+文本）session 再 resume | `llm_calls=0, final_text='ALL DONE'`；checkpoint 不增加；session completed |
| **H1** | 文本轮 TX-7 已提交但 session 仍 `active`（模拟 TX-7 与 session 状态之间的窗口） | `llm_calls=0, final_text` 保留，**session 被补置为 completed**（S1 已修） |
| **M2** | 状态机与 `resolve` 校验 | `TOOL_CALL_TRANSITIONS` 与 `docs/02` §3.1 **集合完全相等**；终态 `succeeded` 上 `resolve --retry` 抛 `InvalidStateTransitionError` |
| **M3** | PostToolUse 抛错 | `events(error)` 1 条且 `source=post_tool_hook`；`tool_calls.status` 仍为 `succeeded` |
| **M4** | `stats` 指标 | `dup_side_effects=None, lost_results=None`，`measurement_note` 含 `N/A` |

```text
SUMMARY: 47/47 passed
```

### E4 v0.2 回归（G3 修复未破坏 G2）

```text
bench_v02_compaction.py          cache-stable: 48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / artifacts=4 / compactions 1/1/1
bench_v02_summary_compaction.py  cache-stable: 100,918 tok / prefix 100% / hit 79.52% / cost 0.008401 / success 100% / denial 100% / compactions 5/5/5
```

与 G2 归档及第二轮复审数值一致，未回退。

### E5 无 v0.4 越界

```text
$ grep -rniE "429|529|backoff|semaphore|max_concurrency|ratelimit" src/ benchmarks/ tests/
（无匹配）

$ git diff --name-only 0d25448^ 0d25448
docs/00-supervisor-review.md
docs/06-g3-rereview.md
src/mini_harness/loop/agent.py
tests/test_g3_must_fixes.py
```

代码层面 `0d25448` 只改 `src/mini_harness/loop/agent.py` 的 finalized 判定（见 §3）；`caf8c69..HEAD` 的全部改动仍限于 G3 相关文件与评审文档，无并发/退避实现。

### E6 R1 回归测试有效性（旧提交对照）

把 HEAD 的 `tests/test_g3_must_fixes.py` 放到旧提交 `68d62f8` 的代码树上运行：

```text
$ PYTHONPATH=src:. python -m pytest tests/test_g3_must_fixes.py::test_tool_turn_checkpoint_then_resume_continues_next_turn -q
FAILED tests/test_g3_must_fixes.py::test_tool_turn_checkpoint_then_resume_continues_next_turn
>       assert summary.final_text == "SECOND TURN DONE"
E       AssertionError: assert '' == 'SECOND TURN DONE'
```

同一探针在旧提交上的 R1a 输出：

```text
{"status": "completed", "final_text": "", "llm_calls": 0, "num_turns": 0, "session": "active", "latest_turn": 1, "cps": 1}
FAIL | R1a resume: final_text correct |
FAIL | R1a resume: llm_calls == 1 | 0
FAIL | R1a resume: session completed |
FAIL | R1a control: resume must call LLM (empty script raises) | NO_LLM_CALL
```

即：R1 在旧提交上可稳定复现，在新提交上闭环；新增测试确实能防回归。

### E7 CLI 端到端（R1 窗口）

```text
$ mini-harness run "write a file" --mock --db /tmp/cli_r1/s.db --session-id cli_r1 --max-turns 1
session_id=cli_r1 | status=max_turns_reached | turns=1 ...
$ # 磁盘：turn=completed / session=active / cps=1
$ mini-harness resume cli_r1 --mock --db /tmp/cli_r1/s.db --max-turns 5
turn=2 | ... | tools_called=-
session_id=cli_r1 | loaded_checkpoint_seq=4 | replayed_events=1 | ... | resume_ms=1.91
session_id=cli_r1 | status=completed | turns=1 ...
Resumed mock session completed.
resume_rc=0
$ # 磁盘：turn=completed(turn 2) / session=completed / cps=2
```

对已完成的同一 session 再次 `resume`：`status=completed, turns=0`，返回码 0，checkpoint/turn 数量不变（no-op）。

---

## 3. R1 修复代码核对

`0d25448` 只改 `src/mini_harness/loop/agent.py` 的 `resume()` 分支（当前行号）：

```text
agent.py:419-437   latest_turn.status == completed && 该 turn 有 checkpoint 时：
                   - turn_calls = get_turn_tool_calls(turn_id)
                   - is_tool_turn = bool(turn_calls) or stop_reason == "tool_use"
                   - 工具轮：start_turn_index = turn_index + 1（继续 _run_loop，不 finalize）
                   - 文本轮：若 session 未 completed 先 update_session_status('completed')，
                             再置 finalized_turn（no-op 返回）
agent.py:438-445   TX-3 已提交但无 checkpoint：resume_turn 分支（M1，原样保留）
agent.py:463-480   finalized no-op：从 llm_response 事件取回 final_text，turns=0，不调 LLM
agent.py:552-598   persisted_llm_evt：无 pending tool_calls 则补 TX-7 并结束（M1，原样保留）
```

判定依据与 `docs/02` §3.2 一致：工具轮 TX-7 落盘后 `turn.status` 也是 `completed`，因此“completed + 有 checkpoint”**不能**单独作为会话收尾条件；终端文本轮（无 tool_calls）才是收尾判据。`bool(turn_calls)` 对任何真实工具轮都成立（TX-3 会为每个 tool_use 批量插入 `tool_calls`），`stop_reason` 仅是兜底。

该修复同时补上了第二轮 Should S1：H1 窗口（TX-7 已提交、session 未 completed）现在会被补置 `completed`，探针实测 `stats` 不再出现 `success_rate=0.0` 的自相矛盾（E3-H1）。

---

## 4. M1–M4 复核（仍闭环）

| 原 Must | 本轮结论 | 证据 |
| :--- | :--- | :--- |
| **M1** 崩溃点 6 纯文本回合 / completed resume | **仍闭环** | E3-F6（`llm_calls=0`、`final_text` 保留、补写 checkpoint、session completed）；E3-NOOP |
| **M2** ToolCall 状态机与 `resolve` 校验 | **仍闭环** | `TOOL_CALL_TRANSITIONS` 与 `docs/02` §3.1 集合相等；终态 resolve 抛 `InvalidStateTransitionError`；`0d25448` 未触碰状态机 |
| **M3** PostToolUse 失败落 `events(error)` | **仍闭环** | E3-M3：1 条 error（`source=post_tool_hook`），status 仍 `succeeded` |
| **M4** `dup_side_effects` / `lost_results` 不再伪造 0 | **最低口径仍闭环** | E3-M4：`None` + `measurement_note`；矩阵/report/CLI 输出 `N/A`；残余证据口径为 Should（§5 S2） |
| **R1** 工具轮 TX-7 后误判会话完成 | **已修复** | E3-R1a/R1b、E6、E7；`llm_calls=1`、`final_text` 正确、`session=completed`、无后续轮次丢失 |

---

## 5. 剩余 Should / Could（均不阻塞 G3）

### Should（来自前两轮，仍未处理；不影响 G3 核心语义）

1. **S2 M4 测量口径未落地**：`benchmarks/bench_v03_fault_matrix.py` 头部 docstring（第 6–9 行）仍写“0 duplicate side effects / 0 lost results”，与本轮 `N/A (0/11 measured)` 的口径不一致；`dup_measured/lost_measured` 仍从未置真。建议给 F3/F4b/F5/F1/F2/F6/F7 等确实有测量的用例置 `True`，清陈旧 docstring，并让 report 与矩阵 Summary 的 `(n/11 measured)` 一致。**（M4 已按第二轮“最低口径”判闭环；本轮不改判，故不阻塞。）**
2. **S3 `docs/02` §3.1 对 `unknown → executing` 的限定语不完整**：代码允许全部 `unknown → executing`，文档写“仅当幂等探测判定 `not_applied`”；`idempotent` 工具的安全重放（§5 #4）也走该转移，建议补上“或 `idempotent` 工具安全重放 / 人工 `resolve --retry`”。属文档措辞，行为正确。
3. **S4 其它历史 Should 仍开放**（第一轮 §4 Should 3–10）：`events` 无 DB 级 append-only 保障；`checkpoint.event_seq` 少计 `checkpoint_saved` 自身；`ToolSpec.timeout_s/max_retries` 未被执行层使用；`pending_human` 权限路径无自动化测试；CLI `resume` 打印时机与 `docs/04` §5 不符；`sessions.last_checkpoint_id` 文档声明 FK 但实际无 FK；schema 有文档外列。均非 G3 核心正确性，建议在 v0.5 收尾前统一。
4. **S5（第二轮建议）故障矩阵未加 F10**：第二轮建议加“工具轮 checkpoint 提交后中断”用例。当前 R1 已由单测覆盖且旧提交对照有效（E6），矩阵缺 F10 不构成 Gate 缺口；建议补上以免回归漏测。

### Could

1. `resume` no-op 的 `RunSummary.turns=0`、`prefix_stable_rate=1.0` 为占位语义，建议文档说明；CLI 对已完成 session 仍会打印上一次 `final_text`（“Resumed mock session completed.”），可考虑显式 `already_completed=true`。
2. **Stop hook 强制续跑的角落**：文本轮 TX-3 之后若 `fire_stop` 返回 `force_continue`，该轮不会写 checkpoint；若此时中断，resume 走 `resume_turn` 分支会把该文本轮当作最终答复收尾，跳过 Stop hook 本应触发的下一轮。该行为在 `68d62f8` 已存在、且需要显式注册 Stop hook（仓库无内置 Stop hook、六个文档崩溃点不覆盖），**不是 `0d25448` 引入的回归，也不阻塞 G3**；若 v0.4/v0.5 启用 Stop hook，建议补“stop-hook continuation 中断”用例。
3. `stats` 的 `runs=1`、`median_*` 对单会话实为总量/均值（历史 Could，未变）。

---

## 6. G3 Gate 逐项验收对照

| 验收项 | 结果 | 证据 |
| :--- | :--- | :--- |
| 故障矩阵 6 崩溃点 + F8/F9 | 11/11 PASS | E2 |
| 重复副作用 = 0 / 丢失结果 = 0 | 以 `N/A` + 说明降级（M4 最低口径，第二轮已接受）；F3/F5 实测重复执行、F1/F2/F6 实测结果保留 | E2、E3 |
| `idempotent` / `keyed-idempotent` 探测、`unsafe` 不重放 | 通过 | E2（F3–F9） |
| 崩溃点 6 纯文本回合恢复（M1） | 通过（`llm_calls=0`、`final_text` 保留） | E3-F6 |
| 已完成 session resume 幂等（M1） | 通过（单轮/多轮均 no-op） | E3-NOOP / MULTI-NOOP / E7 |
| **工具轮 TX-7 已提交后 resume 继续下一轮（R1）** | **通过**（`llm_calls=1`、`final_text` 正确、`session=completed`、无丢轮） | E3-R1a/R1b、E6、E7 |
| ToolCall 状态机文档/代码一致（M2） | 通过（集合完全一致、resolve 校验） | E3-M2 |
| PostToolUse 失败审计（M3） | 通过（`events(error)` + status 不变） | E3-M3 |
| 不越界 v0.4 | 通过 | E5 |
| 是否存在「测试绿但实现漏洞」 | 本轮未发现；新增 R1 测试在旧提交上 FAIL、新提交 PASS | E6 |

---

## 7. 下一步只做什么

G3 已通过。**只做以下 3 件事：**

1. **收尾 G3 状态**：执行 Agent 在 `docs/00` 状态表记录本轮 `PASS`（引用本文件），提交时标注 `gate: G3`；不修改 `src/` 行为。
2. **按 `docs/00` §7 进入 v0.4（Concurrency + Backoff）**：并发上限、429 退避、无无限重试；v0.4 必须独立过 G4，**不得把 v0.4 与 v0.3 修复混在一起**。v0.5 收尾前再处理 §5 的 Should（尤其 S2 测量口径、S4 历史 Should、建议补 F10）。
3. **不要**在 G3 通过后回头重写已闭环的 resume 逻辑；本轮 R1 修复与回归测试已足够，额外改动只会增加回归面。

> 说明：本次终审只新增 `docs/07-g3-final-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-06`，未 commit。

---

## 8. 监管变更记录

- 2026-12-08：第三轮独立终审 `0d25448`（对照 `caf8c69` / `68d62f8` / `docs/05` / `docs/06`）。结论 **PASS（G3 通过）**：R1 闭环且无新 Must；42 tests、F1–F9 11/11、v0.2 两项 benchmark 未回退；未越界 v0.4；剩余 Should/Could 不阻塞 Gate。允许进入 v0.4，v0.4 须独立过 G4。
