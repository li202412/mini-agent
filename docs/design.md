# 设计说明

这份文档记录 mini-agent 0.2.0 的目标、模块边界和关键取舍，方便在面试或 code review 时讲清楚“为什么这么做”。

## 目标与非目标

**目标**

- 用三个分层清晰的包实现一个能实际干活的 Coding Agent：零依赖内核 + 模型接入层 + 编码应用层
- 每个模块只做一件事，依赖方向由 AST 测试守护，方便单测与替换
- 流式输出、工具调用、取消、审批、会话树、压缩、子 Agent、MCP、评测这些“生产可用”的边界都要有

**非目标**

- TUI、JSONL RPC、插件市场、OAuth、本地推理、图片输入
- 完整沙箱（审批与路径校验不是安全隔离，真正的隔离靠容器/OS 权限）
- 多 Provider 适配（只做 OpenAI 兼容协议，覆盖大多数模型服务）

## 分层与依赖方向

```
mini_coding  ──▶  mini_ai  ──▶  mini_agent
（应用层）       （模型接入）     （纯内核，仅标准库）
```

| 包 | 内容 |
| --- | --- |
| `mini_agent` | `messages`、`events`、`provider`（协议）、`provider_events`、`tools`（协议/注册表）、`tool_history`、`usage`、`cancel`、`loop`、`harness`、`session`（entries/tree/memory/jsonl/storage） |
| `mini_ai` | `errors`、`env`、`http`、`retry`、`stream`、`openai_compatible`、`fake` |
| `mini_coding` | `config`、`paths`、`session`（CodingSession）、`system_prompt`、`tools`、`approvals`、`context_window`、`resources`、`trust`、`subagent`、`mcp`、`commands`、`render`、`cli`、`evals` |

`tests/test_architecture.py` 用 AST 断言：`mini_agent` 只 import 标准库；`mini_ai` 不 import `rich`/`mini_coding`；`mini_agent` 不 import `rich`/`httpx`/`mini_ai`/`mini_coding`。

## 核心对象与调用链

```
CLI/REPL
  └─ CodingSession.prompt(text)               # 装配层：压缩、转发 usage、持久化、修复
       └─ AgentHarness.prompt(text)           # 状态层：消息列表、取消令牌、订阅者、steering/follow_up
            └─ run_agent_loop(...)            # 内核层：流式请求 → 工具调用 → 事件
                 ├─ Provider.stream(...)      # 模型接入：SSE → ProviderEvent
                 └─ ToolRegistry / AgentTool  # 工具：ToolContext(workspace, cancel, emit)
```

- **`run_agent_loop` 保持纯粹**：不感知压缩、审批、会话文件、工作区策略；这些都在 Harness / CodingSession / 工具层通过回调与 hook 注入（`before_tool_call`、`on_message`、`get_steering_messages`、`get_follow_up_messages`）
- **`AgentHarness` 是唯一状态持有者**：消息列表、steering/follow_up 队列、取消令牌、事件监听器、运行中互斥都在 Harness；`prompt()` 是异步生成器，取消后的历史修复在 `finally` 中完成
- **`CodingSession` 是唯一装配点**：provider、工具、审批 hook、会话存储、系统提示词、压缩、Skills/提示模板、子 Agent、MCP 生命周期都在这里组装；`cli.py` 只做参数解析、REPL 输入、命令分发和渲染
- **单事件循环**：整个进程一个 `asyncio.run`；REPL 输入用 `asyncio.to_thread`；MCP 子进程与子 Agent 共享同一 loop，`CodingSession.aclose()` 统一关闭

## 关键取舍

### 1. Provider 错误分层与重试

`mini_agent.provider.ProviderError(RuntimeError)` 是内核认识的基类；`mini_ai.errors.ProviderError` 继承它并附带 `status`、`retryable`、`retry_after`。循环只捕获基类并转成 `AgentError` + `stop_reason="error"`，不需要知道 httpx 或 HTTP 状态码。

