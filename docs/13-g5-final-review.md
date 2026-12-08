# 13 · G5 最终确认（M3-R 复核）

> 评审者：G5 supervisor（第三轮，最终确认，独立于执行 Agent）
> 对象：`mini-harness` 分支 `feat/v0.5-benchmark-demo`
> 评审快照：HEAD `5336475`（`docs: fix G5 rereview M3 wording`，已 push）
> 对照：`docs/11`（首轮，HEAD `2c527f0`）/ `docs/12`（第二轮，HEAD `e15e08c`）
> 评审日期：2026-12-08
> 评审方式：读 `docs/08` / `README` / `docs/00` / `git show 5336475` + 全量测试 + 一键 demo + 按 README §5.1 命令实跑并逐字节比对 + 提交范围核对
> 工作纪律：本轮只新增 `docs/13-g5-final-review.md`；未修改代码、未修改其它文档、未 commit。

---

## 0. 结论

**PASS（G5 通过；`docs/11` 的 4 个 Must 全部闭环，无新矛盾，无剩余 Must）**

| 项目 | 判定 | 依据 |
| :--- | :---: | :--- |
| M1 README“新进程 resume” | **闭环（保持）** | `README.md:55` 仍为“同进程内重建 `AgentHarness` 实例（模拟 SIGKILL；不是 subprocess/新进程）”，与源码一致 |
| M2 README §5.1 示例可复现 | **闭环（保持并加强）** | 按 `README:153-157` 命令实跑，README:160-163 四行与实跑输出 **逐字节一致**；命令已改 `.venv/bin/python` 并注明先删旧 db，还补齐了此前漏掉的第 4 行 `Baseline mock run completed.` |
| M3 S5/S6 拆分 + S6 如实标注 | **闭环（本轮修复）** | `docs/08:40/107/232` 三处已拆为“S5”与“S6 测试覆盖缺口为部分补齐/书面接受”，不再出现“S5/S6”合并表述；与 README:284-285、`docs/00:655-656` 口径一致 |
| M4 C2/C4/C5 与 README §9 一致 | **闭环（保持）** | README §9 第 11 条 C5（`README:274`）；`docs/00:660-661` 指向 README 第 7/10/11 项，逐项成立 |

**结论：4 个 Must 全部闭环，`5336475` 只改文档/提交评审记录，未引入新矛盾。允许 Lead 正式记录 G5.PASS。**

> 说明：`docs/00` 头部/状态表与 README 版本行目前仍写“G5 待独立审阅”，这是“记录动作”尚未执行，不是审计层面的 Must；Lead 记录 G5.PASS 时需一并更新，避免对外文档自相矛盾（见 §7）。

---

## 1. 环境与复现

沿用仓库外 venv（Python 3.12.16 / pytest 9.2.0），未在仓库内建 venv、未改仓库：

```bash
VENV=/tmp/mh_g3_venv/bin/python
cd "/Users/Admin/Downloads/求职与项目/mini-harness"

# 全量测试
PYTHONPATH=src:. $VENV -m pytest -q

# 一键 demo（确定性 Mock；无网络、无 API key）
$VENV scripts/demo.py
$VENV scripts/demo.py --real-smoke

# 按 README §5.1 命令实跑（先删旧 db；README 命令本身使用 .venv/bin/python）
rm -f /tmp/readme_demo.db*
PYTHONPATH=src $VENV -m mini_harness.cli run "Investigate the repo and summarize" \
  --strategy cache-stable --workdir . --db /tmp/readme_demo.db --session-id readme_demo --mock
```

开始时 `git status --porcelain` 为空（工作区干净），`git rev-parse HEAD` = `5336475b5ea73ea4e797465319cc65bbe1582c90`；结束时仅新增本文件（untracked），无已跟踪文件改动。

---

## 2. M3-R 逐条核对（本轮核心）

### 2.1 `docs/08-v0.4-concurrency.md` 三处已拆分

| 位置 | 现文 | 判定 |
| :--- | :--- | :---: |
| `docs/08:40` | `max_retained_tasks=10_000, # 已终态任务的保留上限（S5，防长生命周期内存增长；S6 覆盖缺口另见 docs/09）` | ✅ 只把内存保留上限归 S5，S6 另指 `docs/09` |
| `docs/08:107` | `……因此长生命周期 manager 不会无界增长（v0.5 修复 S5；S6 测试覆盖缺口为部分补齐/书面接受，见 docs/09）；` | ✅ 不再写“修复 S5/S6” |
| `docs/08:232` | `……S4 背压通知、S5 保留上限、C1 CLI 校验；S6 测试覆盖缺口为部分补齐/书面接受），全量见 docs/10 §5。` | ✅ 保留上限只归 S5，S6 如实标注 |

