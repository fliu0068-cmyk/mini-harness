# 12 · G5 第二轮独立复审（复核 `docs/11` 的 4 个 Must）

> 评审者：G5 supervisor 第二轮（独立于 v0.5 执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.5-benchmark-demo`
> 评审快照：HEAD `e15e08c`（`docs: address G5 review must items`）
> 上一轮评审：`docs/11-g5-supervisor-review.md`（CONDITIONAL PASS，4 个 Must，评审快照 `2c527f0`）
> 评审日期：2026-12-08
> 评审方式：读 `docs/11` 原文 + `docs/00` / `README` / `docs/08` / `docs/10` + `git show e15e08c` + 全量测试 + 一键 demo + **按 HEAD 文档命令实跑 README §5.1 并逐字节比对示例**
> 工作纪律：本轮只新增 `docs/12-g5-rereview.md`；未修改 `src/`、`tests/`、`benchmarks/`、`docs/00-11`、`README.md`；未 commit。

---

## 0. 结论

**CONDITIONAL PASS（4 个 Must 中 3 个闭环，1 个仍有残留）**

| Must（`docs/11` §4） | 本轮判定 | 摘要 |
| :--- | :---: | :--- |
| M1 README“新进程 resume” | **闭环** | README:55 已改为“同进程内重建 `AgentHarness` 实例（模拟 SIGKILL；不是 subprocess/新进程）”，与源码一致 |
| M2 README §5.1 示例不可复现 | **闭环** | 按文档命令在 HEAD 实跑，关键 3 行与 README:159-161 **逐字节一致**（`24eafd65`、549/606、1155、0.000204、`readme_demo`），命令参数已补全 |
| M3 S5/S6 未拆开 + S6 未闭环 | **未完全闭环** | README:282-283 与 `docs/00` §10.1:655-656 已正确拆分并如实写 S6“部分补齐/书面接受”；但 **`docs/08` 仍有 3 处把“内存保留上限”写成 `S5/S6`，其中 :107 明写“v0.5 修复 S5/S6”**——仍宣称 S6 已修，且与 README 的“S6 部分补齐”相互矛盾 |
| M4 C2/C4/C5“均写入 README”不成立 | **闭环** | README §9 新增第 11 条 C5；`docs/00` §10.1:660-661 已改为 C2/C4→README 第 7/10 项、C5→第 11 项，逐条核对成立 |

**结论说明：**

- **代码、测试、demo、benchmark 未变**：`e15e08c` 只改 `README.md` + `docs/00-supervisor-review.md`（+18/−9），`src/`、`tests/`、`benchmarks/`、`scripts/` 零改动；`pytest -q` 仍 **66 passed**，demo 仍 **4/4 PASS**，README §5.1 输出可逐字节复现。文档修改**未引入 M1/M2/M4 方向的新矛盾**。
- **唯一残留是 M3 的“S5/S6 混写”没有清干净**：`docs/11` §4 只点名了 README 与 `docs/00` 的位置，执行 Agent 也按该范围修了；但同一错误表述在 `docs/08-v0.4-concurrency.md` 里还有 3 处（`docs/08` 是 G4 文档、v0.5 提交改过它）。按本轮任务“S6 不再宣称全修”的字面验收标准，这仍是不实表述，因此不能给 PASS。
- 该 Must **只需改 `docs/08` 3 行文字**，不涉及代码/测试/benchmark，也不需要重跑 benchmark；修完后 G5 可 PASS。

---

## 1. 环境与复现

沿用仓库外 venv（未在仓库内建 venv、未改仓库配置）：

```bash
VENV=/tmp/mh_g3_venv/bin/python         # Python 3.12.16 / pytest 9.2.0
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

# 全量测试（本轮复跑 2 次）
PYTHONPATH=src:. $VENV -m pytest -q

# 一键 demo（确定性 Mock；无网络、无 API key）
$VENV scripts/demo.py
$VENV scripts/demo.py --real-smoke      # 缺凭据应 SKIP，不应失败

