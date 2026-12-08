# 06 · G3 独立复审（第二轮：复核 M1–M4 修复）

> 复审者：G3 supervisor（第二轮，独立于执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.3-resume-idempotency`
> 复审快照：HEAD `68d62f8`（`fix(v0.3): address G3 supervisor must items  gate: G3`）
> 对照：原 G3 实现 `caf8c69`；原独立评审 `docs/05-g3-supervisor-review.md`；修复提交 `68d62f8`
> 复审日期：2026-12-08
> 复审方式：读代码 + 全量测试 + 故障矩阵 + **自写独立探针**（仓库外 `/tmp`，不采信 commit message / `docs/00` §10.1 结论）
> 工作纪律：本复审只新增 `docs/06-g3-rereview.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-05`；未 commit。

---

## 0. 结论

**CONDITIONAL PASS（有条件通过；G3 仍不批准，剩 1 个新 Must）**

| 原 Must | 复核结果 | 说明 |
| :--- | :--- | :--- |
| M1 崩溃点 6 纯文本回合 / completed resume | **指定验收点已闭环，但修复引入新回归（见 R1）** | 三条指定断言全部通过；但「completed + checkpoint」判据把工具轮也当成收尾，导致工具轮 TX-7 提交后的崩溃窗口被误判为会话完成 |
| M2 状态机契约与 resolve 校验 | **闭环** | `docs/02` §3.1 与 `TOOL_CALL_TRANSITIONS` 集合完全一致；所有 `tool_calls.status` 写入均走 `_validate_transition`；非法转移抛错 |
| M3 PostToolUse 失败落 `events(error)` | **闭环** | 失败写 1 条 `error` 事件（`source=post_tool_hook`），`tool_calls.status` 保持 `succeeded` |
| M4 `dup_side_effects` / `lost_results` 不再伪造 0 | **最低口径闭环** | 不再输出字面量 0；`stats`/矩阵/报告统一给 `N/A` 并附说明；但测量标记从未置真，证据链偏弱（Should S2） |

- **不能给 PASS 的唯一原因（R1，新 Must）**：`68d62f8` 的 M1 修复把「latest turn 为 `completed` 且有 checkpoint」一律当作「会话已收尾」。由于 TX-7 对**工具轮**也会把 `turns.status` 写成 `completed`（`docs/02` §3.2 明确规定 `tool_phase → completed`），在「工具轮 TX-7 已提交、下一轮 TX-1 尚未开始」的崩溃窗口，`resume` 会直接返回 `status=completed`、`final_text=""`、`llm_calls=0`，**后续轮次被静默丢弃**。这是相对 `caf8c69` 的**新回归**，且现有测试与故障矩阵均未覆盖。
- 其余：`pytest` 41 passed；故障矩阵 11/11 PASS；G2 benchmark 指标未回退；未越界 v0.4。
- 结论：**修掉 R1 并补回归测试后重提 `gate: G3`，再次复审。G3 通过前不得开始 v0.4。**

---

## 1. 环境与复现

仓库未提交虚拟环境；系统自带 `python3`（3.9.6）无 `pytest`。本次使用原评审留下的 `/tmp/mh_g3_venv`（Python 3.12.16 + pytest 9.2.0 + python-dotenv）：

```bash
cd "/Users/Admin/Downloads/求职与项目/mini-harness"
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python -m pytest -q
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v03_fault_matrix.py
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v02_compaction.py
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python benchmarks/bench_v02_summary_compaction.py
# 独立探针（仓库外，含旧提交对照）
/tmp/mh_g3_venv/bin/python /tmp/probe_g3r.py
/tmp/mh_g3_venv/bin/python /tmp/probe_g3r_resolve.py
# 旧提交对照：git archive caf8c69 解包到 /tmp/mh_old 后运行同一探针
/tmp/mh_g3_venv/bin/python /tmp/probe_old_reg.py
```

`git status --porcelain` 在复审前后均为空（仅本轮新增 `docs/06` 后出现该 untracked 文件）。旧提交对照通过 `git archive caf8c69 | tar -x -C /tmp/mh_old` 完成，未改动仓库。

---

## 2. 证据

### E1 全量测试

```text
$ PYTHONPATH=src:. python -m pytest -q
.........................................                                [100%]
41 passed in 0.93s
```

（原 `caf8c69` 为 36 passed；新增 `tests/test_g3_must_fixes.py` 5 条回归测试，数目对得上。）

### E2 故障注入矩阵（复现归档报告）

```text
$ PYTHONPATH=src:. python benchmarks/bench_v03_fault_matrix.py
| case_id | scenario | tool_class | passed | dup_side_effects | unsafe_auto_replays | lost_results | resume_ms | db_integrity |
| F1 | Crash before LLM | - | PASS | N/A | 0 | N/A | 1.70 | ok |
| F2 | Crash after LLM before TX-3 | - | PASS | N/A | 0 | N/A | 1.54 | ok |
| F3 | Crash after intent before exec | keyed-idempotent | PASS | N/A | 0 | N/A | 1.57 | ok |
| F4a | Crash during idempotent tool | idempotent | PASS | N/A | 0 | N/A | 1.33 | ok |
| F4b | Crash during keyed-idempotent | keyed-idempotent | PASS | N/A | 0 | N/A | 1.42 | ok |
| F4c | Crash during unsafe tool | unsafe | PASS | N/A | 0 | N/A | 1.67 | ok |
| F5 | Crash after write before TX-6 | keyed-idempotent | PASS | N/A | 0 | N/A | 1.45 | ok |
| F6 | Crash mid-TX-7 checkpoint | - | PASS | N/A | 0 | N/A | 1.40 | ok |
| F7 | PreToolUse denial persisted across crash | blocked_by_hook | PASS | N/A | 0 | N/A | 1.47 | ok |
| F8 | keyed-idempotent timeout -> unknown -> probe | keyed-idempotent | PASS | N/A | 0 | N/A | 0.00 | ok |
| F9 | unsafe timeout -> unknown + waiting_human | unsafe | PASS | N/A | 0 | N/A | 1.43 | ok |