按 `grep -n "S5/S6\|S5-S6"` 全仓扫描：**已无任何“S5/S6”合并表述**；`docs/08` 内 3 处 `S6` 均已改为“测试覆盖缺口为部分补齐/书面接受”。

### 2.2 README 与 `docs/00` 口径一致

- `README.md:284`：S5 单独一行「**已修复**：`max_retained_tasks` 有界保留 + `drain_completions()`」；
- `README.md:285`：S6 单独一行「**部分补齐 / 书面接受**：补 `shutdown` 后 `submit`、`bash_cancel` 终态输出 2 项 pytest；其余 4 项（超时残留、重复/终态 cancel、`bash_background`+SQLite 崩溃不重放、旧 schema 逐字节）由 G4 独立探针覆盖，未纳入 pytest」；
- `docs/00:655`：S5“已修”；`docs/00:656`：S6“部分补齐 / 书面接受”，并明确“G4 的 S6 是测试覆盖缺口”，与 `docs/09` §5.6 原义一致；
- 三处口径（`docs/08` / README / `docs/00` §10.1）**逐字对齐，无矛盾**。

**M3-R 判定：闭环。**

---

## 3. M1 / M2 / M4 复核（前两轮结论保持）

### M1（保持闭环）

- `README.md:55`：「全部真实 SQLite 文件 + **同进程内重建 `AgentHarness` 实例**执行 `resume`（用故障注入器模拟 SIGKILL；不是 subprocess/新进程）。」
- 源码事实未变：`benchmarks/bench_v03_fault_matrix.py` 不 import `subprocess` / `multiprocessing`，同一进程内 `except SimulatedCrashError` 后新建实例 resume；`docs/10:104` 的“新实例 resume”与此一致。本轮 `5336475` 未改 README 该行。

### M2（保持闭环，且本轮修复了两个示例小瑕疵）

按 `README:153-157` 的完整命令实跑（首次运行，db 已清空）：

```text
turn=1 | core_hash=24eafd65 | core_changed=0 | full_hash=34bf40c1 | in_tok=549 | out_tok=20 | cache_hit=0 | cache_miss=549 | cost_usd=0.000162 | latency_ms=1 | tools_called=glob
turn=2 | core_hash=24eafd65 | core_changed=0 | full_hash=eb6c9a91 | in_tok=606 | out_tok=24 | cache_hit=549 | cache_miss=57 | cost_usd=0.000041 | latency_ms=1 | tools_called=-
session_id=readme_demo | status=completed | turns=2 | total_in=1155 | total_out=44 | prefix_stable_rate=100.00% | cache_hit_rate=47.53% | total_cost_usd=0.000204
Baseline mock run completed.
```

将 `README:160-163` 与实跑输出做 `diff`：**无差异（README_EXAMPLE_MATCHES_EXACTLY_4_LINES）**，退出码 0。`core_hash=24eafd65`、`in_tok=549/606`、`total_in=1155`、`total_cost_usd=0.000204`、`session_id=readme_demo` 全部命中。

`5336475` 对示例的加强（已独立核对有效）：

1. 命令从 `python` 改为 `.venv/bin/python`（与 README §8 / `docs/10` 的 venv 口径一致），并在命令上方注明“首次运行前删除旧的 `/tmp/readme_demo.db*`，否则 session_id 唯一约束会冲突”；
2. 示例补上了 `Baseline mock run completed.`（`cli.py:300` 实际打印的 `final_text` 行），示例与终端输出现在**逐字节完整一致**。

> 注：当前 checkout 没有 `.venv`（README §4 的安装步骤才会创建）；本轮用等价的 Python 3.12.16 venv 复跑，输出逐字节一致。这不是新矛盾：§5.1 是安装后的使用示例，§4 已给出建 venv 命令。

### M4（保持闭环）

- `README.md:274`：§9 第 11 条 C5 仍在（后台工具 schema description 属模型提示、非执行正确性；未注入 manager 时旧工具 schema 不变）；
- `docs/00:660-661`：C2/C4“写入 README §9 第 7/10 项”、C5“写入 README §9 第 11 项”——README 第 7 项（`ToolSpec.timeout_s`）、第 10 项（单机单次实测/墙钟口径）、第 11 项（C5）逐项存在，映射成立；
- README:289 汇总行「C2/C4/C5 … 见上」一致。

---

## 4. 测试 / demo / 提交范围证据

### E1 全量测试：66 passed

```text
$ PYTHONPATH=src:. /tmp/mh_g3_venv/bin/python -m pytest -q
66 passed in 3.24s
```

与 README「66 条」、`docs/00` §10.1 回归证据行一致；全部确定性 Mock、无网络。

### E2 一键 demo：4/4 PASS

```text
$ /tmp/mh_g3_venv/bin/python scripts/demo.py        # exit 0
deterministic sections passed: 4/4
demo: PASS

$ /tmp/mh_g3_venv/bin/python scripts/demo.py --real-smoke   # exit 0
  [SKIP] ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN not set
deterministic sections passed: 4/4
demo: PASS
```