重试在 `mini_ai.retry` 里按 `retryable` 与 `Retry-After` 做可取消的指数退避：每次等待与 `cancel.wait()` 竞速，取消立即返回。usage 由 `ProviderDone.usage` 携带，Harness/CodingSession 逐轮累计，压缩请求的 usage 合并进同一轮。

### 2. 流式事件分两层

Provider 层事件：`TextDelta`、`ThinkingDelta`、`ToolCallReady`、`ProviderDone`。
Agent 层事件：`AssistantMessageDone`、`ToolStarted`、`ToolFinished`、`TurnFinished`、`CompactionStarted/Finished`、`SubagentStarted/Finished`、`AgentError`、`AgentFinished`。

原因：Provider 只表达“模型吐了什么”，而“工具开始/结束、轮次结束、停止原因”是循环的概念。两层分开后，换 Provider 不影响前端。工具调用参数在 Provider 内按 `index` 累积，结束时一次性产出完整 `ToolCallReady`。

### 3. 工具事件转发

`agent` / MCP 这类“工具内部还会产出 Agent 事件”的工具需要把子事件实时送给渲染器。`ToolContext` 增加可选 `emit` 回调，内核 `_execute_tool` 改成异步生成器：工具在独立 task 里运行，事件写入 `asyncio.Queue`，循环在等待工具完成或取消的同时持续 drain 队列并 yield 事件，最后只 yield 唯一 `ToolResultMessage`。取消与异常语义保持不变。

### 4. 取消用“取消令牌 + 竞速”

- Provider 在每个 SSE chunk 之间检查 `cancel.cancelled`，提前关闭流
- 工具执行用 `asyncio.wait({tool_task, cancel_wait}, FIRST_COMPLETED)` 竞速：取消先到就 cancel 工具任务，并把结果记为 `Cancelled by user.`
- `bash` 工具在取消时 kill 子进程，避免留下僵尸进程
- 循环在取消后为未执行的工具调用补 `Cancelled before execution.` 结果，保证历史合法

### 5. 会话树 v2 与迁移

- 所有 entry 都有 `id/parent_id/kind/ts/payload`；`kind ∈ message / compaction / label / leaf / model_change`
- 重放规则：`message` 追加消息；`compaction` 变为 `[摘要消息] + 末尾 kept_count 条消息`；`label/leaf/model_change` 不产生消息
- `leaf` 条目表示“切换活动节点”（parent=目标节点），因此“当前 leaf = 文件最后一条”恒成立；`/fork` 只追加条目，不改写历史
- 压缩追加 `compaction` 条目而非改写文件，分叉后各自压缩互不影响
- v1 文件加载时在内存按顺序建链并原子重写为 v2；加载容忍最后一行截断，中间损坏报错
- `repair_tool_history` 在加载与中断后修复悬空 tool_call / 孤儿结果

### 6. 压缩放在应用层

token 估算、阈值、摘要提示词、`compact_history` 在 `mini_coding/context_window.py`，由 `CodingSession.prompt()` 请求前触发与 `/compact` 手动触发；内核 `session/memory.py` 只认识“compaction 条目如何重放”。估算不引入 tokenizer：ASCII 按 4 字符/token、非 ASCII 按 1 字符/token，加固定开销与工具 schema 长度，目的是稳定的预算信号而不是精确计费。

### 7. 审批走 hook 而非循环内策略

`classify(tool_name, mode, auto_allow)` 返回 `allow/ask/deny`；`make_approver` 负责终端交互（`a/always` 本进程放行，非交互默认拒绝并提示 `--yolo`）；`make_before_tool_call` 把 approver 适配成内核 `BeforeToolCall` hook。`build_preview` 为 `bash` 生成 `$ cmd`、为 `write/edit` 生成截断 60 行的 unified diff、为 `mcp__*` 生成 JSON 参数。

### 8. 系统提示词与资源信任边界

`build_system_prompt` 确定性拼装：base → Workspace/Platform → 工具约定 → AGENTS.md → Available skills → extra，空段落跳过。