# 按 README §5.1 的命令实跑（先确保 db 为全新，否则 UNIQUE 冲突，见 §6 Should-2）
rm -f /tmp/readme_demo.db*
PYTHONPATH=src $VENV -m mini_harness.cli run "Investigate the repo and summarize" \
  --strategy cache-stable --workdir . --db /tmp/readme_demo.db --session-id readme_demo --mock

git status --porcelain
```

本轮开始时工作区只有上一轮评审文件 `docs/11-g5-supervisor-review.md`（untracked，见 §6 Should-5）；结束时仅新增 `docs/12-g5-rereview.md`；`git rev-parse HEAD` = `e15e08cd1837e27866af1acfefd2d4c6960c8ce3`。

---

## 2. Must 逐条验收证据

### M1（闭环）故障矩阵“新进程 resume”已改为“同进程内重建实例”

- `README.md:55` 现文：「全部真实 SQLite 文件 + **同进程内重建 `AgentHarness` 实例**执行 `resume`（用故障注入器模拟 SIGKILL；不是 subprocess/新进程）。」
- 源码核对：`benchmarks/bench_v03_fault_matrix.py` 只 import `FaultInjector / SimulatedCrashError / SQLiteStore / AgentHarness`，**没有 import `subprocess` / `multiprocessing`**；每个 case 在 `except SimulatedCrashError` 后于同一进程内 `AgentHarness(...).resume(...)`（`grep -n "AgentHarness\|subprocess\|multiprocessing"` 已逐项确认）。
- 交叉一致：`docs/10:104` 写“真实 SQLite 文件 + 模拟 `SIGKILL` 后**新实例** resume”，与 README 不矛盾。

**判定：闭环。**

### M2（闭环）README §5.1 示例在 HEAD 可按命令逐字复现

按 `README:153-156` 的完整命令实跑（venv Python，workdir=仓库根，`--db /tmp/readme_demo.db` 先删除旧文件）：

```text
turn=1 | core_hash=24eafd65 | core_changed=0 | full_hash=34bf40c1 | in_tok=549 | out_tok=20 | cache_hit=0 | cache_miss=549 | cost_usd=0.000162 | latency_ms=1 | tools_called=glob
turn=2 | core_hash=24eafd65 | core_changed=0 | full_hash=eb6c9a91 | in_tok=606 | out_tok=24 | cache_hit=549 | cache_miss=57 | cost_usd=0.000041 | latency_ms=1 | tools_called=-
session_id=readme_demo | status=completed | turns=2 | total_in=1155 | total_out=44 | prefix_stable_rate=100.00% | cache_hit_rate=47.53% | total_cost_usd=0.000204
```

将 README:159-161 与实跑输出前三行做 `diff`：**无差异（README_EXAMPLE_MATCHES_EXACTLY）**，退出码 0。`core_hash=24eafd65`、`in_tok=549/606`、`total_in=1155`、`total_cost_usd=0.000204`、`session_id=readme_demo` 全部命中任务给定的核对项。

命令完整性：prompt、`--strategy cache-stable`、`--workdir .`、`--db`、`--session-id`、`--mock` 均已写出；`--max-turns` 走默认值（2 轮），与输出 `turns=2` 一致。结论：**不再是“文档命令产不出的旧工作区残留数字”**。

另做敏感性检查：在 `docs/` 下临时增加 1 个 `.md` 文件后重跑，`in_tok` 仍为 549/606（glob 结果摘要不随该文件变化），说明该示例不会因为文档目录多一个文件就漂移（本轮新增 `docs/12` 不会破坏示例）。

**判定：闭环。** 仍有两点非阻塞的示例工程性小问题（`python` 命令不存在、重复运行 db 冲突），见 §6 Should-1/2。

### M3（未完全闭环）S5/S6 已拆分，但 `docs/08` 仍宣称“v0.5 修复 S5/S6”

**已修对的部分：**

- `README.md:282`：S5 单独一行「`_tasks`/`_completions` 无界增长 → 已修复：`max_retained_tasks` 有界保留 + `drain_completions()`」；
- `README.md:283`：S6 单独一行「**部分补齐 / 书面接受**：补 `shutdown` 后 `submit`、`bash_cancel` 终态输出 2 项 pytest；其余 4 项（超时残留、重复/终态 cancel、`bash_background`+SQLite 崩溃不重放、旧 schema 逐字节）由 G4 独立探针覆盖，未纳入 pytest」——与 `docs/09` §5.6 的 6 项清单逐项对得上，4 项确由 `docs/09` 探针 S2b/S3/S13/S14 覆盖；
- `docs/00:655-656`：S5“已修”与 S6“部分补齐/书面接受”已拆开，含义与 README 一致；
- `docs/00:663` 的回归证据句已从“S5-S6”改为“S5”。

**残留（本轮 Must）：**

| 位置 | 现文 | 问题 |
| :--- | :--- | :--- |
| `docs/08-v0.4-concurrency.md:107` | 「……因此长生命周期 manager 不会无界增长（**v0.5 修复 S5/S6**）」 | 把内存有界（S5）与测试覆盖缺口（S6）合并宣称“已修复”，直接违反 `docs/11` §4 M3 的“不许再写‘S5/S6 已修’” |
| `docs/08:40` | `max_retained_tasks=10_000, # 已终态任务的保留上限（**S5/S6**，防长生命周期内存增长）` | 同上：保留上限只对应 S5 |
| `docs/08:232` | 「新增 7 条 `tests/test_v05_hardening.py`（S1 竞态、S3 取消终态、S4 背压通知、**S5/S6 保留上限**、C1 CLI 校验）」 | 把保留上限单测标成 S5/S6；S6 的 6 项覆盖缺口并未因此补齐 |
| `tests/test_v05_hardening.py:7,143` | docstring/分节注释：「S6 bounded retention」「`S6` 保留上限」 | 同一混写（测试文件，非对外文档；可作为顺手修正，不单独升级为 Must） |