`--real-smoke` 缺凭据 SKIP 且不影响确定性 demo，符合 `docs/11`/`docs/12` 已验收口径。

### E3 `5336475` 提交范围：纯文档 + 评审记录，无行为改动

```text
$ git show --numstat 5336475
3    1    README.md
3    3    docs/08-v0.4-concurrency.md
307  0    docs/11-g5-supervisor-review.md
258  0    docs/12-g5-rereview.md

$ git diff e15e08c..5336475 -- src tests benchmarks scripts
（空）

$ git status --porcelain
（空，工作区干净）
```

- `README.md` 改动仅为 §5.1 示例的 3 行（命令、db 注释、第 4 行输出），无其它内容变化；
- `docs/08` 改动仅为 3 处 S5/S6 措辞；
- `docs/11`、`docs/12` 由 untracked 变为 **已提交入库**（`git ls-files docs/` 已包含两者），G5 证据链在 git 中完整；
- `src/`、`tests/`、`benchmarks/`、`scripts/` 零改动 → 无行为变化，66 passed / demo 4/4 与上一轮一致。

---

## 5. 新矛盾扫描（`5336475` 是否引入新问题）

| 检查点 | 结果 |
| :--- | :---: |
| `docs/08` 拆分后是否与 README / `docs/00` / `docs/09` 一致 | ✅ 一致 |
| README §5.1 示例改 `.venv/bin/python` + 补第 4 行后，输出是否仍逐字节可复现 | ✅ 一致（4 行 diff 空） |
| 是否又出现“新进程 resume”或其它旧表述 | ✅ 未出现（全仓 `新进程` 仅 README:55 的否定句） |
| C2/C4/C5 映射是否被本轮改动破坏 | ✅ 未破坏（本轮未动 README §9 / `docs/00` §10.1） |
| 提交是否误带代码/测试改动 | ✅ 无（numstat 仅 4 个文档文件） |
| README 数字 / benchmark 表是否被改动 | ✅ 未改动（本轮 README 只改 §5.1 示例块） |

**未发现 `5336475` 引入的新矛盾。** 仍存在的只有前两轮已登记的 Should（见 §7），均不阻塞 G5。

---

## 6. 剩余 Must

**无。**

`docs/11` §4 的 M1、M2、M3（含本轮 M3-R）、M4 全部闭环；本轮未发现新的 Must 级不实表述或不可复现证据。

---

## 7. Should（不阻塞 G5.PASS，建议后续顺手处理）

1. **记录 G5.PASS 时同步更新三处“待审”字样**：`docs/00` 头部「G5 待独立审阅」、`docs/00` §0 一句话结论末尾、`README:12`「v0.5 交付物已提交，**G5 待独立 supervisor 审阅**」。记录动作落地后，这三处应改为「G5.PASS（见 docs/13）」，否则对外文档会与已通过的 Gate 状态自相矛盾。
2. **`docs/00` 状态表仍合并列举 S5/S6**：`:15`、`:574`、`:663` 的“G4 Should 硬化（…S5/S6…）”建议改成“S5、S6（S6 为部分补齐）”，与 README:284-285 完全同构（当前有 §10.1 细化，不算不实，仅口径不齐）。
3. **`tests/test_v05_hardening.py:7,143` 的注释仍写 `S6 bounded retention`**：该文件本轮未改（正确，避免动测试），但注释把 S5 的内存保留上限标成 S6，建议后续改为 `S5 bounded retention`（纯注释，不影响行为）。
4. **`README §6` 与 `docs/10` §5 的命令仍是 `python scripts/demo.py` / `python -m pytest`**：本机无 `python`（只有 `python3`/venv），建议统一为 `.venv/bin/python`（`docs/11` Should-2 的剩余部分；§5.1 已统一，这两处尚未）。
5. **计时点值仍为点估计**：README §2/§7 与 `docs/10` §0/§3/§5 的“平均 resume ≈1.6 ms”、`docs/10` §4 A 的“0.88–0.98 s”（`docs/11` Should-1）；`docs/10` §2.3 标题“5 轮”但 naive `turns=4` 无脚注（Should-3）；`docs/10` §3 F3 的 `tool_class` 与归档 `-` 的差异（Should-6）。均不阻塞。
6. **`pyproject.toml` 版本仍 `0.1.0`** 而 README 写 v0.5（`docs/11` Could-2）；对外展示一致性可改 `0.5.0`，不阻塞。

---

## 8. 是否可宣布 G5.PASS

**可以。** 判定条件已满足：

