# mini-agent

一个从零写的极简 Python Coding Agent：流式调用 OpenAI 兼容模型，循环执行 `read` / `write` / `edit` / `bash` 工具，把会话以 append-only JSONL 持久化，支持上下文自动压缩与 Ctrl+C 取消。

源码约 1400 行（不含测试，测试约 800 行），目标是**小而完整、每一行都能讲清楚**。

> 设计思想参考了 Pi / Tau 的架构（Agent 循环、流式事件、工具协议、会话持久化），代码为独立实现，未复制上游源码。

## 特性

- **流式事件**：文本、思考（`reasoning_content`）、工具调用全部流式解析，前端按事件渲染
- **Agent 循环**：多轮模型 ↔ 工具调用、最大轮数限制、未知工具与工具异常回传给模型
- **4 个内置工具**：`read` / `write` / `edit` / `bash`，文件操作限制在工作目录内
- **取消传播**：取消令牌贯穿 Provider 流、工具执行；取消时为未完成工具调用补齐结果，保证历史合法
- **会话持久化**：append-only JSONL（header + message 记录），支持 `--session` 续聊、`--continue` 恢复最近会话、崩溃残留行容错
- **工具历史修复**：`repair_tool_history` 自动丢弃孤儿结果、为中断的调用补错误结果
- **上下文压缩**：按 token 估算请求大小，超过阈值时让模型把旧消息摘要成一条消息、保留最近对话原文；切分点不会拆开 tool_call 与其结果；支持 `/compact` 手动触发
- **可测试性**：`FakeProvider` 确定性重放事件流；httpx `MockTransport` 测 SSE 解析；40+ 用例

## 架构

```
              ┌──────────────┐
  prompt ───▶ │  agent loop  │ ──▶ TextDelta / ToolStarted / ToolFinished / AgentFinished
              │  (loop.py)   │
              └──┬────────┬──┘
                 │        │
        ┌────────▼──┐  ┌──▼──────────┐
        │ provider  │  │ tools       │
        │ (SSE)     │  │ read/write  │
        └───────────┘  │ edit/bash   │
                       └─────────────┘
                 │
        ┌────────▼────────┐
        │ session (JSONL) │
        └─────────────────┘
```

模块职责：

| 模块 | 职责 |
| --- | --- |
| `config.py` | 环境变量 / 参数解析为不可变 `Settings` |
| `messages.py` | 消息模型（user / assistant / tool）与 OpenAI 线格式转换 |
| `events.py` | Provider 事件与 Agent 事件定义 |
| `provider.py` | `Provider` 协议、OpenAI 兼容流式实现、`FakeProvider` |
| `loop.py` | Agent 循环、工具调度、取消竞速、历史修复、自动压缩触发 |
| `compaction.py` | token 估算、安全切分点、调用模型生成摘要并替换旧消息 |
| `tools/` | 工具协议、注册表、文件与 shell 工具 |
| `session.py` | JSONL 会话读写与原子重写 |
| `cancel.py` | 取消令牌 |
| `render.py` | rich 终端渲染 |
| `cli.py` | 参数解析、单次执行与交互式 REPL |

## 快速开始

要求 Python >= 3.12 与 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
export OPENAI_API_KEY=sk-...        # PowerShell: $env:OPENAI_API_KEY = "sk-..."

# 单次执行
uv run mini "解释一下这个项目的结构"

# 交互式对话（输入 /compact 手动压缩上下文，exit / quit 退出）
uv run mini

# 指定模型 / 工作目录 / 会话文件
uv run mini --model gpt-4o-mini --cwd . --session .mini-agent/demo.jsonl "读一下 README.md 并总结"
uv run mini --continue
```

兼容任意 OpenAI 格式接口（DeepSeek、通义、Ollama、vLLM 等）：

```bash
export MINI_BASE_URL=http://localhost:11434/v1
export MINI_API_KEY=ollama            # 本地服务可任意填
export MINI_MODEL=qwen2.5-coder:7b
uv run mini "帮我写一个快排"
```

### 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `OPENAI_API_KEY` / `MINI_API_KEY` | API Key（`MINI_API_KEY` 优先） | 无 |
| `MINI_BASE_URL` | OpenAI 兼容接口地址 | `https://api.openai.com/v1` |
| `MINI_MODEL` | 模型名 | `gpt-4o-mini` |
| `MINI_CONTEXT_LIMIT` | 上下文窗口 token 预算（超过 80% 自动压缩） | `128000` |

### 命令行参数

| 参数 | 说明 |
| --- | --- |
| `-m/--model` | 覆盖模型名 |
| `--base-url` | 覆盖接口地址 |
| `--cwd` | 工具工作目录（默认当前目录） |
| `--session PATH` | 指定会话文件（不存在则创建） |
| `--continue` | 恢复最近的会话 |
| `--max-turns N` | 每次提问最大模型轮数（默认 12） |
| `--context-limit N` | 上下文 token 预算（覆盖 `MINI_CONTEXT_LIMIT`） |
| `--no-compact` | 关闭自动上下文压缩 |
| `--no-session` | 不落盘 |
| `--version` | 版本 |

## 工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `read` | `path`, `start_line?`, `end_line?` | 读文件，最多 400 行 / 20000 字符，超出截断 |
| `write` | `path`, `content` | 创建或覆盖文件，自动建父目录 |
| `edit` | `path`, `old_string`, `new_string`, `replace_all?` | 精确替换；多处匹配需 `replace_all` |
| `bash` | `command`, `timeout_seconds?` | 在工作目录执行命令，默认 60s 超时，输出截断 |

所有文件路径都会 `resolve()` 后校验必须位于工作目录内，防止 `../` 越界。

## 会话格式

```jsonl
{"type":"meta","version":1,"id":"...","created_at":"...","model":"gpt-4o-mini","workspace":"..."}
{"type":"message","message":{"role":"user","content":"..."}}
{"type":"message","message":{"role":"assistant","content":"","tool_calls":[...]}}
{"type":"message","message":{"role":"tool","tool_call_id":"...","name":"read","content":"..."}}
```

- 每条消息追加后 `flush + fsync`
- 加载时容忍最后一行被截断（崩溃残留），中间损坏则报错
- `rewrite()` 用临时文件 + `os.replace` 原子重写（用于历史修复与压缩后落盘）

## 开发

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

测试不访问网络：Provider 用 httpx `MockTransport` 构造 SSE 响应，循环用 `FakeProvider` 重放事件。

## 路线图

- [x] 上下文自动压缩（token 估算 + 摘要）
- [ ] 命令审批 / 白名单（bash 执行前确认）
- [ ] 简单 TUI（Textual）或更好的 diff 展示
- [ ] 重试与退避（429 / 5xx）
- [ ] 小型评测脚本（若干编码任务对比模型成功率与耗时）

## 目录结构

```
mini-agent/
├── src/mini_agent/
│   ├── cli.py          # 命令行入口
│   ├── config.py       # 配置
│   ├── cancel.py       # 取消令牌
│   ├── messages.py     # 消息模型
│   ├── events.py       # 事件定义
│   ├── provider.py     # Provider 协议 + OpenAI 兼容实现 + FakeProvider
│   ├── loop.py         # Agent 循环 + 历史修复
│   ├── compaction.py   # token 估算 + 上下文压缩
│   ├── session.py      # JSONL 会话
│   ├── render.py       # rich 渲染
│   └── tools/          # 工具（fs / shell）
├── tests/              # pytest 测试
├── docs/design.md      # 设计说明与取舍
└── .github/workflows/  # CI
```