**判定：未完全闭环。** README 与 `docs/00` 的“主口径”已诚实，但 `docs/08`（v0.5 自己改过的文档）仍在对外宣称 S6 已修，与 README:283 自相矛盾。复修成本是 3 行文字，不涉及任何行为。

### M4（闭环）C2/C4/C5 与 README §9 一一对应

- `README.md:272` 新增 §9 第 11 条 C5：「后台工具 schema description（C5）：`bash_background` 等工具的描述文本属于模型提示，不属于执行正确性；未注入 manager 时旧工具 schema 保持不变；该描述差异作为已知项接受。」
  - 事实核对：`register_builtin_tools(..., background_manager=None)` 时不注册后台工具（`src/mini_harness/tools/builtins.py:307-308`），旧 schema 不变，与 `docs/09` 探针 S14（未注入 manager 时与 G3 HEAD 逐字节相同）一致。
- `docs/00:660-661` 现文：「C2/C4（书面接受，**写入 README §9 第 7/10 项**）」「C5（书面接受，**写入 README §9 第 11 项**）」。
  - 核对 README §9：第 7 项 = `ToolSpec.timeout_s` 不是执行层硬超时（C4）；第 10 项 = benchmark 单机单次实测、不代表 SLA（覆盖 C2 的墙钟口径）；第 11 项 = C5。**逐项成立**，不再有“均写入但 C5 缺失”的问题。
- README:287 汇总行「C2/C4/C5 … 见上」也与上文一致。

**判定：闭环。**

---

## 3. 回归与“无新矛盾”证据

### E1 全量测试：66 passed（2 次）

```text
66 passed in 3.14s
66 passed in 3.70s
```

条数与 README「66 条」/ `docs/00` §10.1 证据行一致；全部确定性 Mock、无网络。

### E2 一键 demo：4/4 PASS、确定性、无网络/无 key

```text
$ /tmp/mh_g3_venv/bin/python scripts/demo.py     # exit 0，墙钟 0.99s
deterministic sections passed: 4/4
demo: PASS

$ /tmp/mh_g3_venv/bin/python scripts/demo.py --real-smoke   # exit 0
deterministic sections passed: 4/4
demo: PASS
```