用户级资源（`~/.mini-agent/AGENTS.md`、`skills/`、`prompts/`、`mcp.json`）始终加载；项目级资源（`<workspace>/AGENTS.md`、`skills/`、`prompts/`、`.mcp.json`）只有工作区在 `trust.json` 中才加载。交互式启动发现项目资源且未信任时询问一次；非交互默认忽略并提示。trust 只是读取提示词/配置的授权，不是沙箱。

### 9. 子 Agent 隔离与授权边界

`SubagentTool` 是普通工具（名 `agent`），内部为子任务创建独立 `AgentHarness`、独立工具集、独立会话文件（`sessions/subagents/*.jsonl`）：

- `explore` 只有 `read/glob/grep`；`general` 有完整工具，并在 `depth < MAX_SUBAGENT_DEPTH`（2）时带上 `agent` 自身
- 子任务最多 8 轮（`SUBAGENT_MAX_TURNS`），不继承父消息，只把最后一条助手消息作为摘要返回
- 父级审批 `agent` 调用即视为授权整个子任务，子工具共享同一 `before_tool_call` hook 但 `explore` 本身只读；父取消通过 task 取消传播到子流，`finally` 里 `aclose` 修复子会话
- 子 Agent 事件（`SubagentStarted/Finished`）通过 `ToolContext.emit` 实时转发给父渲染器

### 10. MCP 只做 stdio 子集

不引入官方 SDK，用标准库 `asyncio.create_subprocess_exec` + 行分隔 JSON-RPC 2.0 实现最小可用子集：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`。客户端用递增 id 与 `pending` future 关联响应，忽略无 id 通知；超时、进程退出、协议错误都转成 `McpError`。工具命名为 `mcp__<server>__<tool>`，渲染器缩短为 `mcp:server:tool`。单个 Server 启动失败只记录 warning 并跳过；关闭统一 `terminate` → 超时 `kill`（Windows 兼容）。

### 11. 评测设计

- 任务用 TOML 描述：`[task]`（id/prompt/max_turns）、`[files]`（seed 文件）、`[[checks]]`（`file_exists` / `file_contains` / `file_not_contains` / `command_succeeds`）
- `run_task` 为每个任务创建独立临时工作区，写 seed 文件，用 `AgentHarness` + 默认编码工具 + `auto` 审批运行，统计 turns、usage、耗时、stop_reason，再执行检查项
- `command_succeeds` 把开头的 `python` 替换为当前解释器（`sys.executable`），避免评测环境找不到 venv 的 python
- 报告：rich 表格 + 汇总行；`--json` 输出稳定结构；退出码 0/1/2

### 12. 零新依赖与手写序列化

运行时依赖只有 `httpx` + `rich`。`tomllib`、`asyncio`、`json`、`difflib`、`re` 均来自标准库。消息与会话 entry 用普通 dataclass + 手写 `to_dict/from_dict`，配合 `mypy --strict` 保证字段类型。

## 错误处理约定

- 工具业务错误（文件不存在、替换不唯一、命令非零退出、超时、MCP 错误）作为 `AgentToolResult(is_error=True)` 回传给模型
- 工具意外异常由循环兜底转成错误结果，不打断整轮对话
- Provider 网络/协议错误抛 `ProviderError`，循环转成 `AgentError` 并以 `stop_reason="error"` 结束
- 配置缺失、会话文件损坏、eval 任务目录缺失在 CLI 层转成友好提示并返回退出码 2

## 后续可以怎么演进

1. **交互增强**：更完整的 steering / follow_up 终端输入（内核与 Harness 已支持队列，REPL 受单输入源限制）
2. **并行工具调用**：同一轮多个 tool_call 无依赖时并发执行，注意取消与结果顺序
3. **评测扩展**：对比模型 / 提示词 / 压缩策略的批量结果导出
4. **MCP 扩展**：resources / prompts 能力与更细的超时控制
