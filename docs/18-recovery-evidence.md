# 中断后还能继续做对哪些事？

同一轮写 A、B、C，B 已经写到磁盘，SQLite 却没收到结果。这时直接从 B 重跑可能覆盖别人的改动。即使执行器判断正确，历史压缩后模型也可能只看到“调用过工具”。这次把两个问题分开验证。

## 写入结果不明时，先核对再决定

[LangGraph 的持久执行设计](https://docs.langchain.com/oss/python/langgraph/durable-execution)提醒我们，恢复时要区分已保存的结果和可能重放的副作用。这里继续用原有的 SQLite 账本和文件哈希探测。

旧版进程恢复和超时各自处理探测。第一次超时后，重试发生在异常处理块里，第二次超时可以直接逃出。现在两条路径都进入 agent.py 的 _resolve_unknown。对内置写入工具，最多登记两次尝试，重启后继续计数。最后一次超时也先核对文件。目标内容已出现则补记成功，确认未生效且额度耗尽则失败，冲突或探测异常则暂停。未知的 Bash 调用仍不自动重放。

[连续异常测试](../tests/test_fault_injection_f1_f9.py)用临时文件和可控故障模拟第二次写入已生效、未生效、外部改写、探测异常或再次崩溃。五例在旧实现上均失败，修改后均通过。次数上限针对同一可探测调用，不能阻止模型另起一次调用，也不能消除探测与写入间的并发窗口。

## 压缩后留下什么

[SWE-agent 的历史处理器](https://github.com/SWE-agent/SWE-agent/blob/main/sweagent/agent/history_processors.py)可以选择性保留输出。这里用工具结果的错误标志分配额度。连续 5 条错误后接 12 条成功的大输出指针，原来的先进先出队列留下 0 条错误。现在同样 12 个位置留下最近 4 条错误和 8 条指针。错误不足 4 条时可以借用空位。条数相同不代表 token 相同，历史错误也可能已经解决。

CacheStable 在恢复未完成轮次时，从执行器取得最多 4 条终态记录，作为历史事实附在模型输入末尾。它们说明哪个调用得到什么结果，不保证文件此刻没变或测试通过。新会话会清空这些事实，下次重启不会自动补齐更早批次的恢复说明。

[联合测试](../tests/test_batch_recovery.py)使用真实子进程、SIGKILL、SQLite 和文件，模型按脚本行动。重启前账本中 A 已完成、B 执行中、C 尚未开始。

| 中断点 | 恢复后 A/B/C 登记尝试次数 | 观察 |
|---|---|---|
| B 写前 | 1/2/1 | B 首次登记后没动文件，恢复后完成写入 |
| B 写后记账前 | 1/1/1 | B 无需再次执行，C 继续 |
| B 写后被外部改写 | 1/1/0 | 保留外部内容，暂停，无后续模型请求 |

前两组再读一次文件并强制压缩。检查最后一份请求，原始写调用已折叠，三个目标和成功状态仍在。这里只证明信息已送达。

## 如何从长日志找回证据

借鉴 [Deep Agents 的首尾预览](https://github.com/langchain-ai/deepagents/blob/main/libs/deepagents/deepagents/middleware/filesystem.py)，仅调整外置 Bash 输出。原先展示前 240 字符，现在展示前 80 和后 160 字符。两者含截断标记均为 255 字符。日志末尾的失败用例名可以成为搜索词。[回读测试](../tests/test_artifact_preview.py)用末尾的 test_expire 搜到第 302 行，再读两行取得中段断言。

在 10000 字符样本中，分别把短标记放在偏移 10、120、5000、9960。新旧均显示 10，均漏掉 5000，旧版独有 120，新版独有 9960。Bash 本身仍只返回前 50000 字符，超出后无法看到真实末尾。没有测出模型定位更快或成功率提升。

## 本地复现

在安装开发依赖的仓库根目录执行。进程测试需要 POSIX。

```sh
python -m pytest -q tests/test_fault_injection_f1_f9.py -k keyed_second_attempt
python -m pytest -q tests/test_batch_recovery.py tests/test_artifact_preview.py tests/test_context_compaction.py
```

下一次模型对照应固定任务和中断快照，分别切换预览与恢复说明。记录首次正确定位、重复操作和冻结测试结果，未触发中断或压缩的样本单列。