`--real-smoke` 在缺凭据下未失败（SKIP），符合文档口径。

### E3 本轮改动范围：纯文档，未带入代码变化

```text
$ git diff 2c527f0..e15e08c --stat
 README.md                    | 19 +++++++++++++------
 docs/00-supervisor-review.md |  8 +++++---
 2 files changed, 18 insertions(+), 9 deletions(-)

$ git diff 2c527f0..HEAD -- src tests benchmarks scripts
（空）
```

### E4 文档数字一致性（README / docs/10 / 归档）

- v0.2 两项：README §2/§7 的 `334,876 / 89,437 / 48,192`、`-85.6% / -80.4%`、纯摘要 `100,918 / 5/5/5 / -65.2% / -32.8%` 与 `docs/10` §2.1/§2.2 逐项一致；
- v0.3：`11/11`、unsafe 自动重放 0、`integrity=ok`、resume `≈1.6 ms`，README §2/§7 与 `docs/10` §3 一致；
- v0.4：峰值 `4 == cap`（双口径）、取消残留 0、`calls=6 / retries=5`、背压深度 2，README §2/§7 与 `docs/10` §4 一致；
- v0.5：`66 passed`、demo `4/4 PASS`，README §7/§8 与 `docs/10` §5 一致。
- 未发现 `e15e08c` 引入的数字改动或前后矛盾。

### E5 M1 的一致性扫描

对 `README.md` / `docs/00-10` 搜 `新进程/新实例/subprocess`：只有 README:55（已改为准确表述）、`docs/04:64`（“重新实例化”）、`docs/10:104`（“新实例 resume”）、`docs/08:94`（子进程启动方式）——均不矛盾。**未发现残留“新进程 resume”表述。**

### E6 M4 的一致性扫描

全仓搜 `C2/C4/C5`：除 `docs/00` §10.1 已修正的两行、README:287 汇总行、README §9 第 7/10/11 项外，无其它“均写入 README”的旧表述。

---

## 4. 新矛盾 / 新发现问题清单

1. **（Must，M3 残留）README 与 `docs/08` 对 S6 的结论互相矛盾**：README:283 说“S6 部分补齐/书面接受”，`docs/08:107` 说“v0.5 修复 S5/S6”。同一仓库两套说法，任一读者对照 `docs/09` §5.6 都会发现 `docs/08` 不实。**这是本轮唯一阻塞 PASS 的问题。**
2. **（Should）`docs/00` 头部与状态表仍把 S5/S6 合并列举**：`docs/00:15`「G4 Should 硬化（S1/S2/S3/S4/S5/S6/S7/C1）」、`:574` 与 `:663` 同为合并列举。它们没有写“已修”，且有 §10.1 细化，故不升级为 Must，但建议顺手改成“S5、S6（部分）”或在括号里注明“S6 详见 §10.1”。
3. **（Should）README §5.1 示例漏了 CLI 实际打印的最后一行**：`cli.py:300` 在 `final_text` 非空时 `print(summary.final_text)`，实跑第 4 行是 `Baseline mock run completed.`；README 示例只列了 3 行数字行。数值行逐字节一致，不影响 M2 判闭环，但“真实输出示例”少一行会被人对着终端问。建议补第 4 行或加“（省略 final_text 输出行）”。
4. **（Should）README §5.1 命令用 `python`，本机不存在该命令**：`python: command not found`（exit 127），需要用 venv/`python3`。README §8 与 `docs/10` 用的是 `.venv/bin/python`，口径不一致。属 `docs/11` Should-2 未处理项，不阻塞。
5. **（Should）README §5.1 示例对 db 可重跑性未说明**：同一 `--db /tmp/readme_demo.db --session-id readme_demo` 第二次运行会 `sqlite3.IntegrityError: UNIQUE constraint failed: sessions.session_id`（exit 1）。建议示例注明“首次运行/先删 `/tmp/readme_demo.db`”或直接用随机/会话专属 db 名。属 CLI 既有语义（不是本轮改动引入），不阻塞。
6. **（Should）上一轮评审文件 `docs/11` 仍是 untracked**：`git status` 只有 `?? docs/11-g5-supervisor-review.md`；`docs/05/06/07/09` 都已入库。建议 Lead 在记录 G5 结果时把 `docs/11` 与本文件一并提交，否则证据链在 git 里断档。
7. **（非阻塞，沿用 `docs/11` Should）** 计时点值仍为 `≈1.6 ms`（README §2/§7、`docs/10` §0/§3/§5）与 `docs/10` §4 A “0.88–0.98 s”；`docs/10` §2.3 标题“5 轮”但 naive `turns=4` 无脚注；README §6 仍用 `python scripts/demo.py`。按本轮任务“旧 Should 不再阻塞”，这些均不进入 Must。

