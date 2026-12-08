# 05 · G3 独立监管评审（Crash-Consistent Resume + Idempotency）

> 监管者：G3 supervisor（独立于执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.3-resume-idempotency`
> 评审快照：HEAD `63a10b1`；G3 实现提交 `caf8c69`（`feat(v0.3): crash-consistent resume  gate: G3`）
> 评审日期：2026-12-08
> 评审方式：独立复核代码 + 全量测试 + 故障矩阵 + 自写探针（不采信 commit message 与 `00`/`10.1` 的既有结论）

---

## 0. 结论

**CONDITIONAL PASS（有条件通过，G3 暂不批准）**

- **已达到的部分（硬证据）**：`pytest` 36 passed；故障矩阵 11/11 PASS；6 个文档崩溃点的**工具轮**恢复语义基本正确；`idempotent`/`keyed-idempotent` 无重复副作用（`write_file`/`edit_file` 内容哈希探测可用）；`unsafe` 崩溃/超时挂起 `waiting_human`、不自动重放；`resolve` 审计事件可用；未越界实现 v0.4。
- **不能直接给 PASS 的原因（4 个 Must）**：
  1. **崩溃点 6（TX-7 写 checkpoint）在「纯文本回合」上恢复失败**：resume 丢掉已落库的 LLM 结果并重新调用 LLM，直接违反 `02` §5 #2/#6 与 `04` F6 的「丢失结果 = 0」。现有 F6 测试只用工具回合，掩盖了该漏洞。
  2. **ToolCall 状态机与 `02` §3.1 契约不一致**：代码允许 `unknown → executing`，而文档明确只允许 `unknown → succeeded | failed`；`resolve` 直接写入 `waiting_human/unknown → intent`，绕过 `InvalidStateTransitionError` 校验。文档本身也存在自相矛盾（崩溃点 4 的「未生效则重放」需要 `unknown → executing`），必须统一。
  3. **PostToolUse 失败没有写入 `events(error)`**：`agent.py` 的 `try/except` 是死代码，因为 `HookManager.fire_post_tool` 自己吞掉异常；违反 `02` TX-6 与 `03` §6.2 的明确要求。
  4. **v0.3 必报指标 `dup_side_effects` / `lost_results` 是硬编码 0**（CLI `stats` 与故障矩阵 7/11 个用例），不是测量值；与 AGENTS.md「不得伪造指标」及 `04` §3 的证据要求冲突。
- 结论：**G3 的核心工具恢复路径已成型，但 Gate 证据链与状态机契约尚未闭环。修完 Must 并补回归测试后重提 `gate: G3`，再复审。G3 通过前不得开始 v0.4。**

---

## 1. 环境与复现方式（诚实说明）

仓库没有提交虚拟环境；系统自带 `python3` 无 `pytest`。本次评审用 Python 3.12.16 + 临时 venv（`pytest 9.2.0`、`python-dotenv`），**未修改仓库任何业务代码**：

```bash
/opt/homebrew/bin/python3.12 -m venv /tmp/mh_g3_venv
/tmp/mh_g3_venv/bin/python -m pip install -q pytest python-dotenv
cd "/Users/Admin/Downloads/求职与项目/mini-harness"
PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python -m pytest -q
```

---

## 2. 证据：命令与关键输出

### E1 全量测试

```text
$ PYTHONPATH=src:. python -m pytest -q
....................................                                     [100%]
36 passed in 0.96s
```

### E2 故障注入矩阵（复现归档报告）

```text
$ PYTHONPATH=src:. python benchmarks/bench_v03_fault_matrix.py
| F1 | Crash before LLM | - | PASS | 0 | 0 | 0 | 1.64 | ok |
| F2 | Crash after LLM before TX-3 | - | PASS | 0 | 0 | 0 | 1.99 | ok |
| F3 | Crash after intent before exec | keyed-idempotent | PASS | 0 | 0 | 0 | 1.74 | ok |
| F4a | Crash during idempotent tool | idempotent | PASS | 0 | 0 | 0 | 1.39 | ok |
| F4b | Crash during keyed-idempotent | keyed-idempotent | PASS | 0 | 0 | 0 | 1.40 | ok |
| F4c | Crash during unsafe tool | unsafe | PASS | 0 | 0 | 0 | 1.44 | ok |
| F5 | Crash after write before TX-6 | keyed-idempotent | PASS | 0 | 0 | 0 | 1.46 | ok |
| F6 | Crash mid-TX-7 checkpoint | - | PASS | 0 | 0 | 0 | 1.41 | ok |
| F7 | PreToolUse denial persisted across crash | blocked_by_hook | PASS | 0 | 0 | 0 | 1.60 | ok |
| F8 | keyed-idempotent timeout -> unknown -> probe | keyed-idempotent | PASS | 0 | 0 | 0 | 0.00 | ok |
| F9 | unsafe timeout -> unknown + waiting_human | unsafe | PASS | 0 | 0 | 0 | 1.55 | ok |
**Summary**: 11/11 passed, total_dup_side_effects=0, total_unsafe_auto_replays=0, total_lost_results=0, avg_resume_ms=1.56ms
```

与归档 `benchmarks/results/v03-fault-matrix-report.md` 一致（耗时数值有正常抖动：1.56ms vs 1.71ms）。

### E3 SQLite 结构（6 表 / WAL / FK / 事务）

```text
journal_mode = wal
tables = ['checkpoints', 'events', 'sessions', 'tool_calls', 'turns', 'usages']   # 6 张，与 02 一致
sessions.last_checkpoint_id: 无 FK 回溯（02 声明 FK -> checkpoints.checkpoint_id）
extra columns vs 02: sessions.strategy, tool_calls.probe_meta_json
per-conn: PRAGMA foreign_keys=1, synchronous=2(FULL)
```

### E4 无 v0.4 越界

```text
$ grep -rn "429|529|backoff|Semaphore|max_concurrency|RateLimit" src/ benchmarks/ tests/
（无匹配；仅 builtins.py 进程组 SIGTERM/SIGKILL 属于 C3 超时终止，不是 v0.4）
```

### E5 独立探针（仓库外 `/tmp/probe_g3*.py`，连接真实 SQLite 文件）

| 探针 | 结论 | 关键输出 |
|---|---|---|
| A1 PostToolUse 失败不覆盖 `succeeded` | PASS | `status=succeeded` |
| A2 PostToolUse 失败写 `events(error)`（02 TX-6 / 03 §6.2） | **FAIL** | `error_events=0` |
| B1 `unknown → executing` 是否被状态机拒绝（02 §3.1） | **FAIL** | `unknown->executing accepted` |
| C1 `waiting_human → intent` 是否被校验拒绝 | **FAIL** | `waiting_human->intent accepted (no transition validation)` |
| D1/D2 `events` 是否 DB 级 append-only（02 §2.3） | **FAIL** | `UPDATE events` 成功改 1 行；`triggers=[]` |
| E1 `edit_file` 执行后、TX-6 前崩溃 → 探测 applied、0 重复编辑 | PASS | `edits=1 content='alpha BETA gamma'` |
| F1 `unsafe` 实际执行后崩溃 → `unknown + waiting_human`、0 重放 | PASS | `ran_once=True status=waiting_human attempts=1` |
| G1 `checkpoint.event_seq` 语义（02 §2.5） | **FAIL** | `event_seq=2`，但共 3 个事件、`checkpoint_saved.seq=3` |
| H1 TX-7 提交后、session 未 completed 之间崩溃 | **FAIL** | resume 额外调用 LLM 1 次 |
| I1–I3 `pending_human` 权限挂起 → `resolve --retry` → resume 只执行 1 次 | PASS | `writes=1 status=completed` |
| J'1 F7 blocked_by_hook 恢复不再触发 PreToolUse、不重试 | PASS | `fires_before=1 fires_after=1 attempts=0` |
| K1 TX-3 崩溃无半截状态 | PASS | `usages=0 calls=0 turn=llm_calling` |
| L1–L4 CLI：resume 退出码 3 / resolve 0 / resume 0 / stats 0 | PASS | rc = 3/0/0/0 |
| M1 `stats` 的 dup/lost 是否测量值 | **FAIL** | `dup_side_effects=0 lost_results=0`（代码字面量） |
| 多工具回合部分执行后崩溃恢复：每个工具只执行一次 | PASS | `writes=2`，两个文件内容正确 |
| **T1 崩溃点 6（TX-7）在纯文本回合上** | **FAIL** | `llm_calls=1 final_text='UNEXPECTED SECOND ANSWER'`，原 `FINAL ANSWER` 丢失 |
| 对已完成 session 再执行 `resume` | **FAIL（Should 级）** | 额外 LLM 1 次，`final_text='EXTRA TURN ON FINISHED SESSION'` |

T1 的复现要点（关键，Must-1）：

```python
# 纯文本回合，在 TX-7 内部（checkpoint INSERT 后、COMMIT 前）崩溃
fi.arm("during_tx7_checkpoint", 1)
AgentHarness(llm=MockLLMClient([ScriptedTurn(text="FINAL ANSWER")]), ...).run("answer me", session_id="s_txt")
# 崩溃后磁盘状态：
#   turns.status = completed（TX-3 对无 tool_use 回合就写了 completed）
#   checkpoints = 空（TX-7 回滚）
#   events = [user_input, llm_response(text="FINAL ANSWER")]
# resume 后：latest_turn.status == completed -> start_turn_index + 1 -> 重新调 LLM
#   llm_calls=1, final_text='UNEXPECTED SECOND ANSWER'（原结果只在 events 里，未被读取）
```

### E6 v0.2 回归（确认 G3 未破坏 G2）

`bench_v02_compaction.py` 复现 `cache-stable`：`48,192 tok / prefix 100% / hit 92.14% / cost 0.002696 / success 100% / compactions 1/1/1`，与 G2 归档一致。

---

## 3. 阻塞项（Must，修完才能判 G3 PASS）

### M1（Must，最高优先级）崩溃点 6 / TX-3 之后的纯文本回合恢复会丢失已落库结果并重复调用 LLM

**位置**：
- `src/mini_harness/storage/sqlite_store.py:352`：TX-3 对无 `tool_use` 的回合直接写 `turns.status='completed'`；
- `src/mini_harness/loop/agent.py:417-423`：resume 以 `latest_turn.status == 'completed'` 作为「该回合已收尾」的判据，直接 `start_turn_index + 1`；
- `src/mini_harness/loop/agent.py:511-557`：只有走到「存在 persisted LLM 事件」分支才会复用落库结果；该分支因上面的提前判定而不可达。

**行为**：TX-3 已提交（`llm_response` 事件与 `usages` 已落库）但 TX-7 checkpoint 尚未提交时崩溃（崩溃点 6 的精确窗口），resume 不读事件、不补写 TX-7，而是新开一轮 LLM。结果：已完成的最终文本被覆盖（丢失结果），并对同一用户输入重复推理（过 TX-3 后 LLM 重复调用）。

**违反**：
- `docs/02-state-model.md` §5 #2：「若响应已过 TX-3 落库，则直接读取落库结果，绝不重复调 LLM」；
- `docs/02-state-model.md` §5 #6：「resume 从旧检查点 + events/tool_calls 完整重建当前轮结果并重新执行 TX-7」；
- `docs/04` F6：「丢失结果 = 0」。

**为什么测试没抓到**：`tests/test_fault_injection_f1_f9.py:237-261` 的 F6 只用了 `write_file` 工具回合；工具回合在 TX-3 被写成 `tool_phase`，走了正确分支。纯文本回合（含 F6 的最终答复）没有覆盖。

**修复方向（建议）**：
- resume 判定「已完成」必须同时满足 `turn.status == completed` **且** 该 `turn_id` 已有 `checkpoints` 记录（或 `sessions.last_checkpoint_id` 指向该回合的 checkpoint）；
- 对「TX-3 已提交但无 checkpoint」的回合：从 `events(llm_response)` 重建 history，无 pending tool_calls 时直接补 TX-7 并结束，不再调 LLM；
- 增加回归测试：F6 增加 text-only 变体，断言 `llm_calls == 0` 且 `final_text == "FINAL ANSWER"`。

### M2（Must）ToolCall 状态机与 `docs/02` §3.1 契约不一致，且 `resolve` 绕过校验

**位置**：
- `src/mini_harness/storage/sqlite_store.py:23-31`（`TOOL_CALL_TRANSITIONS`）：`unknown` 允许 `executing`；
- `docs/02-state-model.md:137-142`：明确 `unknown → succeeded | failed`，`blocked_by_hook/succeeded/failed` 终态，并要求「非法转移抛 `InvalidStateTransitionError`」；
- `src/mini_harness/storage/sqlite_store.py:669-764`（`record_human_resolution`）：直接 `UPDATE` 为 `intent`（`waiting_human → intent`、`unknown → intent`），**没有调用 `_validate_transition`**。

**说明**：`unknown → executing` 是崩溃点 4「keyed-idempotent 未生效则重放」所必需的，因此**文档自身矛盾**（§3.1 禁止，§5 #4 要求）。这不是单纯代码越权，但 G3 的核心交付物就是状态机契约，必须在文档与代码之间二选一并强制校验：
- 若保留重放：在 `docs/02` §3.1 显式加入 `unknown → executing`（仅经 probe 判定 `not_applied` / 人工 `resolve --retry`），并让 `record_human_resolution` 走统一校验；
- 若不允许：把重放路径改为「先回 `intent` 再走 TX-5」并同样在文档定义。
另外 `resolve` 的所有状态写入都应经 `_validate_transition`（或专门的 resolve 转移表），否则「代码层强制校验」不成立。

### M3（Must）PostToolUse 失败未持久化为 `events(error)`（审计缺失）

**位置**：
- `src/mini_harness/loop/agent.py:348-352`：`try: self.hooks.fire_post_tool(...) except Exception: self.store.record_post_tool_error(...)`；
- `src/mini_harness/hooks/manager.py:58-68`：`fire_post_tool` 内部已 `except Exception` 捕获并 `logger.warning`，只返回 `errors` 列表，**不会抛异常**。

**行为**：PostToolUse hook 抛错时，`tool_calls.status` 保持 `succeeded`（这点正确，探针 A1 PASS），但 `events(error)` 永远不会写入（探针 A2：`error_events=0`）；`record_post_tool_error` 实际不可达，`errors` 返回值被忽略。

**违反**：`docs/02-state-model.md` TX-6 注（「PostToolUse 失败只记 `events(error)`」）、`docs/03-tool-contract.md` §6.2（「记录 `events(error)`」）。

**修复方向**：不要依赖异常，使用 `fire_post_tool` 返回的 `errors` 列表逐条 `record_post_tool_error`；或让 `fire_post_tool` 选择向上抛并由 agent 统一处理（二选一，不能两处都吞）。

### M4（Must）v0.3 必报指标 `dup_side_effects` / `lost_results` 为硬编码 0，不是测量值

**位置**：
- `src/mini_harness/storage/sqlite_store.py:883-894`（`get_session_stats`）：`"dup_side_effects": 0, "lost_results": 0` 字面量；
- `src/mini_harness/cli.py:71-84`（`format_stats_table`）：同样字面量；
- `benchmarks/bench_v03_fault_matrix.py`：F1/F2/F6/F8/F9 的 dup/lost 直接写 0（如 `:62-78`、`:446-456`、`:482-492`），F7 的 `dup_side_effects` 实为 `attempt_count`（`:405-420`），F4c 的 `unsafe_auto_replays` 由「崩溃点在工具执行前、marker 不可能存在」推导（`:273`）。

**问题**：`docs/04` §3 要求把「重复副作用次数 / 丢失结果次数」作为 v0.3 必报指标，AGENTS.md 硬规则禁止伪造指标。当前 CLI `stats` 的输出看起来是测量值，但系统没有任何计数器能产生它；矩阵表的部分列同理（虽然状态断言间接约束了行为，但列值本身不是测量）。

**修复方向**：最小可行是**从账本/事件计算**（例如：同一 `idempotency_key` 的 `attempt_count` 超过 1 且工具为 `keyed-idempotent` 记为疑似重复副作用；`llm_response` 事件存在但未进入 checkpoint/未返回模型的结果记为丢失结果），或在证据不足时明确输出 `N/A` 并说明推导依据。不要继续输出字面量 0。

---

## 4. 非阻塞建议（Should / Could）

### Should

1. **崩溃窗口「TX-7 提交后、session.completed 前」**（探针 H1）：resume 会额外调用 LLM 一轮。虽不在 6 个文档崩溃点内，但与 M1 同根因，建议一并修复：用 `sessions.status == 'completed'` 或 checkpoint 内容判断「finalized」。
2. **对已完成 session 执行 `resume` 会新开一轮 LLM**（探针）：CLI 语义上应 no-op 返回 0，或明确报错提示已结束；否则可能产生非预期的工具副作用。建议与 H1 一起修。
3. **F4/F8/F9 的注入点都在 handler 执行之前**：F4a/b/c 在 TX-5 后、`tools.execute` 前崩溃；F8/F9 的 `tool_timeout` 也在执行前注入。因此「tool 执行中崩溃」实际只覆盖了「未执行」这一种磁盘状态，「已执行未落库」由 F5 覆盖；对 `bash` 的真实超时（`subprocess.TimeoutExpired` + 进程组终止）没有任何测试。建议：用可计数/可留痕的真实命令覆盖「已执行」分支，并至少保留一条 F4b 的「probe applied」用例（当前仅 F5 覆盖 applied）。
4. **`ToolSpec.timeout_s` / `max_retries` 未被执行层使用**：`ToolRegistry.execute`（`tools/base.py:104-114`）直接调用 handler，`agent.py` 也没有按 spec 包超时；只有 `bash` handler 内部用默认 60s。`read_file/glob/grep/write_file/edit_file` 声明的 10–15s 硬超时实际不生效，C3 超时矩阵只能由 FaultInjector 模拟。建议在 `_run_tool_with_tx5_tx6` 用 `spec.timeout_s` 包裹执行（跨平台下至少对 file 工具可用线程/信号实现）。
5. **`events` 表没有 DB 级 append-only 保障**：`docs/02` §2.3 明文「禁止 UPDATE/DELETE」，实测 `UPDATE events` 成功（D1/D2）。当前业务代码确实只 append，但缺少 trigger/只读视图兜底。建议加 `BEFORE UPDATE/DELETE ON events` trigger 或在文档降级为「约定」。
6. **`checkpoint.event_seq` 语义偏差**：`sqlite_store.py:624-658` 先取 `MAX(seq)` 再插入 `checkpoint_saved`，导致 `event_seq` 比实际覆盖事件少 1（探针 G1）。`resume` 的 `replayed_events` 因此把 `checkpoint_saved` 自己算进 replay。建议 `event_seq` 取 `checkpoint_saved` 的 seq（或字段改名并写明「不含 checkpoint_saved」）。
7. **schema 与 `docs/02` 的细节偏差**：`sessions.last_checkpoint_id` 无 FK（文档声明 FK）；`sessions.strategy`、`tool_calls.probe_meta_json` 是文档外新增列。建议更新 `02` 表结构，避免「文档即契约」失效。
8. **CLI `resume` 的打印时机与 `docs/04` §5 不符**：文档写「启动时打印 `loaded_checkpoint_seq | replayed_events | ... | resume_ms`」，实现是 resume 全部执行完才打印（`cli.py:229-232`），且 `pending_tool_calls` 是启动快照；`resume_ms` 也只含上下文重建。建议先打印 resume 行再执行，或更新文档口径。
9. **`pending_human` 权限路径无自动化测试**：`make_workspace_permission_hook` 只会返回 `deny_policy/deny_user`，套件里没有 `pending_human` 用例；我用手写 hook 验证了「挂起 → `resolve --retry` → resume 只执行一次」是通的，建议补进 `tests/`，否则 C5 属于「实现存在但无回归」。
10. **fault-matrix 报告列语义**：F7 的 `dup_side_effects` 取了 `attempt_count`（`bench_v03_fault_matrix.py:409-417`）；F4c 的 `unsafe_auto_replays` 由 marker 推导（崩溃在 bash 执行前，marker 必然不存在）。建议列名与测量口径对齐，避免报告被解读成「所有列都是实测」。

### Could

1. `resume` 后 `RunSummary.turns` 只统计恢复后新发生的 LLM 轮次（探针 L3 输出 `turns=1`），与「会话总轮次」语义不同；建议在报表/文档里标明。
2. `get_tool_call_by_idempotency_key` 当前未被调用；账本去重实际依赖 `(session_id, tool_use_id)` / `call_id` 行复用。建议要么使用它，要么在文档说明「幂等键用于唯一约束与审计，不作为查询入口」。
3. `stats` 的 `runs=1`、`median_*` 对单会话是总/均值而非中位数；字段名建议在 v0.5 统一。
4. `_tx_immediate` 在 `BEGIN IMMEDIATE` 失败时 `ROLLBACK` 可能掩盖原异常；建议判断事务状态后再回滚。
5. 状态枚举（`turns.status` / `tool_calls.status` / `side_effect`）无 DB CHECK 约束；建议在 schema 增加 CHECK 或统一由应用层校验（状态机已部分做了）。

---

## 5. 逐项验收对照（G3 Gate）

| 验收项 | 结果 | 证据 |
|---|---|---|
| SQLite WAL / 6 表 / TX-1..TX-7 | 基本一致（有 2 个文档外列、1 个 FK 缺失、event_seq 偏差） | E3 / 探针 G1 |
| ToolCall 状态机合法性 | **不一致**（`unknown→executing`、resolve 绕过校验） | 探针 B1/C1 |
| resume 对 6 个崩溃点 | 工具轮通过；**崩溃点 6 纯文本回合失败** | E2 + 探针 T1 |
| F1–F9 覆盖 6 点 + 权限 + 超时 | 11/11 存在且硬断言；F6 覆盖有盲区、F4/F8/F9 只覆盖「执行前」状态 | E2、代码阅读 |
| 幂等键 / 内容哈希探测 / unsafe 不重放 | 通过（`write_file`/`edit_file` probe 有效） | 探针 E1/F1/M1 |
| `resolve` / 权限拒绝恢复 / PostToolUse | resolve 与拒绝恢复通过；**PostToolUse events(error) 缺失** | 探针 A2/I/J'/L |
| 是否越界 v0.4 | 未越界 | E4 |
| 是否存在「测试绿但实现漏洞」 | **存在**：M1（F6 文本回合）、M3（死代码）、M4（硬编码指标） | 探针 A2/T1/M1 |

---

## 6. 下一步只做什么

**只做以下 5 件事，不要开始 v0.4（并发限流/429 退避）：**

1. 修 M1：resume 以「turn.completed **且** 该回合有 checkpoint」判断收尾；纯文本回合崩溃点 6 时从 `events(llm_response)` 重建并补写 TX-7，禁止重复调 LLM。
2. 修 M2：在 `docs/02` §3.1 与代码之间统一状态机（含 `unknown → executing` 的重放条件、`resolve --retry` 的合法转移），并让 `record_human_resolution` 也走 `_validate_transition`。
3. 修 M3：PostToolUse 失败必须落 `events(error)`（用返回的 errors 列表或统一抛出，不能双吞）。
4. 修 M4：`stats` 与故障矩阵的 `dup_side_effects` / `lost_results` 改为从账本/事件计算，或明确 `N/A` 并写推导依据，不得输出字面量 0。
5. 补回归测试并重跑：
   - F6 text-only 崩溃（断言 `llm_calls == 0`、`final_text` 保留）；
   - completed session 上 `resume` 幂等（无额外 LLM 调用）；
   - PostToolUse 失败写 `events(error)` 且 status 仍 `succeeded`；
   - 状态机非法转移（`succeeded→executing`、`waiting_human→intent` 未审批）抛错；
   - 重跑 `pytest -q` + `bench_v03_fault_matrix.py`，更新 `docs/00` 状态表后提交 `gate: G3`，等复审。

> 说明：本次评审只新增 `docs/05-g3-supervisor-review.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-04`，未 commit。

---

## 7. 监管变更记录

- 2026-12-08：首次独立评审 `caf8c69`（HEAD `63a10b1`）。结论 **CONDITIONAL PASS**；4 个 Must（M1 崩溃点 6 文本回合、M2 状态机契约、M3 PostToolUse 审计、M4 硬编码指标）；G3 暂不批准，禁止进入 v0.4。
