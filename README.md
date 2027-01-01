# mini-agent

[English](README.en.md) | 简体中文

[![CI](https://github.com/li202412/mini-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/li202412/mini-agent/actions/workflows/ci.yml)
[![Security](https://github.com/li202412/mini-agent/actions/workflows/security.yml/badge.svg)](https://github.com/li202412/mini-agent/actions/workflows/security.yml)
[![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue.svg)](#开发)
[![mypy](https://img.shields.io/badge/mypy-strict-2a6db2.svg)](#开发)
[![coverage](https://img.shields.io/badge/coverage-94.1%25-brightgreen.svg)](#开发)
[![license](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**不依赖任何 Agent 框架，从零写一个能实际干活的终端 Coding Agent。** 流式调用 OpenAI 兼容或 Anthropic 原生 Messages 模型，在「模型 ↔ 工具」循环里读写文件、执行命令；会话是可分支的 append-only JSONL 树；审批、命令策略、路径边界与审计日志分层防护；内置评测集既能跑真实模型，也能离线验证「任务种子必失败、参考解必通过」；`bash` 可选跑在禁用网络的一次性 Docker 容器里，上下文用量以 Provider 上报的 usage 锚定并在溢出时自动压缩重试。

| 可核对的数字 | 证据 |
| --- | --- |
| **550 个测试通过、覆盖率 94.5%**，mypy strict 与 ruff 零告警 | `make gate`，CI 日志 |
| **3 个 OS 上同时跑 Python 3.12 与 3.13**（`test` + `test-py313` 两个 job）全绿 | `.github/workflows/ci.yml` |
| **17 个真实模型评测任务 + 消融**：长会话压缩修复后 5/5 通过；压缩进度守卫把 4k 窗口降到 8.0 次压缩/run（tokens −55%、每 run 成本 −46%，耗时 1.9×），8k 窗口仅 3.2 次压缩/run（耗时 1.23×）；收尾机制在 3 轮预算压力下 6/16 vs 4/16；并行工具 4.29s vs 串行 7.89s | [`docs/ablation-long-session-deepseek.json`](docs/ablation-long-session-deepseek.json) |
| **三层包单向依赖**：`mini_coding → mini_ai → mini_agent`，内核零第三方依赖，AST 测试守护 | `tests/test_architecture.py` |
| **安全边界有回归测试**：路径穿越 / symlink 逃逸 / 命令策略 / 审计脱敏；可选 Docker 沙箱后端 | `tests/test_path_safety.py`、`src/mini_coding/sandbox.py` |

![mini-agent 终端演示](docs/demo.svg)

<sub>演示由 `uv run python scripts/render_demo.py` 驱动真实 CLI + 本地 mock 模型生成，无网络访问。</sub>

工程上拆成三个包，依赖方向单向、边界由测试守护：

| 包 | 职责 | 依赖 |
| --- | --- | --- |
| `mini_agent` | 纯内核：消息、事件、Provider 协议、工具协议、Agent 循环、Harness、会话树 | 仅标准库 |
| `mini_ai` | 模型接入：OpenAI 兼容与 Anthropic Messages 流式客户端、错误分类、重试退避、确定性 FakeProvider | `mini_agent` + `httpx` |
| `mini_coding` | 编码应用层：CodingSession 装配、内置工具、审批、压缩、系统提示词、Skills、信任、子 Agent、MCP、CLI、评测 | 上述两者 + `rich` |

> 设计思想参考了 Pi / Tau 一类 Agent 框架（循环内核、流式事件、工具协议、会话树、分层依赖），代码为独立实现，未复制上游源码。

## 核心特性

<details>
<summary>展开完整特性清单（28 项）</summary>

- **三包分层**：`mini_agent` 零外部依赖，`tests/test_architecture.py` 用 AST 断言内核不 import `rich`/`httpx`/`mini_ai`/`mini_coding`
- **流式事件**：文本、思考（`reasoning_content`）、工具调用全部流式解析；Agent 事件与 Provider 事件分层
- **纯内核循环**：`run_agent_loop` 只依赖协议与 hook（`before_tool_call`、`on_message`、steering / follow_up），不感知压缩、审批、会话文件
- **AgentHarness**：唯一状态持有者（消息、steering / follow_up 队列、取消令牌、事件订阅、历史修复），`prompt()` 是异步生成器
- **并行工具调用**：同一轮多个 `tool_call` 审批按顺序串行、工具并发执行，结果与 `ToolFinished` 严格按原始调用顺序回填；`--no-parallel-tools` 或 `MINI_PARALLEL_TOOLS=0` 可关闭
- **REPL 运行期 steering 与 `/cancel`**：交互式终端运行中输入普通文本注入 steering，输入 `/cancel` 取消当前运行；非 TTY 自动关闭并发读取，保持单次执行行为
- **REPL 多行输入与历史**：行尾反斜杠 `\` 续行；历史持久化到 `~/.mini-agent/history.jsonl`，`/history [count]` 查看，readline 可用时同步到上下键历史
- **可靠性与用量**：Provider 错误分类（`status` / `retryable` / `retry_after`）、可取消的指数退避重试、逐轮与累计 token usage；复用单个 `httpx.AsyncClient`，支持可配置 `request_timeout`；流内 `error` 字段与 `finish_reason=length` 截断会显式暴露
- **6 个内置工具 + 子 Agent + MCP**：`read` / `write` / `edit` / `bash` / `glob` / `grep`（`grep` 支持 `glob` 过滤），`agent` 子 Agent 工具，以及任意 MCP stdio Server 的工具（`mcp__<server>__<tool>`）
- **审批模式**：`ask` / `auto` / `readonly`，写文件与编辑带 unified diff 预览；`a` 对 `bash` 只记住当前命令，其他工具记住工具名
- **命令策略与审计日志**：`config.toml [policy]` 支持 `deny_commands` / `allow_commands` 正则；拒绝规则在所有模式（含 `--yolo`）生效，白名单仅在 `ask` 模式免确认；每次工具决策追加到 `~/.mini-agent/audit.jsonl`（含 `call_id` / `session_id`、脱敏、5MB 轮转保留 `.1`–`.3` 三份备份、`0o600` 权限）
- **会话树 v2**：每条 entry 都有 `id/parent_id`，支持 `/tree`、`/fork`、`/label`、压缩条目与模型切换条目；v1 会话加载时自动迁移；`mini sessions --prune [--keep N]` 清理旧会话（同时清理 `sessions/subagents/` 子 Agent 会话）
- **健壮性与安全边界**：`bash` 支持本地 shell 与 Docker 沙箱两种执行后端；`write` / `edit` / 历史 / eval 保存 / 会话 header 全部原子写；错误信息与审计日志统一脱敏（`mini_ai.redact`，不全局改写模型输出与工具正文）；`read` / `write` / `edit` / `glob` / `grep` 一律拒绝解析后落到工作区外的路径（含 symlink 逃逸）；`read` 流式检测全文件 NUL；MCP 工具输出上限 20000 字符（保留头尾）；REPL 历史额外限制 256KB；POSIX 下 `config.toml` 权限过宽时打印 `chmod 600` 警告；端点拒绝 `stream_options` 时自动降级重试一次
- **可选 Docker 沙箱执行**：`sandbox = "docker"`（或 `--sandbox docker` / `MINI_SANDBOX=docker`）时 `bash` 在一次性容器中运行：`--rm --network none --memory 512m --cpus 1 --pids-limit 256 --security-opt no-new-privileges`，仅工作区挂载到 `/workspace`；超时/取消执行 `docker kill`；默认 `local` 本地 shell；子 Agent 继承设置；`mini doctor` 检查 docker 可用性；明确声明「降低爆炸半径，不是完整安全边界」
- **上下文核算与溢出自愈**：以最近一次成功响应的 `usage.input_tokens` 为锚点，只对之后的消息做字符估算（无有效锚点时回退全量估算）；锚点在模型切换 / 压缩 / 会话切换后失效；Provider 返回 context overflow（HTTP 400/413 + 长度标记）时强制压缩一次并用 `AgentHarness.continue_loop()` 重试同一段历史，不重复插入用户消息
- **成本、耗时与缓存亲和**：每个响应记录 `ResponseTiming(time_to_first_output_ms, total_duration_ms)` 并随会话 JSONL 持久化；终端显示 `ttft=/speed=/cost=`；`mini eval` 表格 / JSON 带 `cost_usd`；`[pricing."<model>"]` 可覆盖单价，`context_limit` 未配置时取模型目录值；OpenAI 兼容请求携带 `prompt_cache_key`（绑定持久会话 id，压缩摘要与子 Agent 不带；Anthropic 协议无此字段，参数忽略）
- **CLI 体验**：主命令与 `mini eval` 支持 `--config PATH`；`mini doctor [--config] [--cwd] [--json]` 一键检查 Python、配置、API Key、工作区、信任、状态目录与 MCP 配置
- **上下文压缩**：token 估算触发阈值，旧消息渲染为单条转写消息送摘要（不重放 tool_calls，避免模型继续对话/输出工具标记），摘要消息固定携带当前用户请求原文与继续执行指令；`compaction` 条目记录 `preserved_request`，切分点不拆开 tool_call 与结果，最新消息超预算时仍总结更早消息；压缩只做有进展的压缩（`plan_compaction` 跳过仅剩摘要或回收过小的前缀，转为把更多真实交换折进摘要），上一版摘要单独渲染为 `## Previous summary` 并要求合并精简；长会话任务压缩后 5/5 通过
- **系统提示词确定性拼装**：base → 工作区/平台 → 工具约定 → AGENTS.md → Skills 索引
- **Skills / 提示模板 / 信任**：`SKILL.md` 与模板 Markdown 发现，模板变量 `$ARGUMENTS` / `$@` / `$1..$9` / `$$`；项目级资源（含 `.mcp.json`）需信任
- **子 Agent**：`agent` 工具在独立上下文与独立会话文件里运行子任务（`explore` 只读 / `general` 通用），有深度限制，事件转发到父渲染器
- **MCP stdio 客户端**：标准库 `asyncio` 子进程 + 行分隔 JSON-RPC 2.0，握手、`tools/list`、`tools/call`，单个 Server 失败隔离；配置解析失败有 warning，错误信息附带 stderr 尾部
- **评测体系**：17 个内置 TOML 任务（10 个核心任务 + 7 个跨文件/行为难题，含长会话 mid-loop 压缩任务），`mini eval` 通过 `CodingSession` 执行（与 CLI 同一套装配、审批、压缩路径），输出 rich 表格或 `--json`（含 tokens、耗时、`cost_usd`），支持 `--save` 基线与 `--compare` 对比；`scripts/run_ablation.py` 跑多配置变体 + 重复次数，给出通过率均值/标准差、成本与失败原因，内置 `wide-context`、`no-wrap-up`、`tight-wrap-up`、`tight-no-wrap-up` 等变体；评测集带元测试：种子必失败、参考解必通过（离线 `FakeProvider` 可复现）；仓库附带 17 任务基线、消融、并行、收尾与长会话压缩实测结果，另有手动触发的 `Real-model evals` workflow
- **可测试性**：513 个用例，不访问网络；Provider 用 httpx `MockTransport`，循环用 `FakeProvider`，另有真实 CLI 子进程 E2E（本地 mock SSE Server）、symlink 逃逸回归、上下文恢复、事件契约与消融统计测试；覆盖率门槛 90%，mypy 严格检查 `src` 与 `tests`
- **工程治理**：`Makefile`（`make gate`）、pre-commit、GitHub Actions CI（`test`：Ubuntu / Windows / macOS × Python 3.12；`test-py313`：三平台 Python 3.13；再加版本一致性 + wheel smoke + actionlint）、Security workflow（bandit / pip-audit / gitleaks）、CODE_OF_CONDUCT / CODEOWNERS、双语文档

</details>

## 四个值得深挖的取舍

1. **并行工具调度的三步拆分**：审批串行、工具并发、结果严格按原始调用序回填；取消用 `asyncio.wait(..., FIRST_COMPLETED)` 与工具任务竞速，未开始的调用补 `Cancelled before execution.` 保证历史合法
2. **append-only 会话树**：所有 entry 带 `id/parent_id`，`/fork` 只追加不改写；压缩是追加 `compaction` 条目而不是覆盖文件，分叉后互不影响；加载时修复悬空 tool_call
3. **安全分层而非单点检查**：路径解析拒绝 `../` 与 symlink 逃逸（含 `grep` 遍历），审批 / 命令策略 / 项目信任 / 审计脱敏各司其职，并明确「护栏不是沙箱」的边界
4. **评测集自证有效**：每个任务的种子必须让至少一个检查项失败，参考解必须通过；真实模型基线与 `--compare` 可做回归对比

展开阐述见 [`docs/design.md`](docs/design.md)。

## 架构

```
                    ┌──────────────────────────────────────────────┐
                    │                mini_coding                   │
                    │ CLI / REPL / 命令 / 渲染 / 审批 / 压缩 /      │
                    │ Skills / 子 Agent / MCP / 评测 / CodingSession│
                    └───────────────┬──────────────────────────────┘
                                    │
              ┌─────────────────────┴─────────────────────┐
              ▼                                           ▼
      ┌───────────────┐                          ┌────────────────┐
      │    mini_ai    │                          │   mini_agent   │
      │ API adapters  │ ───────────────────────▶ │ 循环 / Harness │
      │ retry/errors  │                          │ 事件 / 工具协议│
      │ FakeProvider  │                          │ 会话树存储     │
      └───────────────┘                          └────────────────┘
```

依赖方向固定为 `mini_coding → mini_ai → mini_agent`，内核只依赖标准库。

## 快速开始

要求 Python >= 3.12 与 [uv](https://docs.astral.sh/uv/)。

### 安装

```bash
# 开发安装（克隆仓库后）
uv sync

# 命令行全局安装（PyPI 发布前：从 GitHub 安装；发布后可改用 uv tool install mini-agent）
uv tool install git+https://github.com/li202412/mini-agent.git
```

```bash
uv sync
export OPENAI_API_KEY=sk-...        # PowerShell: $env:OPENAI_API_KEY = "sk-..."

# 单次执行
uv run mini "读一下 README.md 并总结"

# 交互式 REPL（/help 查看斜杠命令，行尾 \ 续行，/history 查看历史，exit / quit 退出）
uv run mini

# 自动放行所有工具（适合受控目录或演示）
uv run mini --yolo --cwd . "修复 math_utils.py 的 off-by-one"

# 继续最近一次会话 / 指定会话文件
uv run mini --continue
uv run mini --session .mini-agent/demo.jsonl "继续刚才的任务"

# 只读模式：只允许 read / glob / grep
uv run mini --readonly "梳理一下项目结构"

# 环境自检（可加 --json / --config PATH / --cwd PATH）
uv run mini doctor
```

兼容任意 OpenAI 格式接口（DeepSeek、通义、Ollama、vLLM 等）：

```bash
export MINI_BASE_URL=http://localhost:11434/v1
export MINI_API_KEY=ollama            # 本地服务可任意填
export MINI_MODEL=qwen2.5-coder:7b
uv run mini "帮我写一个快排"
```

Anthropic 原生 Messages 协议（官方 Claude 端点或 DeepSeek 的 Anthropic 兼容端点）：

```bash
# 官方 Anthropic
export MINI_PROVIDER=anthropic
export ANTHROPIC_API_KEY=sk-ant-...
export MINI_MODEL=claude-sonnet-4-5     # 默认即 claude-sonnet-4-5
uv run mini "帮我写一个快排"

# 或用 DeepSeek 的 Anthropic 兼容端点（真机已验证 17/17）
uv run mini --provider anthropic --base-url https://api.deepseek.com/anthropic --model deepseek-chat "总结 README.md"
```

### 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `OPENAI_API_KEY` / `MINI_API_KEY` | API Key（`MINI_API_KEY` 优先） | 无 |
| `ANTHROPIC_API_KEY` | Anthropic 协议 API Key（`MINI_API_KEY` 之后、`OPENAI_API_KEY` 之前读取） | 无 |
| `MINI_PROVIDER` | 协议：`openai` 或 `anthropic`（`--provider` 优先） | `openai` |
| `MINI_BASE_URL` / `ANTHROPIC_BASE_URL` | 接口地址（`MINI_BASE_URL` 优先；`ANTHROPIC_BASE_URL` 仅在 anthropic 协议下兜底） | `openai` 为 `https://api.openai.com/v1`，`anthropic` 为 `https://api.anthropic.com` |
| `MINI_MODEL` | 模型名 | `openai` 为 `gpt-4o-mini`，`anthropic` 为 `claude-sonnet-4-5` |
| `MINI_MAX_OUTPUT_TOKENS` | Anthropic 请求 `max_tokens`（对应 `max_output_tokens`） | `8192` |
| `MINI_CONTEXT_LIMIT` | 上下文 token 预算（超过 80% 自动压缩） | `128000` |
| `MINI_APPROVAL` | 审批模式：`ask` / `auto` / `readonly` | `ask` |
| `MINI_PARALLEL_TOOLS` | 并行工具调用开关：`0/false/off/no` 关闭，`1/true/on/yes` 开启 | 开启 |
| `MINI_REQUEST_TIMEOUT` | 单次模型请求超时（秒，正数） | `120` |
| `MINI_HOME` | 用户级状态目录（配置、会话、信任、Skills 等） | `~/.mini-agent` |
| `MINI_SANDBOX` | `bash` 执行后端：`local` 或 `docker`（对应 `--sandbox`、`config.toml` 的 `sandbox`） | `local` |

### 配置文件 `~/.mini-agent/config.toml`

`config.toml` 是统一的用户级配置入口（也支持 `MINI_HOME` 重定向）：

```toml
# ~/.mini-agent/config.toml
api_key = "sk-..."
base_url = "https://api.deepseek.com/v1"
model = "deepseek-chat"
provider = "openai"         # openai / anthropic（原生 Anthropic Messages）
max_output_tokens = 8192    # Anthropic 请求的 max_tokens
approval = "ask"            # ask / auto / readonly
max_turns = 12
context_limit = 128000
compact_threshold = 0.8
compaction_enabled = true
retry_max_attempts = 3
request_timeout = 120
agents_md = true
parallel_tools = true
wrap_up_final_turn = true  # 最后一轮隐藏工具并追加收尾提示；false 可回退
audit_log = true
sandbox = "local"           # local / docker
sandbox_image = "python:3.12-alpine"

[policy]
# 匹配到任一正则的 bash 命令直接拒绝（所有模式生效，包括 --yolo）
deny_commands = ['rm\s+-rf', 'git\s+push\s+--force']
# ask 模式下匹配这些正则的 bash 命令自动放行（白名单）
allow_commands = ['^pytest\b', '^python -m pytest\b']

[pricing."deepseek-chat"]
# 可选：覆盖内置参考单价（美元 / 百万 tokens）
input_per_mtok = 0.27
output_per_mtok = 1.10

[mcp_servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
env = { NODE_NO_WARNINGS = "1" }
timeout_seconds = 30
```

- 优先级：**CLI 参数 > 环境变量 > `config.toml` > 内置默认**
- 默认读取 `$MINI_HOME/config.toml`，可用 `--config PATH`（主命令与 `mini eval` 均支持）指定其他路径
- `--no-compact`、`--no-agents-md`、`--no-parallel-tools` 仅在显式指定时覆盖配置文件
- 未知 key、类型错误、非法 `approval` 或 `provider`、`[policy]` 中的非法正则、`mcp_servers.<name>` 缺少 `command` 或 `timeout_seconds` 非正数都会报 `ConfigError`，CLI 以退出码 2 退出
- POSIX 下若配置文件对同组/其他用户可读（`mode & 0o077`），启动时打印 warning 提示 `chmod 600`（不阻断启动）
- `api_key` 写在本地文件便于开发，请自行保护文件权限；CI 或共享环境建议改用环境变量

### 命令行参数

| 参数 | 说明 |
| --- | --- |
| `-m/--model` | 覆盖模型名 |
| `--provider {openai,anthropic}` | 选择协议（默认 `MINI_PROVIDER` / `config.toml` 或 `openai`） |
| `--base-url` | 覆盖接口地址（Anthropic 支持根地址 `/anthropic` 或带 `/v1` 的地址） |
| `--config PATH` | 指定 `config.toml` 路径（默认 `$MINI_HOME/config.toml`） |
| `--cwd` | 工具工作目录（默认当前目录） |
| `--session PATH` | 指定会话文件（不存在则创建） |
| `--continue` | 恢复最近的会话 |
| `--max-turns N` | 每次提问最大模型轮数（默认 12） |
| `--context-limit N` | 上下文 token 预算 |
| `--no-compact` | 关闭自动上下文压缩 |
| `--no-session` | 不落盘 |
| `--no-retry` | 关闭 Provider 重试 |
| `--no-agents-md` | 不加载 AGENTS.md |
| `--no-parallel-tools` | 同一轮工具调用逐个串行执行 |
| `--sandbox {local,docker}` | `bash` 执行后端（默认读 `MINI_SANDBOX` / `config.toml`） |
| `--yolo` | 等价于审批模式 `auto` |
| `--readonly` | 等价于审批模式 `readonly` |
| `--version` | 版本 |

子命令：

- `mini eval [--tasks DIR] [--filter TEXT] [--json] [--timeout SEC] [--save PATH] [--compare PATH] [--config PATH] [--provider {openai,anthropic}] [--model NAME] [--base-url URL]`：运行评测，可保存基线与对比
- `mini sessions [--prune] [--keep N]`：列出已保存的会话文件；`--prune` 删除旧会话（默认在每个会话目录保留最新 20 个，`--keep` 必须与 `--prune` 一起使用；`sessions/subagents/` 同步清理）
- `mini doctor [--config PATH] [--cwd PATH] [--json]`：环境自检，存在 `fail` 项返回 1，否则返回 0（`warn` 不算失败）

交互式 REPL 运行期间（TTY）可以继续输入：普通文本会注入 steering，在下一轮模型请求前生效；输入 `/cancel` 取消当前运行；`exit` / `quit` 退出。

输入以反斜杠 `\` 结尾时继续读取下一行（提示符 `... `），合并为带换行的单条输入；续行中留空则结束输入，续行中按 Ctrl-C / EOF 会取消本次输入而不是提交已输入的部分。历史记录追加到 `~/.mini-agent/history.jsonl`（最多 500 条且不超过 256KB，连续重复自动去重，至少保留最新 1 条），`/history [count]` 查看最近记录；`/exit`、`/quit` 不写入历史。环境支持 `readline` 时同步到上下键历史；Windows 标准库没有 `readline`，上下键历史不可用，但 `/history` 仍可查看。

### 斜杠命令

| 命令 | 说明 |
| --- | --- |
| `/help` | 列出所有命令 |
| `/history [count]` | 查看最近历史输入（默认 20 条） |
| `/usage` | 当前会话累计 token 与轮数 |
| `/tools` | 列出当前注册的工具（含 `agent` 与 `mcp__*`） |
| `/skills` | 列出可用 Skills |
| `/mcp` | 列出已连接的 MCP Server 与工具 |
| `/prompt [name] [args]` | 列出或展开提示模板并发送给模型 |
| `/model [name]` | 查看或切换模型（写入 `model_change` 条目） |
| `/compact` | 手动压缩上下文（追加 `compaction` 条目） |
| `/tree` | 以 rich Tree 展示会话树（活动路径高亮） |
| `/fork <entry-id>` | 切换活动叶节点到历史条目并重放消息 |
| `/label <entry-id> <text>` | 给条目打标签 |
| `/new` | 新建会话文件并切换 |
| `/sessions` | 列出历史会话文件 |
| `/resume <id\|number>` | 恢复历史会话 |
| `/exit` / `/quit` | 退出 |

## 工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `read` | `path`, `start_line?`, `end_line?` | 流式读取文本文件，最多 400 行 / 20000 字符，超出截断；流式检测整个文件中的 NUL，二进制文件返回错误 |
| `write` | `path`, `content` | 原子创建或覆盖文件（临时文件 + `os.replace`），自动建父目录 |
| `edit` | `path`, `old_string`, `new_string`, `replace_all?` | 精确替换（原子写，失败不破坏原文件）；多处匹配需 `replace_all` |
| `bash` | `command`, `timeout_seconds?` | 在工作目录执行命令（POSIX 用 `/bin/sh -c`，Windows 用 PowerShell `-NoLogo -NoProfile -NonInteractive -Command`，无 PowerShell 时回退 `cmd /c`），默认 60s 超时，输出保留头尾，超时/取消清理整个子进程树 |
| `glob` | `pattern`, `path?` | 按通配符查找文件，最多 200 条结果 |
| `grep` | `pattern`, `path?`, `glob?` | 正则搜索文件内容，最多 50 条匹配，跳过 `.git`/`.venv`/`__pycache__` |
| `agent` | `task`, `agent?` (`explore` \| `general`) | 子 Agent 工具，见下文 |
| `mcp__<server>__<tool>` | 由远端 MCP Server 定义 | MCP 工具，输出超过 20000 字符时保留头尾并标注截断，见下文 |

所有文件路径都会 `resolve()` 后校验必须位于工作目录内，防止 `../` 越界。注意：这不是沙箱，`bash` 仍可执行任意命令。

Windows 下 `bash` 工具使用 PowerShell 7（`pwsh`）优先、否则 Windows PowerShell，并在启动脚本中统一 UTF-8 输出与退出码；系统提示词会注入当前 `Platform` / `Shell` 以及 PowerShell 语法提示（用 `;` 代替 `&&`），工具描述也会标注当前 shell。

## 审批模式

| 模式 | 只读工具（`read` / `glob` / `grep`） | 其他工具（`write` / `edit` / `bash` / `agent` / `mcp__*`） |
| --- | --- | --- |
| `ask`（默认） | 自动放行 | 弹出确认；输入 `a` / `always` 在本进程内记住放行 |
| `auto`（`--yolo`） | 放行 | 放行 |
| `readonly`（`--readonly`） | 放行 | 拒绝并回传错误给模型 |

- 输入 `a` / `always` 时，`bash` 只记住当前这条命令（命令文本相同才免确认），其他工具记住工具名并在本会话内免确认
- 审批通过内核的 `before_tool_call` hook 注入，循环本身不写策略
- `write` / `edit` 会先展示 unified diff（截断 60 行），`bash` 展示 `$ command`，`mcp__*` 展示 JSON 参数
- 非交互场景（单次执行）默认拒绝非只读调用，并提示使用 `--yolo`
- 子 Agent 在父级审批 `agent` 调用后，其内部工具调用共享同一审批 hook；`explore` 子 Agent 本身只有只读工具

## 命令策略与审计日志

`config.toml` 的 `[policy]` 用 Python 正则匹配 `bash` 工具的 `command`（`re.search`）：

| 配置 | 语义 |
| --- | --- |
| `deny_commands` | 命中任一正则即拒绝，优先于 `allow_commands`，且在 `ask` / `auto`（`--yolo`）/ `readonly` 所有模式下生效 |
| `allow_commands` | 仅在 `ask` 模式下让命中的 `bash` 命令免确认；`readonly` 模式仍拒绝所有非只读工具 |

- 策略在 `before_tool_call` hook 中执行，子 Agent 的工具调用共享同一 hook，因此同样受策略约束
- 被拒绝时模型收到 `Tool call denied by policy: ...`，不会执行命令
- 每次工具决策（包括只读放行、策略拒绝、用户确认/拒绝、`auto` 放行）追加一行 JSONL 到 `~/.mini-agent/audit.jsonl`（受 `MINI_HOME` 控制）

```json
{"ts":"2026-12-31T05:00:00+00:00","tool":"bash","call_id":"call_1","decision":"deny","reason":"policy_deny","arguments":{"command":"rm -rf build"},"session_id":"a1b2c3","workspace":"/repo","detail":"rm\\s+-rf"}
```

- 字段：`ts`、`tool`、`call_id`、`decision`（`allow` / `deny`）、`reason`（`policy_deny` / `policy_allow` / `auto` / `auto_allow` / `user_approved` / `user_denied` / `readonly_tool` / `readonly_mode`）、`arguments`、`session_id`（会话启用时）、`workspace`、策略命中时的 `detail`
- `arguments` 中 `content` / `old_string` / `new_string` 只记录 `<N chars>`，不保存文件正文；其他字符串先脱敏再截断到 200 字符
- 脱敏规则：`api_key` / `token` / `secret` / `password` 赋值（`=` 或 `:`）、`Bearer <token>`、`sk-<...>` 都会替换为 `***`；同一套规则（`mini_ai.redact`）也用于 HTTP 错误体、SSE `error` 帧、`request failed`、渲染器 `AgentError` 与 CLI 错误输出。模型输出与工具正文不做全局脱敏（避免破坏代码），分享前请自行检查
- 日志达到 5 MB 时按 `audit.jsonl.1 → .2 → .3` 轮转（保留 3 份备份，`MAX_AUDIT_BACKUPS = 3`）；写入后在支持的系统上设置 `0o600` 权限
- `audit_log = false` 可关闭审计；`mini eval` 默认不写审计日志
- 审计写入失败不会阻断工具调用

## Skills、提示模板与项目信任

用户级资源位于 `~/.mini-agent/`（或 `MINI_HOME`），始终加载：

```
~/.mini-agent/
├── AGENTS.md
├── skills/<name>/SKILL.md
└── prompts/<name>.md
```

项目级资源位于工作目录，**只有工作区被信任后才加载**：

```
<workspace>/
├── AGENTS.md
├── .mcp.json
├── skills/<name>/SKILL.md
└── prompts/<name>.md
```

- `SKILL.md` 支持 `---` frontmatter（`name` / `description`），Skills 以索引形式进入系统提示词，模型可自行读取正文
- 提示模板支持 `$ARGUMENTS`、`$@`、`$1`..`$9`、`$$`；无参数时原样返回
- 信任记录在 `~/.mini-agent/trust.json`；交互式启动时若发现项目级资源（`AGENTS.md` / `skills` / `prompts` / `.mcp.json`）会询问一次，非交互模式默认忽略并提示
- trust 只是「允许读取项目内提示词/配置」，不是安全沙箱

## 子 Agent

`agent` 工具把一个聚焦子任务交给独立上下文的子 Agent：

- 子 Agent 使用独立的 `AgentHarness`、独立消息历史、独立会话文件（`~/.mini-agent/sessions/subagents/*.jsonl`），不继承父消息
- `explore`：只读工具集（`read` / `glob` / `grep`）；`general`：完整工具集，并在深度允许时带上 `agent` 自身
- 默认子任务最大 8 轮（`SUBAGENT_MAX_TURNS`），最大嵌套深度 2（`MAX_SUBAGENT_DEPTH`）
- 子 Agent 开始 / 结束通过 `SubagentStarted` / `SubagentFinished` 事件通知父渲染器
- 父级取消时子任务随之取消，最终只把最后一条助手消息作为摘要返回给父模型

## MCP 配置

MCP Server 可写在 `~/.mini-agent/config.toml` 的 `[mcp_servers.<name>]`（见上文配置示例），也兼容旧的 `~/.mini-agent/mcp.json`；项目级 `<workspace>/.mcp.json` 仅在信任后加载：

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
      "env": {"NODE_NO_WARNINGS": "1"},
      "timeout_seconds": 30
    }
  }
}
```

- 合并顺序：`~/.mini-agent/mcp.json` < `~/.mini-agent/config.toml [mcp_servers]` < `<workspace>/.mcp.json`（需信任），同名后者覆盖
- `timeout_seconds` 控制单次 JSON-RPC 请求超时，默认 30 秒
- 启动时完成 `initialize` 握手与 `tools/list`，把每个远端工具包装成 `mcp__<server>__<tool>`；单次工具输出超过 20000 字符时保留头尾各一半并插入 `[N chars truncated]` 标记，`isError` 原样透传
- 协议为行分隔 JSON-RPC 2.0，基于标准库 `asyncio.create_subprocess_exec`，不引入官方 SDK
- 单个 Server 启动失败只记录 warning 并跳过，不影响其他工具；`.mcp.json` 解析失败或缺少 `mcpServers` 也会记录 warning，请求超时/进程退出信息会附带最后几行 stderr
- `CodingSession.aclose()` 统一 terminate / kill 子进程；`/mcp` 查看连接状态
- 已知限制（非目标）：不自动重连、不支持 MCP resources / prompts 能力

## 会话树

会话文件是 append-only JSONL，v2 每条 entry 都有 `id`、`parent_id`、`kind`：

```jsonl
{"type":"meta","version":2,"id":"...","created_at":"...","model":"gpt-4o-mini","workspace":"..."}
{"type":"entry","id":"a1","parent_id":null,"kind":"message","ts":"...","payload":{"message":{...}}}
{"type":"entry","id":"b2","parent_id":"a1","kind":"message","ts":"...","payload":{"message":{...}}}
{"type":"entry","id":"c3","parent_id":"b2","kind":"compaction","ts":"...","payload":{"summary":"...","kept_count":2}}
```

- `kind`：`message` / `compaction` / `label` / `leaf` / `model_change`
- 重放时沿活动路径处理：`compaction` 变为「摘要消息 + 末尾 `kept_count` 条消息」，`label` / `leaf` / `model_change` 不影响消息
- 当前活动叶节点始终是文件最后一条 entry；`/fork` 追加 `leaf` 条目指向历史节点，分支各自压缩互不影响
- v1 会话文件加载时在内存建链并原子重写为 v2
- 每条 entry 追加后 `flush + fsync`；加载时容忍最后一行截断，中间损坏报错
- `repair_tool_history` 在加载与中断后修复悬空 tool_call / 孤儿结果

## 上下文压缩

- 估算 `system prompt + 工具 schema + 历史` 的 token，超过 `context_limit × 0.8` 时在请求前自动压缩；也可 `/compact` 手动触发
- 切分点从最新消息往前累计到 `keep_tokens`，不会拆开 assistant(tool_calls) 与其 tool 结果
- 摘要请求复用同一 Provider，结果作为一条 user 摘要消息放回历史开头，并在会话树追加 `compaction` 条目
- 压缩失败的摘要请求只发出 `AgentError`，不终止当前对话

## Docker 沙箱验证记录

2026-12-31 在本机 Docker 29.8.0（Linux 引擎）上对真实容器验证。本机直连 Docker Hub 超时，通过镜像源 `docker.m.daocloud.io/library/python:3.12-alpine` 拉取后 `docker tag` 为默认镜像 `python:3.12-alpine`（同一上游镜像，digest `sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc`，`Python 3.12.16`）。

| 验证项 | 实测结果 |
| --- | --- |
| 默认镜像集成测试 | `MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py` → **4 passed in 6.21s** |
| 容器写工作区 | 容器内 `printf data > inside.txt` 成功，宿主机读到 `data` |
| 资源限额 | cgroup v2：`memory.max=536870912`（512m）、`pids.max=256`、`cpu.max=100000 100000`（1 核） |
| 网络隔离 | `/sys/class/net` 仅 `lo`；容器内 `socket.connect(("1.1.1.1", 53))` 抛 `OSError` 被拒 |
| 退出码透传 | `exit 7` → `exit_code=7` |
| 超时 / 取消回收 | `sleep 30` + `timeout=2` 在 2.7s 回收；取消在 2.0s 回收；`docker ps -a` 无 `mini-sandbox-*` 残留 |
| `mini doctor` | `sandbox: ok docker image=python:3.12-alpine` |
| 真实模型 + 默认镜像 | deepseek-chat 3 轮：`write hello.py`（宿主机）→ 容器内 `python hello.py` → 输出 `hello from python sandbox`，TTFT/速度/成本正常显示，无残留容器 |

可复现：

```bash
MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py
# 4 passed in 6.21s（默认 python:3.12-alpine；可用 MINI_TEST_DOCKER_IMAGE 覆盖镜像）
```

注：资源限额、超时/取消与退出码探针另在本地 `mcr.microsoft.com/dotnet/runtime:10.0`（Ubuntu 24.04）上交叉验证过，结果一致。

## 评测

内置 17 个任务（`src/mini_coding/evals/tasks/*.toml`）。10 个核心任务覆盖：修 off-by-one、创建配置文件、跨文件改名、修测试让 `python -m pytest` 通过、跨文件新增函数并使用、grep/glob 搜索并生成报告、修复空输入/零值边界条件、删除未使用函数、按测试新建模块、修复跨包导入。另有 7 个跨文件/行为难题，检查项全部基于行为而非文本匹配：

| 难题任务 | 考察点 | 行为级检查 |
| --- | --- | --- |
| `fix-cache-expiry` | 跨 `cache.py` / `expiry.py` 定位 TTL 边界根因 | `python -m pytest -q` 全绿，且错误比较式不再存在 |
| `add-upper-flag` | 给 argparse CLI 加 `-u / --upper` 且不改默认行为 | 测试套件 + `python -m app hello --upper` 实际输出 `HELLO` |
| `break-import-cycle` | 解除 `models.py` ↔ `serializer.py` 循环导入并保持公有行为 | 测试套件 + `python demo.py` 正常退出 |
| `fix-config-precedence` | 多文件配置优先级 defaults < file_values < env 根因 | pytest + 运行时优先级断言 |
| `fix-retry-boundary` | 1-based `attempt >= max_attempts` 重试边界 | pytest + 运行时断言 |
| `parallel-independent-checks` | 单轮并行发出 3 个各耗时 1.5s 的 bash 调用，再汇总结果 | `result.txt` 内容顺序检查（耗时用于并行/串行消融对比） |
| `long-session-compaction` | 8 个日志文件逐个读取并把匹配 id 写入 `out_N.txt`；任务级 `context_limit=4000` 在默认阈值下触发 mid-loop 压缩 | 逐文件校验 `out_N.txt` 内容（不依赖模型记忆） |

评测集自带质量约束（`tests/test_eval_quality.py`）：每个内置任务在种子工作区上**必须至少失败一个检查项**，避免平凡任务虚高通过率；7 个难题各有一份参考解，用 `FakeProvider` 脚本化跑完 `CodingSession` 完整流程验证可解，全程离线、不花 token；其中并行任务参考解同时断言 3 个 1.5s 调用在 4s 内完成，长会话任务参考解断言 `compactions >= 1`。

```bash
uv run mini eval                                  # rich 表格 + 汇总
uv run mini eval --filter rename                  # 按任务 id 子串过滤
uv run mini eval --json                           # JSON 输出，便于脚本处理
uv run mini eval --tasks ./my-tasks --timeout 120
uv run mini eval --save eval-baseline.json        # 保存本次结果作为基线
uv run mini eval --compare eval-baseline.json     # 与基线对比（表格）
uv run mini eval --json --compare eval-baseline.json  # 对比结果输出 JSON
```

示例输出（示意，非真实运行）：

```
             mini-agent evals
┏━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━━┓
┃ task               ┃ status ┃ turns ┃ tokens ┃ time  ┃ details ┃
┡━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━━┩
│ fix-off-by-one     │ passed │     2 │   1234 │ 2.10s │ -       │
│ create-config      │ passed │     2 │    980 │ 1.80s │ -       │
│ rename-function    │ passed │     4 │   2210 │ 4.30s │ -       │
│ fix-failing-test   │ failed │     8 │   5012 │ 9.90s │ ...     │
└────────────────────┴────────┴───────┴────────┴───────┴─────────┘
3/4 passed  tokens=9436  time=18.10s
```

真实模型实测（`deepseek-chat`，2027-01-01，17 个任务，启用最后一轮收尾，基线见 `docs/eval-baseline-deepseek-chat.json`）：

| 任务 | 结果 | 轮数 | tokens | 耗时 | 成本 |
| --- | --- | --- | --- | --- | --- |
| `add-function-and-use` | passed | 5 | 7855 | 3.42s | $0.0025 |
| `add-upper-flag` | passed | 5 | 9155 | 3.73s | $0.0029 |
| `break-import-cycle` | passed | 5 | 9718 | 4.69s | $0.0031 |
| `create-config` | passed | 3 | 4172 | 1.37s | $0.0012 |
| `create-helper-module` | passed | 5 | 7858 | 3.81s | $0.0024 |
| `fix-boundary-case` | passed | 5 | 10191 | 5.52s | $0.0031 |
| `fix-cache-expiry` | passed | 7 | 18244 | 10.97s | $0.0062 |
| `fix-config-precedence` | passed | 5 | 8832 | 3.81s | $0.0027 |
| `fix-failing-test` | passed | 8 | 16766 | 10.28s | $0.0051 |
| `fix-import` | passed | 4 | 5785 | 2.67s | $0.0017 |
| `fix-off-by-one` | passed | 3 | 4196 | 1.34s | $0.0013 |
| `fix-retry-boundary` | passed | 5 | 8400 | 4.01s | $0.0025 |
| `long-session-compaction` | passed | 19 | 70500 | 22.74s | $0.0230 |
| `parallel-independent-checks` | passed | 3 | 4578 | 3.83s | $0.0014 |
| `remove-unused-function` | passed | 6 | 11147 | 5.68s | $0.0035 |
| `rename-function` | passed | 5 | 8040 | 4.12s | $0.0025 |
| `search-and-report` | passed | 3 | 4235 | 2.22s | $0.0013 |

**17/17 passed**，总计 209672 tokens、94.19s、**$0.0666**（0.10.1 为 236162 tokens、116.12s、$0.0788）。其中 `long-session-compaction` 19 轮、70500 tokens、22.74s、$0.0230（0.10.1 为 18 轮、94556 tokens、35.60s、$0.0340）；其余 16 个任务合计 139172 tokens、71.45s、$0.0436，与 0.10.1 的其余 16 任务（141606 tokens、80.52s、$0.0448）持平略优（运行间波动）。0.10.0 该任务曾出现压缩后 6 轮提前收尾（16/17），修复见 0003 与下节。

### 长会话 mid-loop 压缩专项

`long-session-compaction` 在任务级 `context_limit=4000`、**默认阈值 0.8** 下运行；`baseline` 5 次、`wide-context`（`context_limit=8000`）5 次、`no-compaction` 3 次（`--filter long-session --variants "baseline:5,wide-context:5,no-compaction:3"`，结果见 `docs/ablation-long-session-deepseek.json`，规格见 [`0004`](docs/specs/0004-compaction-progress-and-window.md)、[`0003`](docs/specs/0003-preserve-request-across-compaction.md)、[`0002`](docs/specs/0002-long-session-mid-loop-compaction.md)）：

| 变体 | 通过 | 平均轮数 | 平均压缩次数 | 平均 tokens | 平均耗时 | 每 run 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline`（4k 窗口，5 次） | **5/5** | 19.6 | **8.0** | **73445** | 23.8s | **$0.0240** |
| `wide-context`（8k 窗口，5 次） | **5/5** | 18.6 | **3.2** | **103951** | 15.6s | **$0.0303** |
| `no-compaction`（关闭压缩，3 次） | 3/3 | 19.0 | 0.0 | **161262** | 12.6s | **$0.0447** |

- **0.10.1 的 16.2 次压缩/run 多数在空转**：诊断显示一次 19 次压缩里 16 次 `removed=1` —— 待压缩前缀只剩上一条摘要消息，`safe_split_index` 为保住最近工具交换把切分点留在摘要后，结果每轮都在重写摘要，tokens 出现 `1774→1793` 不降反增，摘要从 571 膨胀到 744 tokens，却继续触发压缩；另有切分只回收约 40 tokens 的小交换却付出一次完整摘要请求。
- **三项改动**（详见 spec 0004）：① `plan_compaction` 要求前缀含真实内容且可回收 token ≥ `max(1, keep_tokens // 8)`，否则把切分点右移到下一个安全工具交换边界、把更多真实交换折进摘要，找不到边界就返回 `None`（不做无进展压缩）；② `render_transcript` 把上一版摘要渲染成 `## Previous summary`（不重复 pinned request 与继续指令），摘要提示要求合并上一版摘要、精简到 200 词内并丢弃过期细节；③ `CodingSession._can_compact()` 在首轮、mid-loop 与溢出恢复前统一判断，跳过时不再发孤立的 `CompactionStarted` / 摘要请求。
- **收益与代价（如实记录）**：4k baseline 5/5，压缩 8.0 次/run（−51%），tokens 73445（对比 0.10.1 −26%；对比关闭压缩 −55%），每 run $0.0240（对比关闭压缩 −46%），耗时 23.8s（仍为关闭压缩的 1.9×，每次摘要仍是独立 LLM 请求）。8k `wide-context` 5/5，3.2 次压缩/run，tokens 103951（对比关闭压缩 −36%），$0.0303/run（−32%），耗时 15.6s（仅 1.23×）：窗口接近真实比例时重新拿回成本/时间优势；4k 更省 token/成本但延迟更高，8k 更快但保留更多原文。
- **仍已知的限制**：摘要输出实测仍约 420–700 tokens（200 词目标未严格达成）；4k 小窗口下压缩仍较频繁。0.10.0/0.10.1 的旧长会话数字已被本次结果取代。

### 消融与稳定性实测

**最后一轮收尾专项（当前默认开启）**：先看普通 16 任务，再看 3 轮预算压力。结果见 `docs/ablation-wrap-up-deepseek.json` 与 `docs/ablation-wrapup-stress-deepseek.json`，规格见 [`docs/specs/0001-final-turn-wrap-up.md`](docs/specs/0001-final-turn-wrap-up.md)。

| 场景 | 变体 | 通过 | 轮数均值 | tokens 均值 | 耗时均值 | 总成本 |
| --- | --- | --- | --- | --- | --- | --- |
| 正常预算 | `baseline`（收尾开启，3 次重复） | 48/48（100% ±0.0pp） | 4.9 | 8915 | 5.1s | $0.1337 |
| 正常预算 | `no-wrap-up`（收尾关闭） | 16/16（100%） | 4.9 | 8747 | 5.0s | $0.0436 |
| 预算压力 `max_turns=3` | `tight-wrap-up`（收尾开启） | **6/16（37.5%）** | 2.9 | 3570 | 2.3s | $0.0189 |
| 预算压力 `max_turns=3` | `tight-no-wrap-up`（收尾关闭） | **4/16（25.0%）** | 2.9 | 4436 | 2.4s | $0.0222 |

- **正常预算**：两种变体都 100%，本轮没有任务耗尽轮数，因此测不出差异、也没有引入回退（tokens +2% 属噪声）。
- **预算紧张时收益明确**：3 轮上限下，收尾开启 6/16 vs 关闭 4/16（+12.5pp），收尾开启的失败里已无 `stop_reason=max_turns`（全部变成「检查未通过」），关闭时 8 个失败全是 `max_turns`；同时 tokens −19.5%、成本 −15%，因为最后一轮不再发起无用的工具调用。
- **结论**：收尾机制只在预算真正触底时生效，保持默认开启；它把「改对了但收不了尾」变成「正常总结并结束」，对正常长预算无副作用。

**0.9.0 基线消融（启用收尾之前，16 任务 × 5 变体，`--concurrency 4`；结果见 `docs/ablation-deepseek-chat.json`）**：

| 变体 | 运行数 | 通过 | 轮数均值 | tokens 均值 | 耗时均值 | 总成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline`（3 次重复） | 48 | 47/48（97.9% ±2.9pp） | 4.9 | 8600 | 4.8s | $0.1278 |
| `no-compaction` | 16 | 15/16（93.8%） | 4.8 | 8508 | 4.8s | $0.0418 |
| `aggressive-compaction`（`context_limit=200`，触发 mid-loop 压缩） | 16 | 11/16（68.8%） | 5.8 | 12361 | 13.6s | $0.0690 |
| `sequential-tools` | 16 | 15/16（93.8%） | 5.1 | 9473 | 5.9s | $0.0470 |
| `reasoner`（`deepseek-reasoner`） | 16 | 14/16（87.5%） | 5.5 | 10874 | 6.7s | $0.1134 |

**并行工具调用专项消融**（`--filter parallel --variants "baseline:3,sequential-tools:3"`，结果见 `docs/ablation-parallel-deepseek.json`）：

| 变体 | 运行数 | 通过 | 平均耗时 | 平均 tokens |
| --- | --- | --- | --- | --- |
| `baseline`（并行执行工具） | 3 | 3/3 | **4.29s** | 4557 |
| `sequential-tools`（串行执行工具） | 3 | 3/3 | **7.89s** | 4555 |

能得出的结论：

- **稳定性**：baseline 三次重复分别为 16/16、15/16、16/16（1.0 / 0.9375 / 1.0，总体 97.9% ±2.9pp）；唯一失败 `break-import-cycle#2` 为 `stop_reason=max_turns`。`no-compaction`、`sequential-tools`、`reasoner` 的失败也全部是 `max_turns`——当前任务集的主要失败模式仍是「收不了尾」。
- **mid-loop 压缩钩子有效，但过激会伤效果**：`CodingSession` 新增内核 `before_turn` 钩子，在第 2 轮起每次请求前按锚定 usage 检查并压缩。`aggressive-compaction`（200 tokens 窗口）实测触发：tokens 均值 +44%（8600→12361）、耗时 +183%（4.8→13.6s）、单次成本 +62%（$0.00266→$0.00431）、通过率从 97.9% 掉到 68.8%（5 个失败全部 `max_turns`）→ 结论：默认阈值保持不变，不要为小任务设置过小上下文窗口。该轮还暴露并修复了 `safe_split_index` 的真实 bug（切分可能把并行工具结果和对应 tool_call 拆开，导致摘要请求 400），已补回归测试。
- **并行工具调用现在可测**：专项任务里 3 个各 sleep 1.5s 的独立 bash 调用，并行 4.29s vs 串行 7.89s（省下约 3.6s ≈ 2×1.5s），tokens/成本/通过率一致；16 任务全量里 `sequential-tools` 与 baseline 的通过率差异（93.8% vs 97.9%）落在重复噪声内。结论：并行调度在能产生并行工具调用时收益明确，应保持默认开启。
- **模型选择**：`reasoner` 通过率 87.5%（2 个 `max_turns`），tokens +26%，单次成本约 $0.00709 vs chat $0.00266（≈**2.7×**）→ 在当前任务集上仍不值得作为默认模型。
- **复现**：
  ```bash
  uv run python scripts/run_ablation.py --variants "baseline:3,no-compaction,aggressive-compaction,sequential-tools,reasoner" --concurrency 4
  uv run python scripts/run_ablation.py --filter parallel --variants "baseline:3,sequential-tools:3" --concurrency 2
  uv run python scripts/run_ablation.py --variants "baseline:3,no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --variants "tight-wrap-up,tight-no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --filter long-session --variants "baseline:5,wide-context:5,no-compaction:3" --concurrency 3
  ```
  也可在 Actions 手动触发 `Real-model evals` workflow（`mode=eval|ablation`，需 `DEEPSEEK_API_KEY` secret，缺失时自动跳过）。

任务文件格式：

```toml
[task]
id = "fix-off-by-one"
prompt = "Fix the off-by-one bug in math_utils.py so add(a, b) returns the sum of a and b."
max_turns = 6

[files]
"math_utils.py" = """
def add(a, b):
    return a + b + 1
"""

[[checks]]
type = "file_contains"
path = "math_utils.py"
text = "return a + b"

[[checks]]
type = "file_not_contains"
path = "math_utils.py"
text = "a + b + 1"

[[checks]]
type = "command_succeeds"
command = "python -m pytest -q"
```

- 检查类型：`file_exists`、`file_contains`、`file_not_contains`、`command_succeeds`（`python ...` 自动替换为当前解释器）
- 每个任务在独立临时工作区运行，统计 `turns`、`usage`、`duration_seconds`、`stop_reason`、失败检查详情
- `--save` 写入与 `--json` 相同结构的结果数组；`--compare` 按任务输出 `improved / regressed / same / new / missing`
- 退出码：全部通过 0，有失败 1，加载/配置错误或基线读取失败 2

## Doctor

`mini doctor` 一次检查本地运行环境，适合安装后或排查问题时使用：

```bash
uv run mini doctor
uv run mini doctor --json
uv run mini doctor --config ./config.toml --cwd ./project
```

示例输出：

```
ok python: 3.12.14 at /path/to/python
ok config: workspace=/home/user/project model=gpt-4o-mini
warn api_key: missing API key: set OPENAI_API_KEY or MINI_API_KEY
ok workspace: /home/user/project
ok trust: no trust confirmation needed
ok state: home=/home/user/.mini-agent sessions=5 audit=present
ok mcp: 0 server(s) configured
all checks passed
```

- 检查项：`python`（>= 3.12）、`config`（加载与校验）、`api_key`（有 key 或自定义 base URL 即 ok，否则 warn）、`sandbox`（local 固定 ok；docker 检查可执行文件是否存在，缺失为 fail）、`workspace`（存在且可写）、`trust`（发现项目资源但未信任时 warn）、`state`（`MINI_HOME` 可写并统计会话数 / 审计日志）、`mcp`（已配置 Server 数量）
- 存在 `fail` 项返回退出码 1，只有 `warn` 时返回 0
- `--json` 输出 `{"ok": true/false, "checks": [{"name", "status", "detail"}]}`，便于脚本消费

## 开发

```bash
uv sync
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q --cov --cov-report=term-missing
uv build
# 或直接运行完整门禁
make gate
```

测试不访问网络：Provider 用 httpx `MockTransport` 构造 SSE，循环与子 Agent 用 `FakeProvider`，MCP 测试启动本地临时 Python 脚本作为 Server，`tests/test_e2e.py` 用真实 CLI 子进程 + 本地 mock SSE Server，`tests/test_path_safety.py` 覆盖 symlink 逃逸边界，`tests/test_eval_quality.py` 守护评测集本身的有效性，`tests/test_ablation.py` 覆盖消融编排/方差/渲染/JSON，`tests/test_loop.py` 覆盖最后一轮收尾开关与工具禁用、`tests/test_evals.py` 覆盖任务级压缩设置与 `compactions` 计数、`tests/test_compaction.py` 覆盖 mid-loop 压缩、转写式摘要请求、请求原文固定/重放与 `safe_split_index` 并行工具结果边界，`tests/test_sandbox.py`、`tests/test_context_recovery.py`、`tests/test_observability.py`、`tests/test_event_contract.py` 分别钉住沙箱后端参数与回收、锚定核算与溢出恢复、计时/定价/缓存亲和、事件与消息线格式契约。`mypy` 严格检查 `src` 与 `tests`，覆盖率门槛为 90%；CI 在 Ubuntu / Windows / macOS 上用 Python 3.12 跑完整门禁，并在三平台用 Python 3.13 跑 lint / format / mypy / pytest。

可选安装 pre-commit（提交时运行 ruff/mypy，推送前运行 pytest）：

```bash
uv tool install pre-commit
pre-commit install
pre-commit install --hook-type pre-push
```

安全扫描（CI 的 `Security` workflow 同样会运行）：

```bash
uvx bandit -q -r src
uv export --frozen --no-dev --no-hashes -o requirements-audit.txt
uvx pip-audit -r requirements-audit.txt
uvx --from actionlint-py actionlint .github/workflows/*.yml
```

协作约定见 [CONTRIBUTING.md](CONTRIBUTING.md)，安全报告见 [SECURITY.md](SECURITY.md)，版本变更见 [CHANGELOG.md](CHANGELOG.md)。

## 发布

仓库地址：<https://github.com/li202412/mini-agent>。`0.11.0`（压缩进度守卫、上一版摘要合并与 8k 窗口复测）已随 tag `v0.11.0` 发布；`0.12.0`（Anthropic 原生 Messages Provider）已随 tag `v0.12.0` 发布，PyPI 仍待 trusted publisher 配置。后续发布手动步骤：

1. 同步版本号：`pyproject.toml` 的 `project.version`、`src/mini_agent/__init__.py` 的 `__version__`，然后运行 `uv lock` 更新锁文件（CI 会校验两者一致）。
2. 更新 `CHANGELOG.md`，提交变更。
3. 在 PyPI 配置 trusted publishing（owner `li202412`、repo `mini-agent`、workflow `publish.yml`、environment `pypi`），并在仓库 Settings → Secrets and variables → Actions → Variables 设置 `PYPI_PUBLISH_ENABLED=true`：未设置时发布 workflow 只构建并把 wheel/sdist 上传到 Release assets、跳过 PyPI 步骤（不再出现失败红叉），设置后才会真正发布。
4. 打 tag 并推送：`git tag v0.12.0 && git push origin v0.12.0`。
5. 在 GitHub 创建对应 tag 的 Release；`publish.yml` 仅由 `release: published` 触发，校验 `pyproject.toml`、`__version__` 与 tag（去掉前缀 `v`）一致后执行 `uv build`，把 `dist/*` 上传到 Release assets，并在 `PYPI_PUBLISH_ENABLED=true` 时通过 PyPI trusted publishing 发布。
6. 发布完成后验证 `uv tool install mini-agent` 与 `mini --version`。

## 路线图

- [x] 三包分层与 AgentHarness / CodingSession
- [x] 重试退避、错误分类、usage 统计
- [x] 系统提示词与 AGENTS.md、glob / grep 工具
- [x] 工具审批 hook、diff 预览、斜杠命令
- [x] 会话树、分叉、标签、压缩条目、v1 迁移
- [x] Skills、提示模板、项目信任
- [x] 子 Agent 工具
- [x] MCP stdio 客户端
- [x] 内置评测与文档
- [x] 并行工具调用与有序结果回填
- [x] REPL 运行期 steering 与 `/cancel`
- [x] `config.toml` 配置体系与 MCP 配置统一
- [x] 评测扩展（7 任务）与基线保存 / 对比
- [x] 真实模型 7 任务评测与 README 实测记录
- [x] Windows shell 兼容（PowerShell 优先、cmd 回退、UTF-8 与退出码）
- [x] 命令策略 / 白名单与审计日志
- [x] REPL 多行输入与持久化历史
- [x] 评测扩展至 10 任务与发布准备（LICENSE、元数据、PyPI trusted publishing）
- [x] 0.5.0 质量加固：信任/策略/审计/流式错误边界、工具与压缩健壮性、Provider 客户端复用与超时配置、MCP 诊断与评测校验、会话清理
- [x] 工程治理：CHANGELOG / CONTRIBUTING / SECURITY / Issue 与 PR 模板 / Dependabot / 覆盖率门槛 / wheel smoke
- [x] 0.6.0 健壮性与发布准备：原子写统一、共享脱敏、MCP 输出上限、全文件 NUL 检测、审计多备份、history 字节上限、配置权限警告、`stream_options` 自动降级、子 Agent 会话清理、`mini doctor`、`--config`、E2E 测试、覆盖率 90%、安全扫描 workflow、双语文档、GitHub 公开仓库
- [x] 0.7.0 竞争力加固：`grep` symlink 逃逸修复 + 路径边界回归测试、3 个跨文件难题与评测集元测试（种子必失败 / 参考解必通过）、deepseek-chat 13 任务基线重跑、Python 3.13 矩阵、可复现终端演示、README 首屏重做
- [x] 0.7.0 已合并进 main：symlink 边界加固、评测难题与元测试、Python 3.13、README 重做
- [x] 0.8.0 借鉴 tau：Docker 沙箱执行后端、Provider usage 锚定的上下文核算与溢出自愈、TTFT/TPS/成本可观测、`prompt_cache_key` 会话亲和、错误归因、根 `AGENTS.md` 与事件契约测试
- [x] 0.8.0 已发布（tag v0.8.0 + GitHub Release；PyPI 待 trusted publisher 配置）
- [x] 评测升级为决策证据：15 任务、评测改走 `CodingSession`、消融/重复性 runner 与真实消融基线（reasoner 2.9× 成本且 80% 通过率）、手动 `Real-model evals` workflow
- [x] 让压缩/并行工具消融可测：内核 `before_turn` 钩子 + mid-loop 压缩、并行工具任务与专项消融（并行 4.29s vs 串行 7.89s）、修复 `safe_split_index` 并行结果拆分 bug
- [x] 0.9.0 已发布（tag v0.9.0 + GitHub Release；PyPI 待 trusted publisher 配置）：Docker 真机验证、评测走 `CodingSession`、消融 runner、mid-loop 压缩钩子、并行工具可测、`safe_split_index` 修复
- [x] 最后一轮收尾（final-turn wrap-up）：内核 `wrap_up_final_turn` 选项 + 3 轮预算压力消融（6/16 vs 4/16，消除全部 `max_turns` 失败），规格见 `docs/specs/0001-final-turn-wrap-up.md`（已随 0.10.0 发布）
- [x] 0.10.0 已发布：最后一轮收尾、长会话 mid-loop 压缩任务与任务级压缩设置、`compactions` 指标
- [x] 0.10.1 已发布：压缩消息固定保留当前用户请求原文 + 继续执行指令、摘要请求改为单条转写消息（修复压缩后提前收尾/格式漂移与 DSML 摘要污染），长会话任务 5/5 通过，规格见 `docs/specs/0003-preserve-request-across-compaction.md`
- [x] 0.11.0 已发布：压缩进度守卫（跳过仅剩摘要/回收过小的切分，把更多真实交换折进摘要）+ 上一版摘要合并精简 + 8k 窗口复测；长会话 4k 5/5、8.0 次压缩/run（tokens −55%、成本 −46%，耗时 1.9×），8k 3.2 次压缩/run（耗时 1.23×），规格见 `docs/specs/0004-compaction-progress-and-window.md`
- [x] 0.12.0 已发布：Anthropic 原生 Messages Provider（`mini_ai/anthropic.py`、`--provider anthropic` / `MINI_PROVIDER` / `provider = "anthropic"`、工具块与 thinking 流解析、529 重试与溢出分类），DeepSeek Anthropic 兼容端点真机 17/17，规格见 `docs/specs/0005-anthropic-provider.md`
- [ ] Issue 驱动演进（见 GitHub Issues #18–#27）：#18 摘要长度预算、#19 精确 token 估算、#20 Anthropic `cache_control` 缓存、#21 thinking 块回传、#22 SWE-bench Lite 真实评测、#23 会话锁/导出、#24 MCP Streamable HTTP、#25 文件工具沙箱边界、#26 流中断语义、#27 缓存定价
- [ ] TUI / JSONL RPC / 插件系统（明确非目标，按需再评估）

## 目录结构

```
mini-agent/
├── src/
│   ├── mini_agent/            # 零外部依赖内核
│   │   ├── cancel.py          # 取消令牌
│   │   ├── events.py          # Agent 事件（含子 Agent 事件）
│   │   ├── harness.py         # AgentHarness：消息/队列/取消/订阅/修复
│   │   ├── loop.py            # run_agent_loop：纯内核循环 + 工具事件转发
│   │   ├── messages.py        # 消息模型与线格式
│   │   ├── provider.py        # Provider 协议与 ProviderError 基类
│   │   ├── provider_events.py # Provider 流式事件
│   │   ├── tool_history.py    # tool_call / tool_result 配对修复
│   │   ├── tools.py           # ToolContext / ToolRegistry / AgentTool
│   │   ├── usage.py           # Usage
│   │   └── session/           # 会话树：entries / tree / memory / jsonl / storage
│   ├── mini_ai/               # 模型接入层
│   │   ├── errors.py          # ProviderError（status / retryable / retry_after）
│   │   ├── env.py             # 环境变量读取
│   │   ├── http.py            # httpx 客户端封装
│   │   ├── redact.py          # 共享脱敏规则（错误与审计复用）
│   │   ├── retry.py           # 重试策略与可取消退避
│   │   ├── stream.py          # SSE 流解析
│   │   ├── openai_compatible.py  # OpenAI 兼容客户端（stream_options 降级、prompt_cache_key、溢出分类）
│   │   ├── anthropic.py       # Anthropic Messages 原生客户端（tool_use/tool_result、SSE、529/溢出分类）
│   │   ├── pricing.py         # 模型参考单价/上下文窗口与成本计算
│   │   └── fake.py            # FakeProvider
│   └── mini_coding/           # 编码应用层
│       ├── approvals.py       # 审批策略 / 预览 / before_tool_call
│       ├── cli.py             # 入口、REPL、eval / sessions / doctor 子命令
│       ├── commands.py        # 斜杠命令注册表
│       ├── config.py          # Settings 与优先级解析
│       ├── config_file.py     # config.toml 加载与校验
│       ├── context_window.py  # token 估算与压缩
│       ├── history.py         # REPL 历史持久化与 readline 同步
│       ├── mcp.py             # MCP stdio 客户端与工具适配
│       ├── paths.py           # 会话/子 Agent/用户目录
│       ├── policy.py          # 命令策略匹配与审计日志
│       ├── render.py          # rich 渲染
│       ├── resources.py       # Skills / 提示模板
│       ├── sandbox.py         # 本地/Docker 执行后端、ShellSpec、超时与容器回收
│       ├── session.py         # CodingSession 装配（压缩、溢出恢复、会话缓存键）
│       ├── subagent.py        # 子 Agent 工具
│       ├── system_prompt.py   # 系统提示词拼装
│       ├── tools.py           # 内置编码工具
│       ├── trust.py           # 项目信任存储
│       └── evals/             # 评测：models / loader / runner / ablation / 17 个内置任务（10 核心 + 7 行为难题）
├── tests/                     # 550 个 pytest 用例（含真实 CLI 子进程 E2E）
│   ├── conftest.py            # autouse 隔离 MINI_HOME，避免污染本机配置
│   ├── test_doctor.py         # mini doctor 各状态与 --json
│   ├── test_e2e.py            # 子进程 + 本地 mock SSE Server（OpenAI 与 Anthropic 工具循环）
│   ├── test_anthropic.py      # Anthropic Provider 离线 MockTransport 测试与配置装配
│   ├── test_path_safety.py    # 路径边界回归：symlink 逃逸 / 工作区外条目过滤
│   ├── test_eval_quality.py   # 评测集元测试：种子必失败、参考解必通过
│   ├── test_ablation.py       # 消融编排、方差统计、渲染/JSON 与 EvalOptions
│   ├── test_sandbox.py        # Docker 沙箱参数/超时/取消回收、配置与 doctor
│   ├── test_context_recovery.py  # 锚定上下文核算、溢出压缩重试、会话缓存键
│   ├── test_observability.py  # 计时、定价、缓存亲和、Provider 错误归因
│   ├── test_event_contract.py # 事件与消息线格式契约
│   └── test_docker_integration.py # 可选真实 Docker 集成测试（MINI_TEST_DOCKER=1）
├── scripts/
│   ├── render_demo.py         # 真实 CLI + 本地 mock 模型，生成 docs/demo.svg
│   └── run_ablation.py        # 多配置变体 + 重复次数的真实模型消融
├── docs/
│   ├── design.md              # 设计说明与取舍（含核心决策速查）
│   ├── demo.svg               # README 终端演示（可复现）
│   ├── eval-baseline-deepseek-chat.json  # deepseek-chat 17 任务基线（17/17，含 cost_usd 与 compactions）
│   ├── eval-anthropic-deepseek-chat.json # Anthropic Messages 协议 17 任务实测（17/17）
│   ├── ablation-deepseek-chat.json       # 5 变体消融与重复性结果（16 任务，收尾前）
│   ├── ablation-parallel-deepseek.json   # 并行 vs 串行工具专项消融
│   ├── ablation-wrap-up-deepseek.json    # 收尾机制消融（正常预算）
│   ├── ablation-wrapup-stress-deepseek.json # 收尾机制消融（max_turns=3 压力）
│   ├── ablation-long-session-deepseek.json # 长会话 mid-loop 压缩消融（baseline vs no-compaction）
│   ├── specs/0001-final-turn-wrap-up.md  # 收尾机制规格（问题→方案→验证）
│   ├── specs/0002-long-session-mid-loop-compaction.md # 长会话压缩任务规格与结果
│   ├── specs/0003-preserve-request-across-compaction.md # 压缩保留请求原文/转写摘要规格与复测
│   ├── specs/0004-compaction-progress-and-window.md # 压缩进度守卫与 8k 窗口复测规格
│   └── specs/0005-anthropic-provider.md # Anthropic 原生 Messages Provider 规格与协议对比
├── .github/
│   ├── CODEOWNERS
│   ├── ISSUE_TEMPLATE/        # bug_report.yml / feature_request.yml
│   ├── PULL_REQUEST_TEMPLATE.md
│   ├── dependabot.yml         # uv 与 github-actions 每周更新
│   └── workflows/
│       ├── ci.yml             # test（3 OS × Python 3.12，完整门禁 + 覆盖率 + wheel smoke）+ test-py313（3 OS × Python 3.13）+ workflow-lint
│       ├── eval-real.yml      # 手动触发：真实模型 eval / ablation（DEEPSEEK_API_KEY secret，缺失则跳过）
│       ├── security.yml       # bandit / pip-audit / gitleaks（push、PR、每周、手动）
│       └── publish.yml        # release 时校验 tag + pyproject + __version__ 并发布到 PyPI
├── .pre-commit-config.yaml
├── CHANGELOG.md
├── CODE_OF_CONDUCT.md
├── AGENTS.md                  # 给编码 Agent 的项目说明（边界/门禁/文档预期）
├── CONTRIBUTING.md
├── SECURITY.md
├── Makefile                   # sync / fmt / lint / typecheck / test / cov / build / gate
├── .editorconfig
├── LICENSE                    # MIT
├── pyproject.toml
├── README.en.md               # English README
└── README.md
```