**Summary**: 11/11 passed (100.0% = True), total_dup_side_effects=N/A (0/11 cases measured),
total_unsafe_auto_replays=0, total_lost_results=N/A (0/11 cases measured), avg_resume_ms=1.50ms
```

与归档 `benchmarks/results/v03-fault-matrix-report.md` 的列值/`N/A` 口径一致；耗时是正常抖动（1.50ms vs 报告 ~1.6ms）。

### E3 独立探针（仓库外 `/tmp/probe_g3r*.py`，真实 SQLite 文件）

| 探针 | 结论 | 关键输出 |
|---|---|---|
| P1 M1 纯文本回合 + TX-7 事务内崩溃（崩溃点 6） | **PASS** | crash 后 `turn=completed / cp=None / events=[user_input,llm_response]`；resume `status=completed, final_text='FINAL ANSWER', llm_calls=0, cp_after=True, session=completed` |
| P1b 同一场景但有**旧 checkpoint**的多轮文本回合 | **PASS** | 第 2 轮 TX-7 崩溃后 resume：`final_text='FINAL ANSWER', llm_calls=0`，且第 1 轮 checkpoint 仍在 |
| P2 已完成 session 再 `resume` | **PASS** | `status=completed, final_text='DONE ONCE', llm_calls=0` |
| P3 PostToolUse 抛错 | **PASS** | `error_events=1`，payload=`{"source":"post_tool_hook","call_id":...,"error":"PostToolUse hook error on glob: RuntimeError: post-hook boom"}`；`tool_status=succeeded` |
| P4 completed 终态上 resolve | **PASS** | `succeeded -> retry/failed/succeeded` 全部 `REJECTED: ... cannot resolve`（且 `_validate_transition` 亦拒绝 `blocked_by_hook->executing`、`succeeded->executing`、`unknown->waiting_human`） |
| P4b 合法转移集合 | **PASS** | `waiting_human->intent/succeeded`、`unknown->executing/intent`、`executing->succeeded`、`intent->executing` 均 ALLOWED，与 `docs/02` §3.1 一致 |
| P5 `pending_human` → `resolve --retry` → resume | **PASS** | `waiting_human->intent`，resume 后 `file='ok'、attempts=1、status=completed`（只执行 1 次） |
| P6 `pending_human` → `resolve --as succeeded` → resume | **PASS** | 不执行工具（`file_exists=false`），resume 正常继续完成 |
| P7 `stats --db` / mock-demo | **PASS（最低口径）** | Markdown 表 `broken_pairs/dup_side_effects/lost_results = N/A`；`--json` 含 `measurement_note` |
| **P8 工具轮 TX-7 已提交后崩溃** | **FAIL（R1 新回归）** | 新提交：`status=completed, final_text='', llm_calls=0, num_turns=1, session=active`；旧提交 `caf8c69`：`final_text='SECOND TURN DONE', llm_calls=1, num_turns=2, session=completed` |
| P9 TX-7 提交后、session 未 completed 窗口 | **部分 FAIL（Should）** | resume 不再多调 LLM（M1/Should 已修），但 `session.status` 仍为 `active`，`stats.success_rate=0.0` |

### E4 v0.2 回归（G3 修复未破坏 G2）

```text
bench_v02_compaction.py          cache-stable: 48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / compactions 1/1/1
bench_v02_summary_compaction.py  cache-stable: 100,918 tok / prefix 100% / hit 79.52% / cost 0.008401 / success 100% / compactions 5/5/5
```

与 G2 归档一致，未回退。

### E5 无 v0.4 越界

```text
$ grep -rniE "429|529|backoff|semaphore|max_concurrency|ratelimit" src/ benchmarks/ tests/
（无匹配）
```

`git diff caf8c69..68d62f8 --stat` 仅涉及 9 个 G3 相关文件（src/loop/agent.py、src/storage/sqlite_store.py、src/cli.py、benchmark、report、docs/00/02/05、新增测试），无并发/退避代码。

---

## 3. 原 4 个 Must 的逐项复核

### M1（原 Must）崩溃点 6 纯文本回合 + completed resume — **指定验收点通过，但修复引入 R1**

复核点与证据：

1. **TX-3 已提交、TX-7 回滚后 resume 必须复用 `llm_response`、`llm_calls=0`、`final_text` 保留**：P1 通过（`final_text='FINAL ANSWER'`，`llm_calls=0`，resume 后补写 checkpoint，session=completed）；P1b 证明有旧 checkpoint 的多轮文本回合同样成立。
2. **已完成 session resume 不得额外调 LLM**：P2 通过（`llm_calls=0`）。
3. 代码路径核对：`agent.py:419-432` 以「`completed` 且存在该 turn 的 checkpoint」区分；`agent.py:453-470` 的 no-op 分支从 `llm_response` 取回 final_text；`_run_loop` 的 `persisted_llm_evt` 分支（`agent.py:542-559`）在无 pending tool_calls 时补写 TX-7 并结束。逻辑与 `docs/02` §5 #2/#6、`docs/04` F6 对齐。

**但**：「`completed` + 有 checkpoint」不是「会话已收尾」的充分条件——TX-7 对工具轮也会把 turn 置 `completed`。由此产生 **R1 新回归**（详见 §4）。

### M2（原 Must）状态机契约与 resolve 校验 — **闭环**

- `docs/02` §3.1（137–145 行）与 `sqlite_store.py:23-33` 的 `TOOL_CALL_TRANSITIONS` **集合完全一致**：
  - `intent → blocked_by_hook | waiting_human | executing`
  - `waiting_human → blocked_by_hook | executing | intent | succeeded | failed`
  - `executing → succeeded | failed | unknown`
  - `unknown → succeeded | failed | executing | intent`
  - `blocked_by_hook / succeeded / failed` 为终态
- `record_human_resolution` 在写库前统一调用 `_validate_transition`（`sqlite_store.py:705`）；全部 7 处 `UPDATE tool_calls SET status` 均经过 `_validate_transition`（tx4/tx5/tx6/resolve 三分支），未发现绕过路径。
- 探针 P4/P4b 验证：同一状态机上「非法转移拒绝、合法转移通过」均符合文档；P5/P6 验证 `resolve --retry` 与 `resolve --as succeeded` 的恢复行为正确（`--retry` 只执行一次，`--as succeeded` 不执行）。
- 残留（Should S3）：§3.1 对 `unknown → executing` 的限定语是「仅当幂等探测判定 `not_applied`」，但 `idempotent` 工具（如 `read_file`，无 probe）在崩溃点 4 的重放同样走 `unknown → executing`（`docs/02` §5 #4 明确「idempotent：安全重放」）。代码与行为正确，文档限定语应补上 `idempotent`。

### M3（原 Must）PostToolUse 失败写 `events(error)` — **闭环**

- `agent.py:348-352` 改为消费 `HookManager.fire_post_tool` 返回的 `errors` 列表，逐条 `record_post_tool_error`；`hooks/manager.py:58-68` 仍负责吞掉 hook 异常并返回消息，职责现在唯一，不再双吞。
- `sqlite_store.py:583-598` 只追加 `error` 事件（`source=post_tool_hook`），不改 `tool_calls.status`。
- 探针 P3：`error_events=1`、`tool_status=succeeded`，与 `docs/02` TX-6 注、`docs/03` §6.2 一致。回归测试 `test_post_tool_hook_failure_is_persisted_as_error_event` 有效。

### M4（原 Must）`dup_side_effects` / `lost_results` 不再是字面量 0 — **最低口径闭环（证据偏弱）**

- `sqlite_store.py:909-923`：两字段改为 `None`，并新增 `measurement_note`；`cli.py:53-89` 对 `None` 输出 `N/A`，`--json` 会带出 `measurement_note`；`format_stats_table`（mock-demo）同样不再伪造。
- `bench_v03_fault_matrix.py:30-44, 528-553, 561-580`：新增 `dup_measured/lost_measured`，未测量列输出 `N/A`，JSON 输出 `null` + `measurement_note`；归档 report 同步改为 `N/A` 并写明「不要读成 measured zero」。
- 与 `docs/04` §3 的「重复副作用 = 0 / 丢失结果 = 0」相比，本轮选择的是原评审允许的**降级分支**（证据不足时 `N/A` + 推导依据），因此 M4 按最低口径算闭环；但见 Should S2：`dup_measured/lost_measured` 在 11 个用例中**从未置 True**，即使 F3/F4b/F5 已经用 `writes` 计数、F1/F2/F6 已经用 `final_text` 判定——这使矩阵全部显示 `N/A (0/11 cases measured)`，与 report 里「F3/F5 assert … in passed」的表述存在口径落差，benchmark 文件头 docstring（第 6–9 行）仍写着「0 duplicate side effects / 0 lost results」，属于陈旧表述。

---

## 4. 新回归（Must，阻塞 PASS）

### R1（Must）工具轮 TX-7 提交后、下一轮 TX-1 之前的崩溃窗口被误判为会话完成

**位置**：
- `src/mini_harness/loop/agent.py:419-432`：`latest_turn.status == completed` 且 `get_checkpoint_for_turn(...) is not None` → `finalized_turn = latest_turn`；
- `src/mini_harness/loop/agent.py:453-470`：`finalized_turn` 分支直接返回 `RunSummary(status="completed", turns=0, final_text=该 turn 的 llm_response.text)`，不再进入后续轮次；
- `src/mini_harness/storage/sqlite_store.py:661-664`：TX-7 对**所有** turn 执行 `UPDATE turns SET status='completed'`；
- `docs/02` §3.2（147–154 行）：`tool_phase ──(全部工具终态 + checkpoint 落盘)──► completed`，即工具轮 checkpoint 提交后 turn 同样是 `completed`。

**触发场景（真实崩溃窗口）**：一轮工具执行完毕、TX-7 提交成功后，进程在下一轮 `TX-1` 之前被 kill。磁盘状态：

```text
latest_turn.status = completed
latest_turn 有 checkpoint            ← 工具轮 TX-7 已提交
session.status = active              ← 只有最终文本轮才会 update_session_status('completed')
llm_response(turn).tool_calls != []  ← 这是工具轮，后面还应有下一轮 LLM
```

**行为（`68d62f8`，实探针）**：

```text
regression tool-turn-after-TX7 resume:
{"status": "completed", "final_text": "", "llm_calls": 0, "num_turns": 1, "session_status_after": "active"}
```

即：`resume` 返回成功、不输出最终答复、不再调 LLM、后续轮次全部丢失，`session.status` 仍为 `active`（与 `RunSummary.status=completed` 自相矛盾，`stats.success_rate=0.0`）。

**对照（旧提交 `caf8c69`，同一探针）**：

```text
regression tool-turn-after-TX7 resume:
{"status": "completed", "final_text": "SECOND TURN DONE", "llm_calls": 1, "num_turns": 2, "session_status_after": "completed"}
```

旧实现会继续下一轮并正确收尾。**因此这是 `68d62f8` 的 M1 修复引入的新回归，不是原有缺陷。**

**为什么测试没抓到**：
- `tests/test_fault_injection_f1_f9.py` 的 F6 只覆盖「TX-7 事务内崩溃（WAL 回滚 → checkpoint 不存在）」，此时走 `resume_turn` 分支；
- 新增 `tests/test_g3_must_fixes.py` 只覆盖「纯文本回合 + TX-7 回滚」；
- 故障矩阵 11 个用例没有任何一个覆盖「TX-7 已提交、但会话仍有后续轮次」的持续运行窗口；矩阵的 11/11 PASS 不能证明该窗口正确。

**严重度**：多轮工具任务（G3 的主要场景）在任意一次「工具轮 checkpoint 提交后」被杀，`resume` 都会静默丢弃剩余任务并报告完成，属于「测试绿但语义漏洞」；必须修。

**修复方向（建议）**：
1. `finalized` 判定至少同时满足：该 turn 的 `llm_response.tool_calls` 为空（终端文本轮）**或** `session.status == 'completed'`；仅「工具轮 + 有 checkpoint」应视为「该轮已收尾，继续下一轮」，用 `start_turn_index = turn_index + 1` 继续 `_run_loop`（等价于旧实现），而不是返回。
2. no-op/finalize 分支补 `update_session_status(session_id, 'completed')`，使 P9/H1 窗口的 `stats.success_rate` 正确为 1.0。
3. 增加回归测试：
   - 「工具轮 TX-7 已提交后崩溃 → resume 必须继续调 LLM、产出最终文本、`session.status=completed`」；
   - 建议把该窗口加进故障矩阵（如 F10：`crash_after_checkpoint_commit`），避免再次漏测。
4. 复跑 `pytest -q` 与 `bench_v03_fault_matrix.py`。

---

## 5. Should / Could（不阻塞，但建议 R1 修复时一并处理）

### Should

1. **S1（与 R1 同根因）H1 窗口未收尾 session**：TX-7 提交后、`session.status` 未 completed 时，resume 已不再多调 LLM（原 Should 已修一半），但不把 `session.status` 置为 `completed`（探针 P9：`session=active, stats.success_rate=0.0`）。建议在 no-op/finalize 分支补 `update_session_status`。
2. **S2 M4 测量口径未落地**：`dup_measured/lost_measured` 在所有 11 个用例中始终为 `False`；而 F3/F4b/F5 用 `writes-1` 实测了重复执行、F1/F2/F6 用 `final_text` 实测了结果保留、F7 用 `attempt_count` 实测了重试。建议对这些「确实有测量」的用例置 `True` 并输出数值（其余保持 `N/A`）；同时清掉 `bench_v03_fault_matrix.py` 第 6–9 行「0 duplicate side effects / 0 lost results」的陈旧 docstring，并让 report 的口径与矩阵 Summary 的 `(n/11 measured)` 完全一致。`cli stats` 的人类可读表也建议把 `measurement_note` 打出来（当前只有 `--json` 带）。
3. **S3 `docs/02` §3.1 对 `unknown → executing` 的限定语漏了 `idempotent` 安全重放**（§5 #4 明确要求）。建议改为「经幂等探测判定 `not_applied`，或 `idempotent` 工具的安全重放，或人工 `resolve --retry` 批准」。
4. **S4 第一轮评审的其余 Should 仍然开放**（本轮未处理，未阻塞）：`events` 无 DB 级 append-only 保障；`checkpoint.event_seq` 少计 `checkpoint_saved` 自身；`ToolSpec.timeout_s/max_retries` 未被执行层使用；`pending_human` 权限路径此前无自动化测试（本轮 P5 已人工验证，建议落测试）；CLI `resume` 打印时机与 `docs/04` §5「启动时打印」不符；`sessions.last_checkpoint_id` 文档声明 FK 但实际无 FK；schema 有文档外列（`sessions.strategy`、`tool_calls.probe_meta_json`）需同步进 `docs/02`。

### Could

1. finalized no-op 的 `RunSummary` 固定 `turns=0`、`prefix_stable_rate=1.0`；建议文档说明「resume no-op 时 metrics 为 0/占位」，避免被误读为实测指标。
2. `stats` 的 `runs=1`、`median_*` 对单会话是总量/均值而非中位数（历史 Could，未变）。
3. `resume` 对「已完成 session」目前静默 no-op 返回 0；若希望更显式，可打印 `already_completed=true` 或提示，但不构成 Must。

---

## 6. G3 Gate 逐项验收对照

| 验收项 | 本轮结果 | 证据 |
|---|---|---|
| 故障矩阵 6 点 + F8/F9 | 11/11 PASS；但矩阵不含「工具轮 TX-7 已提交后」窗口 | E2 |
| 重复副作用 / 丢失结果 = 0 | 以 `N/A` + 说明降级（M4 最低口径）；矩阵列不再是伪造 0 | E2、P7、S2 |
| `idempotent`/`keyed-idempotent` 探测、`unsafe` 不重放 | 通过（F3–F9、P5） | E2、E3 |
| 崩溃点 6 纯文本回合恢复（M1） | **通过**（P1/P1b：`llm_calls=0`、final_text 保留） | E3 |
| 已完成 session resume 幂等（M1） | **通过**（P2） | E3 |
| ToolCall 状态机文档/代码一致（M2） | **通过**（集合完全一致、resolve 校验） | E3、代码 |
| PostToolUse 失败审计（M3） | **通过**（`events(error)` + status 不变） | P3 |
| 不越界 v0.4 | **通过** | E5 |
| 是否存在「测试绿但实现漏洞」 | **存在**：R1（工具轮 TX-7 提交后 resume 提前结束） | E3-P8、旧提交对照 |

---

## 7. 下一步只做什么

**只做以下 4 件事，不要开始 v0.4（并发限流/429 退避）：**

1. **修 R1**：把 `finalized` 判定改为「终端文本轮（`llm_response.tool_calls` 为空）且 checkpoint 已提交」，或「`session.status == 'completed'`」；工具轮 checkpoint 已提交但会话未完成时，继续 `start_turn_index = turn_index + 1` 跑后续轮次，**不要返回 completed**；同时在 no-op/finalize 分支补 `update_session_status('completed')`（S1）。
2. **补回归测试**：新增「工具轮 TX-7 提交后崩溃 → resume 必须继续、`llm_calls>=1`、`final_text` 为最终答复、`session.status=completed`」；建议加故障矩阵 F10（`crash_after_checkpoint_commit`），并补 `pending_human` 的自动化测试（S4 的一部分）。
3. **收尾 M4 证据（Should，建议同批做）**：给 F3/F4b/F5/F1/F2/F6/F7 中真正有测量的用例置 `dup_measured/lost_measured=True`，清陈旧 docstring，统一 report/矩阵/CLI 的 `N/A` 口径（S2）。
4. **重跑并重提**：`pytest -q` + `bench_v03_fault_matrix.py` + G2 benchmark 回归；更新 `docs/00` 状态表；提交 `gate: G3`，等第三轮复审。**G3 通过前不得开始 v0.4。**

---

## 8. 监管变更记录

- 2026-12-08：第二轮独立复审 `68d62f8`（对照 `caf8c69` / `docs/05`）。结论 **CONDITIONAL PASS**：M2/M3/M4（最低口径）闭环，M1 指定场景闭环；**新发现 R1（工具轮 TX-7 提交后 resume 提前结束，相对 `caf8c69` 的回归）**，为唯一剩余 Must；G3 仍不批准，禁止进入 v0.4。
