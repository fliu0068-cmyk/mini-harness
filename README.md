# mini-harness

一个用 Python 写的命令行 Coding Agent。它调用模型 API 来决定读什么、改什么、跑什么测试，本地程序负责执行工具、管理输出和保存进度。

## 先跑起来

需要 Python 3.11 或更高版本。在仓库根目录运行：

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python scripts/demo.py
```

演示使用 Mock 模型，无需 API 密钥。用真实模型时，在本地 `.env` 填写 `ANTHROPIC_API_KEY`。如果用 DeepSeek 这类兼容接口，再设置 `ANTHROPIC_BASE_URL`。把命令里的 `<模型 ID>` 换成实际模型名：

```bash
.venv/bin/mini-harness run "看看这个项目怎么运行测试" \
  --model "<模型 ID>" --strategy cache-stable --db session.db --session-id demo

# 进程中断后，用同一个数据库和会话 ID 继续
.venv/bin/mini-harness resume demo --db session.db
```

## 做了什么

- **中断后继续执行。** 用 SQLite 保存会话和工具状态。如果文件已写入但结果还没落账，恢复时先检查文件。确认写入已生效就补记结果，状态有冲突或无法确认时交给人判断。
- **大工具输出可以接着读。** 较长的日志可以保存到本地文件，模型用游标逐页读取。指定范围读源码时也可以直接拿到一页，少一次先存文件再读的往返。

在一次公开 pytest 修复任务中，文件写入后强制结束了进程。恢复后，原编辑没有自动重放，Agent 继续运行了 8 轮并通过两个固定回归测试。同一文件快照上的冷启动对照在 10 轮内未通过。这是一次单案例实验。见[实验记录](docs/17-recovery-conflict-and-paging.md)。

[工具与恢复行为](docs/03-tool-contract.md) · [压缩与性能测试](docs/10-benchmark-report.md) · [开发档案](https://github.com/fliu0068-cmyk/mini-harness-docs)

本仓库暂未提供开源许可证。