1. G5 验收面（README / 一键 demo / benchmark 汇总 / 已知边界）全部 PASS；
2. `docs/11` 的 4 个 Must 全部闭环，`docs/12` 指出的唯一剩余 Must（M3-R）已由 `5336475` 修复并复核；
3. 66 passed、demo 4/4 PASS、README §5.1 输出逐字节可复现、F1–F9 11/11 与 v0.2/v0.3/v0.4 归档一致，且自 `20da0cb` 起 `src/` 行为未被 v0.5 收尾改动带坏；
4. `5336475` 为纯文档提交，无 `src/`/`tests/`/`benchmarks/` 行为改动；
5. 未发现伪造指标、Mock→生产越界或新矛盾。

**建议的正式记录动作（Lead 执行，非本文件职责）：**

1. 在 `docs/00` 状态表新增一行：`5336475` / `docs/13` → **G5.PASS**；
2. 更新 `docs/00` 头部与 §0 的「G5 待独立审阅」→「G5.PASS（见 docs/13）」；
3. 更新 `README:12` 版本行：G0→G5 全部通过独立监管评审，v0.5 收尾完成；
4. 将本文件 `docs/13-g5-final-review.md` 与上述记录一并提交（`gate: G5`）；
5. 不需要重跑 benchmark（本轮无数据/代码改动），pytest + demo 已复跑通过。

---

## 9. 是否可以对外展示 / 投递

- **可以对外展示 / 简历投递 / 面试演示。** 证据链完整且可复现：66 tests、demo 一条命令 4/4（约 1 秒、无网络/无 key）、README §5.1 输出逐字节可复现、F1–F9 11/11、v0.2/v0.3/v0.4 benchmark 数字与归档逐项一致、已知边界诚实（unsafe/exactly-once、SIGKILL 孤儿、429/529、Mock vs 真实、单机 SQLite、`ToolSpec.timeout_s`、C5）。
- 对外表述建议用「G5 已通过（G5.PASS，见 `docs/13`）」；避免使用“项目完全无问题”这类超出证据的说法，保留 `docs/11` 已列的诚实边界与 §7 的 Should 作为“已知可改进项”主动披露。
- 不要写“S6 已全修”：正确口径是“S5 已修；S6 部分补齐/书面接受（4 项由 G4 探针覆盖）”。

---

## 10. G5 Gate 逐项对照（最终）

| G5 验收（`docs/00` §6 / `docs/01` §3 / 用户任务） | 结论 | 依据 |
| :--- | :---: | :--- |
| README 覆盖定位/架构/安装/CLI/指标/边界 | **PASS** | §2/§3（M1/M2/M4） |
| 一键 demo 可复现、确定性、无网络/无 key | **PASS** | E2 |
| `--real-smoke` 缺凭据 SKIP 而非失败 | **PASS** | E2 |
| benchmark 汇总与归档/实跑一致 | **PASS** | `docs/11` E3–E5；本轮无 benchmark 改动 |
| 方法可复现 | **PASS** | README §5.1/§8、`docs/10` §1 |
| 已知边界诚实（含 C5、S5/S6 口径） | **PASS** | M3-R + M4 |
| v0.5 未越界、未改坏 G2/G3/G4 | **PASS** | E3（纯文档提交）+ 66 passed/demo 4/4 |
| 旧树回归测试真实可失败 | **PASS** | `docs/11` E6（6 failed / 1 passed） |
| 文档与真实实测数据完全对齐 | **PASS** | M2 逐字节 + M3-R + `docs/11`/`docs/12` 复核 |
| 不伪造指标 / 不把 Mock 说成生产 | **PASS** | `docs/10` §6、README §7；`docs/11` E3–E5 |

**综合：PASS（G5 通过）。**

---

## 11. 监管变更记录

- 2026-12-08：新增本文件。第三轮最终确认 HEAD `5336475`（`docs: fix G5 rereview M3 wording`）：
  - `docs/08:40/107/232` 已按 `docs/12` M3-R 拆为“S5 已修；S6 部分补齐/书面接受”，与 README:284-285、`docs/00:655-656` 一致；
  - README §5.1 已补第 4 行 `Baseline mock run completed.`、改用 `.venv/bin/python` 并注明先删旧 db，4 行输出与实跑逐字节一致；
  - M1/M4 保持闭环；`5336475` 只改 README 3 行、`docs/08` 3 行并提交 `docs/11`/`docs/12`，`src/`/`tests/`/`benchmarks/`/`scripts/` 零改动；
  - `pytest -q` → **66 passed**；`scripts/demo.py` → **4/4 PASS**（`--real-smoke` 缺凭据 SKIP 仍 4/4）；
  - 未发现新矛盾。**结论：PASS**；4 Must 全闭，剩余 Must 无。Lead 可正式记录 G5.PASS（并同步更新 `docs/00` 与 README 的“待审”字样；`docs/00:15/574/663` 的 S5/S6 合并列举与 `tests/test_v05_hardening.py` 注释等为不阻塞的 Should）。