---

## 5. 剩余 Must

**M3-R（唯一阻塞项，纯文档）**

- 位置：`docs/08-v0.4-concurrency.md:107`（主）、`:40`、`:232`。
- 要求（二选一，推荐前者）：
  1. 把三处 `S5/S6` 拆开并如实标注：
     - :40 → `# 已终态任务的保留上限（S5；S6 见下）`
     - :107 → `……因此长生命周期 manager 不会无界增长（v0.5 修复 S5；S6 为测试覆盖缺口，部分补齐/书面接受，见 README §9 与 docs/00 §10.1）`
     - :232 → `……S5 保留上限、C1 CLI 校验……`
     并顺手把 `tests/test_v05_hardening.py:7,143` 的注释从 “S6 bounded retention” 改为 “S5 bounded retention”。
  2. 或者由 Lead 明确判定：`docs/11` §4 M3 的修复范围以点名的 README/`docs/00` 为限，`docs/08` 属 G4 历史文档不纳入 G5 口径，并在 `docs/00` 记录该判定。**不推荐**——`docs/08` 是 v0.5 自己改过的版本，留一句“v0.5 修复 S5/S6”就是对外不实。
- 验证：修完只需重跑 `PYTHONPATH=src:. pytest -q`（应仍 66 passed）+ `scripts/demo.py`（应仍 4/4 PASS）确认文档改动没碰代码；无需重跑 benchmark。
- 不涉及 `src/`、测试行为、benchmark 数据、README 与 `docs/00` 的现有 Must 修复。

---

## 6. Should（不阻塞 G5 PASS）

1. **README §5.1 示例补第 4 行** `Baseline mock run completed.`（`cli.py:300` 的 `final_text` 打印），或明确写“（省略 final_text 行）”。
2. **README §5.1 命令可移植性 + db 可重跑性**：`python` → `.venv/bin/python`（或 `python3`），并注明“首次运行前 `rm -f /tmp/readme_demo.db*`”；同时把 §6 demo 命令改成 `.venv/bin/python scripts/demo.py`（`docs/11` Should-2）。
3. **`docs/00` S5/S6 合并列举的三处**（:15、:574、:663）统一为“S5 已修 / S6 部分补齐”，避免与 `docs/08` 残留一起造成口径漂移。
4. **`docs/08` 修正时顺带 `tests/test_v05_hardening.py` 的 docstring/分节注释**（S6→S5 bounded retention）。
5. **把 `docs/11` 与本文件 `docs/12` 提交入库**，并在 `docs/00` 状态表写 G5 结论（本文件不自行宣布 PASS）。
6. **`docs/10` §2.3 补一句**“naive-truncate 因头部截断提前结束于第 4 轮”（`docs/11` Should-3）；计时点值改区间（`docs/11` Should-1）。均不阻塞。

---

## 7. Could（可选）

1. `pyproject.toml` 版本仍 `0.1.0`，而 README 说 v0.5；可改 `0.5.0`（对外展示一致性更好）。
2. README §5.1 说明为何默认 2 轮结束（`--max-turns` 默认值），减少读者疑惑。
3. demo §3a 标题若仍带 `bounded backpressure`（`docs/11` Should-5），可改准确或补一个拒绝断言（本轮未复核 demo 标题，未发现新问题）。

