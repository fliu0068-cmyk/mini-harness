# mini-harness

用 Python 写的命令行 Coding Agent。模型决定下一步做什么，mini-harness 在本地读写文件、执行命令并保存进度。

- **中断恢复**　SQLite 记录每次工具调用。中断后先核对文件，已生效的写入不会重复执行。遇到冲突或无法确认结果时，暂停等待人工处理。
- **日志处理**　命令失败时，如果日志长度适中、上下文预算充足，就直接给模型看全文。更长的输出保存到本地，模型可以按关键词搜索或分页读取。

## 快速开始

需要 Python 3.11 或更高版本。演示使用模拟模型，无需 API 密钥。

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python scripts/demo.py
```

使用真实模型时，在本地 `.env` 设置 `ANTHROPIC_API_KEY`。使用 DeepSeek 等兼容接口时，另设 `ANTHROPIC_BASE_URL`。

```bash
.venv/bin/mini-harness run "看看这个项目怎么运行测试" \
  --model "<模型 ID>" --strategy cache-stable --db session.db --session-id demo

# 中断后继续同一会话
.venv/bin/mini-harness resume demo --db session.db
```

## 实验记录

在 3 份 pytest 失败日志的两轮对照中，DeepSeek 都找到了全部失败用例及对应报错。相比只看首尾预览，按预算展示全文让请求总数从 23 次降至 6 次。

[日志诊断对照](docs/20-command-output-budget.md) · [中断恢复测试](docs/18-recovery-evidence.md) · [开发档案](https://github.com/fliu0068-cmyk/mini-harness-docs)

本仓库暂未提供开源许可证。