---

## 8. 是否可对外展示 / 投递

- **代码与证据链：可以对外。** 66 tests、demo 4/4（0.99s、无网络/无 key）、README §5.1 输出逐字节可复现、F1–F9 11/11、v0.2/v0.3/v0.4 数字与归档一致，且 `e15e08c` 未改任何代码——核心工程正确性没有因上一轮 Must 修复而退化。
- **文档：建议修完 M3-R 那 3 行再正式对外展示/投递。** 当前 README 已诚实，但 `docs/08:107` 的“v0.5 修复 S5/S6”如果被面试官对照 `docs/09` §5.6 或 README:283，仍会被指出“S6 没修完却写已修”。这是一句话级别的风险，修完即可。
- **不应对外的说法**：不要写“G5 已 PASS/项目已收尾”。本文件结论是 **CONDITIONAL PASS**；G5.PASS 需 Lead 在 M3-R 修完后另行记录。

---

## 9. 下一步只做什么

1. **Lead 决策**：确认 M3-R 的判定口径。若接受“docs/11 点名范围即闭环”，可直接记录 G5.PASS；但建议按上文把 `docs/08` 3 处（+ test 注释 2 处）改成“S5 已修；S6 部分补齐/书面接受”，再做一次 `docs: address G5 rereview must item  gate: G5` 提交。
2. **验证（修完）**：`PYTHONPATH=src:. pytest -q` 仍 66 passed；`scripts/demo.py` 仍 4/4 PASS；`git diff` 确认仅文档与注释；**无需重跑三个 benchmark**。
3. **记录**：在 `docs/00` 状态表与 README 版本行写 G5 结论（若 PASS 才写 G5.PASS），并把 `docs/11`、`docs/12` 一并提交。
4. **不要做**：不改 G3 resume/G4 并发语义；不改 benchmark 数字；不把 S6 的 4 项探针证据删掉充数；不为示例好看手改 hash/token。

---

## 10. G5 Gate 逐项对照（第二轮）

| G5 验收（`docs/00` §6 / `docs/01` §3 / 用户任务） | 结论 | 依据 |
| :--- | :---: | :--- |
| README 覆盖定位/架构/安装/CLI/指标/边界 | **PASS（M1/M2/M4 已修）** | §2 M1/M2/M4 |
| 一键 demo 可复现、确定性、无网络/无 key | **PASS** | E2 |
| `--real-smoke` 缺凭据 SKIP 而非失败 | **PASS** | E2 |
| benchmark 汇总与归档一致 | **PASS** | E4 |
| 已知边界诚实（含 C5） | **PASS** | M4 + README §9 第 11 项 |
| 文档与真实实测数据对齐 | **CONDITIONAL** | M3-R：`docs/08` 仍写“v0.5 修复 S5/S6” |
| v0.5 未越界、未改坏 G2/G3/G4 | **PASS** | E3（两文档文件改动，无代码变化）+ 66 passed/demo 4/4 |
| 不伪造指标 / 不把 Mock 说成生产 | **PASS** | E4；README §7、`docs/10` §6 |

**综合：CONDITIONAL PASS（1 个文档级 Must 残留：M3-R）。**

---

## 11. 监管变更记录

- 2026-12-08：新增本文件。第二轮独立复核 HEAD `e15e08c`（对照上一轮 `2c527f0` / `docs/11`）：M1、M2、M4 **闭环**；M3 **未完全闭环**——`docs/08` 仍有 3 处把 S5（内存有界）与 S6（测试覆盖缺口）混写，:107 明写“v0.5 修复 S5/S6”，与 README:283“S6 部分补齐/书面接受”矛盾。`e15e08c` 仅改 2 个文档文件，66 tested、demo 4/4、README §5.1 输出逐字节可复现，未引入 M1/M2/M4 方向新矛盾。结论 **CONDITIONAL PASS**；修 `docs/08` 3 行（+ 测试注释）后 G5 可 PASS，无需重跑 benchmark。
