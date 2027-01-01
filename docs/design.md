# 设计说明

这份文档记录 minicoding 0.12.0 的目标、模块边界和关键取舍，方便在面试或 code review 时讲清楚“为什么这么做”。

## 核心决策速查（讲解顺序）

| # | 决策 | 一句话结论 | 对应章节 | 可展示的证据 |
| --- | --- | --- | --- | --- |
| 1 | 三层包单向依赖 | 内核只依赖标准库，换 Provider / 前端不动内核 | 分层与依赖方向 | `tests/test_architecture.py` |
| 2 | 流式事件分两层 | Provider 事件只表达模型吐了什么，Agent 事件表达循环状态 | 关键取舍 2 | `mini_agent/events.py`、`provider_events.py` |
| 3 | 并行工具调度三步走 | 审批串行 → 工具并发 → 结果按原序回填；取消靠 `FIRST_COMPLETED` 竞速 | 关键取舍 3、4、13 | `tests/test_loop.py` |
| 4 | append-only 会话树 | `id/parent_id` + 重放规则，分叉与压缩都只追加条目 | 关键取舍 5 | `tests/test_session_tree.py` |
| 5 | 审批走 hook、安全分层 | 审批 / 命令策略 / 项目信任 / 脱敏 / 审计各管一层，并承认不是沙箱 | 关键取舍 7、8、17 | `tests/test_approvals.py`、`test_policy.py`、`test_path_safety.py` |
| 6 | 评测集可自证 | 种子必失败、参考解必通过、离线可复现，真实模型基线如实记录波动 | 关键取舍 11、23 | `tests/test_eval_quality.py`、`docs/results/eval-baseline-deepseek-chat.json` |
| 10 | 评测即决策证据 | 评测走 `CodingSession`、支持配置变体×重复次数，用均值±方差和成本做结论 | 关键取舍 25 | `scripts/run_ablation.py`、`docs/results/ablation-deepseek-chat.json`、`docs/results/ablation-parallel-deepseek.json`、`tests/test_ablation.py` |
| 11 | 最后一轮收尾 | 最后一轮隐藏工具+收尾提示，把「改对了但收不了尾」变成正常完成；预算压力下 6/16 vs 4/16 | 关键取舍 27 | `docs/specs/0001-final-turn-wrap-up.md`、`docs/results/ablation-wrapup-stress-deepseek.json`、`tests/test_loop.py` |
| 12 | 长会话压缩可测 | 任务级 `context_limit`/阈值设置 + 长会话任务；修复后 5/5 通过（0.10.0 为 2/3）；后续由关键取舍 30 把 4k 压缩降到 8.0 次/run | 关键取舍 28、29、30 | `docs/specs/0002-long-session-mid-loop-compaction.md`、`docs/specs/0003-preserve-request-across-compaction.md`、`docs/results/ablation-long-session-deepseek.json`、`tests/test_eval_quality.py` |
| 13 | 压缩不丢任务约束 | 摘要请求改单条转写消息、压缩消息固定请求原文 + 继续执行指令；5/5 通过，成本 −22%/tokens −39%（0.10.1 时小窗压缩 16 次/run） | 关键取舍 29 | `docs/specs/0003-preserve-request-across-compaction.md`、`tests/test_compaction.py` |
| 14 | 压缩只做有进展的压缩 | `plan_compaction` 跳过仅剩摘要或回收 < keep/8 的切分，把更多真实交换折进摘要；4k 压缩 16.2→8.0 次/run（tokens −55%/成本 −46%），8k 3.2 次/run（耗时 1.23×） | 关键取舍 30 | `docs/specs/0004-compaction-progress-and-window.md`、`docs/results/ablation-long-session-deepseek.json`、`tests/test_compaction.py` |
| 15 | 原生 Anthropic Provider | 在 `mini_ai` 实现 Messages API 流式客户端（不动内核协议）：`tool_use`/`tool_result` 块、严格交替合并、`partial_json` 累积、缓存 token 计入输入锚定；同模型真机 17/17 | 关键取舍 31 | `docs/specs/0005-anthropic-provider.md`、`src/mini_ai/anthropic.py`、`tests/test_anthropic.py`、`docs/results/eval-anthropic-deepseek-chat.json` |
| 7 | 执行沙箱后端 | `bash` 抽象成 `ExecBackend`：本地 shell 或一次性 Docker 容器（断网、限额、超时 kill）；默认 local，明确不是完整安全边界 | 关键取舍 24 | `tests/test_sandbox.py`、`src/mini_coding/sandbox.py` |
| 8 | 锚定核算与溢出自愈 | 用 Provider 上报 usage 锚定上下文、只估算增量；context overflow 强制压缩一次并 `continue_loop()` 重试 | 关键取舍 24 | `tests/test_context_recovery.py` |
| 9 | 可观测与缓存亲和 | TTFT/总耗时随会话持久化、成本按 `[pricing]` 计算、`prompt_cache_key` 绑定会话 id | 关键取舍 24 | `tests/test_observability.py`、`tests/test_event_contract.py` |

## 目标与非目标

**目标**

- 用三个分层清晰的包实现一个能实际干活的 Coding Agent：零依赖内核 + 模型接入层 + 编码应用层
- 每个模块只做一件事，依赖方向由 AST 测试守护，方便单测与替换
- 流式输出、工具调用、取消、审批、会话树、压缩、子 Agent、MCP、评测这些“生产可用”的边界都要有

**非目标**

- TUI、JSONL RPC、插件市场、OAuth、本地推理、图片输入
- 完整沙箱（审批与路径校验不是安全隔离，真正的隔离靠容器/OS 权限）
- 多 Provider 适配（原生支持 OpenAI Chat Completions 与 Anthropic Messages，其余模型服务复用 OpenAI 兼容协议）

## 分层与依赖方向

```
mini_coding  ──▶  mini_ai  ──▶  mini_agent
（应用层）       （模型接入）     （纯内核，仅标准库）
```

| 包 | 内容 |
| --- | --- |
| `mini_agent` | `messages`、`events`、`provider`（协议）、`provider_events`、`tools`（协议/注册表）、`tool_history`、`usage`、`cancel`、`loop`、`harness`、`session`（entries/tree/memory/jsonl/storage） |
| `mini_ai` | `errors`、`env`、`http`、`redact`、`retry`、`stream`、`openai_compatible`、`fake` |
| `mini_coding` | `config`、`config_file`、`paths`、`session`（CodingSession）、`system_prompt`、`tools`、`approvals`、`policy`、`history`、`context_window`、`resources`、`trust`、`subagent`、`mcp`、`commands`、`render`、`cli`、`evals` |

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
- **单事件循环**：整个进程一个 `asyncio.run`；REPL 输入由 `_LineReader` 用 daemon 线程 + future 读取，运行中的读取可复用于 steering / cancel；MCP 子进程与子 Agent 共享同一 loop，`CodingSession.aclose()` 统一关闭

## 关键取舍

### 1. Provider 错误分层与重试

`mini_agent.provider.ProviderError(RuntimeError)` 是内核认识的基类；`mini_ai.errors.ProviderError` 继承它并附带 `status`、`retryable`、`retry_after`。循环只捕获基类并转成 `AgentError` + `stop_reason="error"`，不需要知道 httpx 或 HTTP 状态码。

重试在 `mini_ai.retry` 里按 `retryable` 与 `Retry-After` 做可取消的指数退避：每次等待与 `cancel.wait()` 竞速，取消立即返回。usage 由 `ProviderDone.usage` 携带，Harness/CodingSession 逐轮累计，压缩请求的 usage 合并进同一轮。

### 2. 流式事件分两层

Provider 层事件：`TextDelta`、`ThinkingDelta`、`ToolCallReady`、`ProviderDone`。
Agent 层事件：`AssistantMessageDone`、`ToolStarted`、`ToolFinished`、`TurnFinished`、`CompactionStarted/Finished`、`SubagentStarted/Finished`、`AgentError`、`AgentFinished`。

原因：Provider 只表达“模型吐了什么”，而“工具开始/结束、轮次结束、停止原因”是循环的概念。两层分开后，换 Provider 不影响前端。工具调用参数在 Provider 内按 `index` 累积，结束时一次性产出完整 `ToolCallReady`。

### 3. 工具事件转发与并行调度

`agent` / MCP 这类“工具内部还会产出 Agent 事件”的工具需要把子事件实时送给渲染器。`ToolContext` 增加可选 `emit` 回调，内核 `_execute_tools` 用一个共享的 `asyncio.Queue` 收集所有工具内部事件，在等待工具任务完成或取消的同时持续 drain 队列并 yield 事件。

调度拆成三步：

1. **串行准备**：按 `tool_calls` 原始顺序遍历，逐条 `yield ToolStarted` 并 `await before_tool_call`（审批弹窗不会并发）；未知工具、审批拒绝、取消前已跳过的调用直接在原位置生成 `ToolResultMessage`
2. **并发执行**：`parallel_tool_calls=True` 时为每个可运行调用创建共享 `queue` 的 `_run_tool` task；`False` 时逐个 await 同一个 `_run_tool`。`_run_tool` 用 `asyncio.wait({tool_task, cancel_wait}, FIRST_COMPLETED)` 竞速，异常转成 `Tool error: ...`，取消先到则 cancel 工具任务并返回 `Cancelled by user.`
3. **有序回填**：所有工具结束后按原始调用顺序 `yield ToolResultMessage`，循环据此按序 `record` 并产出 `ToolFinished`，消息历史与事件顺序稳定；工具内部事件仍实时交错转发

取消语义：未开始（含取消后标记跳过）的调用得到 `Cancelled before execution.`，已启动的得到 `Cancelled by user.`，`repair_tool_history` 校验历史始终合法。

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

`build_system_prompt` 确定性拼装：base → Workspace/Platform/Shell → 工具约定 → AGENTS.md → Available skills → extra，空段落跳过。`Shell` 行来自 `tools.resolve_shell()`，Windows PowerShell 下额外注入语法提示（用 `;` 代替 `&&`）。

用户级资源（`~/.minicoding/AGENTS.md`、`skills/`、`prompts/`、`mcp.json`、`config.toml`）始终加载；项目级资源（`<workspace>/AGENTS.md`、`skills/`、`prompts/`、`.mcp.json`）只有工作区在 `trust.json` 中才加载。交互式启动发现项目资源且未信任时询问一次；非交互默认忽略并提示。trust 只是读取提示词/配置的授权，不是沙箱。

### 9. 子 Agent 隔离与授权边界

`SubagentTool` 是普通工具（名 `agent`），内部为子任务创建独立 `AgentHarness`、独立工具集、独立会话文件（`sessions/subagents/*.jsonl`）：

- `explore` 只有 `read/glob/grep`；`general` 有完整工具，并在 `depth < MAX_SUBAGENT_DEPTH`（2）时带上 `agent` 自身
- 子任务最多 8 轮（`SUBAGENT_MAX_TURNS`），不继承父消息，只把最后一条助手消息作为摘要返回
- 父级审批 `agent` 调用即视为授权整个子任务，子工具共享同一 `before_tool_call` hook 但 `explore` 本身只读；父取消通过 task 取消传播到子流，`finally` 里 `aclose` 修复子会话
- 子 Agent 事件（`SubagentStarted/Finished`）通过 `ToolContext.emit` 实时转发给父渲染器

### 10. MCP 只做 stdio 子集

不引入官方 SDK，用标准库 `asyncio.create_subprocess_exec` + 行分隔 JSON-RPC 2.0 实现最小可用子集：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`。客户端用递增 id 与 `pending` future 关联响应，忽略无 id 通知；超时、进程退出、协议错误都转成 `McpError`。工具命名为 `mcp__<server>__<tool>`，渲染器缩短为 `mcp:server:tool`。单个 Server 启动失败只记录 warning 并跳过；关闭统一 `terminate` → 超时 `kill`（Windows 兼容）。

配置来源统一为三处合并（同名后者覆盖）：`~/.minicoding/mcp.json` → `~/.minicoding/config.toml` 的 `[mcp_servers.<name>]` → 信任后的 `<workspace>/.mcp.json`。`McpServerConfig.timeout_seconds` 默认 30 秒，`McpClient` 用它作为单次 JSON-RPC 请求超时。

### 11. 评测设计

- 任务用 TOML 描述：`[task]`（id/prompt/max_turns）、`[files]`（seed 文件）、`[[checks]]`（`file_exists` / `file_contains` / `file_not_contains` / `command_succeeds`）
- `run_task` 为每个任务创建独立临时工作区，写 seed 文件，用 `AgentHarness` + 默认编码工具 + `auto` 审批运行，统计 turns、usage、耗时、stop_reason，再执行检查项
- `command_succeeds` 把开头的 `python` 替换为当前解释器（`sys.executable`），避免评测环境找不到 venv 的 python
- 内置任务 13 个：修 off-by-one、创建配置、跨文件改名、修测试、跨文件新增函数、grep/glob 搜索报告、边界条件修复、删除未使用函数、按测试新建模块、修复跨包导入，以及 0.7.0 新增的 3 个跨文件难题（`fix-cache-expiry` / `add-upper-flag` / `break-import-cycle`，见第 23 节）
- 评测运行关闭审计日志（`audit_log=False`），避免临时工作区的工具调用污染用户 `audit.jsonl`
- 报告：rich 表格 + 汇总行；`--json` 输出稳定结构；退出码 0/1/2
- 基线对比：`--save PATH` 直接写入 `results_to_json` 数组；`load_results` 可逆还原 `EvalResult`（含 `Usage` 与 `CheckResult`），损坏 JSON / 缺字段抛 `ValueError`；`--compare PATH` 输出 `{task_id, change, baseline, current}` 数组（`change ∈ improved / regressed / same / new / missing`，baseline 独有任务追加 `missing`），表格列 `task / baseline / current / Δturns / Δtokens / Δtime / change` 并带汇总行

### 12. 零新依赖与手写序列化

运行时依赖只有 `httpx` + `rich`。`tomllib`、`asyncio`、`json`、`difflib`、`re` 均来自标准库。消息与会话 entry 用普通 dataclass + 手写 `to_dict/from_dict`，配合 `mypy --strict` 保证字段类型。

### 13. 并行工具调用调度

同一轮多个 `tool_call` 的审批与执行分离：审批按原始顺序串行 `await`，全部结束后再启动工具任务，避免交互弹窗并发和“边审批边执行”；工具任务共享一个事件队列，`asyncio.wait` 同时等待任务与队列事件，保证工具内部事件（子 Agent）实时转发；最终 `ToolResultMessage` 按原始调用顺序产出，消息历史与 `ToolFinished` 顺序稳定。`Settings.parallel_tool_calls` / `AgentHarnessConfig.parallel_tool_calls` / `run_agent_loop(parallel_tool_calls=...)` 三层透传，CLI 用 `--no-parallel-tools` 或 `MINI_PARALLEL_TOOLS` 关闭。

### 14. REPL 运行期 steering 与 `/cancel`

- `_stdin_is_interactive()` 封装 `sys.stdin.isatty()`，测试可注入；非 TTY 时 `steering=False`，不启动并发 stdin 读取，保证 CI / 管道 / pytest 行为确定
- `_LineReader` 用 daemon 线程执行 `input(prompt)`，通过 `loop.call_soon_threadsafe` 完成 future；同一时刻最多一个未完成读取，运行中启动的读取在运行结束后自然成为下一次 REPL 输入
- `_run_prompt_interactive` 同时等待事件流与输入行：普通非空行调用 `harness.steer(line)` 并提示 `steer queued`；`/cancel` 调用 `harness.cancel()` 并提示 `cancelling`；EOF 停止监听但不打断当前运行；退出时 `aclose` 流并修复历史
- `follow_up` 仍作为 API 级能力保留在 `AgentHarness`（运行结束后自然追加），未绑定终端按键

### 15. config.toml 配置体系

- `config_file.py` 负责读取与校验 `$MINI_HOME/config.toml`：未知顶层 key、TOML 语法错误、类型错误、数值范围、`approval` 枚举、`mcp_servers.<name>` 的 `command` / `args` / `env` / `timeout_seconds` 都在加载时抛出 `ConfigError`（`config.py` 重导出）
- `load_settings` 解析顺序统一为：显式参数（CLI）> 环境变量 > `config.toml` > 内置默认；`compaction_enabled` / `agents_md_enabled` 改为 `bool | None`，CLI 仅在显式指定 `--no-*` 时传 `False`，否则让配置文件生效
- 测试通过 `tests/conftest.py` 的 autouse fixture 设置临时 `MINI_HOME`，避免本机 `~/.minicoding` 的 `config.toml` / `mcp.json` / 会话 / 信任污染用例

### 16. Windows shell 兼容

- `resolve_shell()` 统一决定 `bash` 工具使用的 shell：Windows 优先 `pwsh`，其次 Windows PowerShell（`-NoLogo -NoProfile -NonInteractive -Command`），都没有时回退 `%COMSPEC% /d /c`；POSIX 固定 `/bin/sh -c`
- PowerShell 脚本包装：开头重置 `$LASTEXITCODE` 并把 `[Console]::OutputEncoding` 设为 UTF-8；结尾根据 `$LASTEXITCODE` / `$?` 还原真实退出码；行首带引号的命令自动加 `&` 调用运算符
- 工具描述与系统提示词都声明当前 shell 与平台，模型据此选择语法（例如 PowerShell 5.1 用 `;` 而不是 `&&`）
- 输出解码优先 UTF-8，失败时回退到系统首选编码，避免中文 Windows 下乱码
- 评测 `command_succeeds` 复用同一套 `resolve_shell()` + `build_shell_command()`，Windows 下与 `bash` 工具行为一致

### 17. 命令策略与审计日志

- `[policy]` 位于 `config.toml`，`deny_commands` / `allow_commands` 是 Python 正则数组，加载时逐个 `re.compile` 校验，非法正则报 `ConfigError`
- 匹配对象是 `bash` 工具的 `command`（`re.search`）；`deny` 在所有审批模式（含 `--yolo`）生效且优先于 `allow`；`allow` 仅在 `ask` 模式免确认，不改变 `readonly` 语义
- 策略与审计都实现在 `make_before_tool_call` 的 hook 里：审批顺序仍为 策略拒绝 → auto 放行 → 白名单放行 → approver；子 Agent 共享同一 hook，因此同样受约束
- `AuditLog` 追加 JSONL 到 `$MINI_HOME/audit.jsonl`，记录 `ts/tool/call_id/decision/reason/arguments/workspace/detail`，会话启用时附带 `session_id`
- 审计参数脱敏与裁剪：`content` / `old_string` / `new_string` 只写 `<N chars>`；其余字符串先匹配 `api_key` / `token` / `secret` / `password` 赋值、`Bearer ...`、`sk-...` 替换为 `***`，再截断到 200 字符
- 日志达到 5 MB 时按 `audit.jsonl.1 → .2 → .3` 依次轮转（`MAX_AUDIT_BACKUPS = 3`），当前文件 `os.replace` 为 `.1`；写入后在支持的系统上 `chmod 0o600`；写失败静默忽略，不阻断工具调用；`audit_log = false` 可关闭
- 审批 `a/always` 的粒度：`bash` 只记住当前命令文本，其他工具记住工具名；避免一次放行 `bash` 等于放行本会话所有命令
- 策略是防误操作的护栏，不是沙箱（`bash` 仍可执行任意未被正则命中的命令）

### 18. REPL 多行输入与历史

- 输入行尾为 `\` 时继续读取下一行（提示符 `... `），去掉续行反斜杠后用换行拼接；续行中留空结束本次输入；续行中 EOF / Ctrl-C 取消整次输入（返回 `None`），不提交已累积的部分文本
- `ReplHistory` 将提交过的非空输入追加到 `$MINI_HOME/history.jsonl`（JSONL 字符串数组，最多 500 条且序列化后不超过 `MAX_HISTORY_BYTES = 256_000` 字节，连续重复去重，至少保留最新 1 条）；`/exit`、`/quit` 不写入历史；写入使用 `atomic_write_text`
- 环境提供 `readline` 时在 REPL 启动时把持久化历史同步进 readline（`clear_history` + `add_history`），从而支持上下键；Windows 标准库没有 `readline`，上下键历史不可用，但 `/history [count]` 仍可查看历史
- 多行输入只作用于 REPL 主提示，不影响运行期 steering / `/cancel` 的并发读取

### 19. 工具与运行时健壮性

- `bash` 输出超过 `MAX_OUTPUT_CHARS` 时保留头尾（各一半）并在中间标注省略字符数，避免只看头部丢失最终错误；超时/取消时 Windows 用 `taskkill /F /T /PID` 清理子进程树，POSIX 用 `start_new_session` + `os.killpg` 清理进程组，最后兜底 `process.kill()`
- `read` 先读前 8KB 快速探测 NUL，并在逐行流式读取时对每一行再次检测 `\x00`（覆盖 8KB 之后的二进制内容）；按行流式迭代而不是整文件读入；`start_line` / `end_line` 在读取前校验（拒绝 `bool`、非整数、越界），输出同时受 `MAX_READ_LINES` 与 `MAX_READ_CHARS` 限制
- `write` 与 `edit` 都通过 `paths.atomic_write_text`（同目录 `mkstemp` + `os.replace`）写入，失败时清理临时文件并保持原文件不变；`cli --save`、eval seed 文件、REPL 历史、会话 header（`mini_agent/session/storage.py` 内的私有标准库实现，避免内核依赖 `mini_coding`）同样使用原子写
- 压缩切分 `safe_split_index` 在最新消息本身超过 `keep_tokens` 时仍保留最新消息并总结更早消息，同时不拆开 assistant(tool_calls) 与其 tool 结果
- `grep` 的 `glob` 参数用 `PurePosixPath.match` 过滤工作区相对路径，`**/` 前缀额外匹配根目录文件
- `finish_reason` 从 Provider 透传到 `AgentFinished.finish_reason`，渲染器对 `length` 打印截断警告；SSE chunk 带 `error` 字段时抛不可重试的 `ProviderError`

### 20. Provider 客户端复用与超时配置

- `OpenAICompatibleProvider` 懒创建并复用单个 `httpx.AsyncClient`，避免每次请求重新建连；`aclose()` 关闭并置空客户端，`CodingSession.aclose()` 与 `mini eval` 退出路径负责调用
- `request_timeout` 配置优先级：`MINI_REQUEST_TIMEOUT` 环境变量 > `config.toml` 的 `request_timeout` > 默认 `120.0`；配置加载时拒绝 `bool` / 非数字 / `<= 0`，`Settings.__post_init__` 再做范围校验

### 21. MCP 诊断、评测校验与会话治理

- `.mcp.json` / `mcp.json` 解析失败、顶层不是对象、缺少 `mcpServers` 时记录 warning（文件路径 + 原因），不再静默忽略；`FileNotFoundError` 仍静默
- `McpClient` 用 `stderr=PIPE` 后台读取最后 20 行，请求超时与 pending 失败信息附带最后 3 行 stderr，便于定位 Server 启动失败
- 评测 loader 在加载阶段拒绝空 `[[checks]]`、重复 `task.id`、`[files]` 中绝对路径或含 `..` 的 seed 文件
- `mini sessions --prune [--keep N]` 分别对 `sessions/*.jsonl` 与 `sessions/subagents/*.jsonl` 各保留最新 N 个（`--keep` 必须搭配 `--prune` 且 `>= 1`）
- 已知限制：MCP 不自动重连、不支持 resources / prompts；会话文件维持单写者假设，不提供跨进程锁

### 22. 0.6.0 健壮性、安全边界与工程治理

- **原子写统一**：`paths.atomic_write_text(path, text)` 是应用层唯一原子写入口（父目录自动创建、`mkstemp` 同目录临时文件、`flush` 后 `os.replace`、异常时清理临时文件后重抛）；`mini_agent` 不能依赖 `mini_coding`，因此在 `session/storage.py` 内保留仅标准库的 `_atomic_write_text`
- **脱敏分层**：`redact_secrets` 下沉到 `mini_ai/redact.py`（规则：`api_key` / `token` / `secret` / `password` 赋值、`Bearer ...`、`sk-...`），`mini_coding.policy` 直接复用；脱敏只作用于错误信息与审计日志（HTTP 错误体、SSE `error` 帧、`request failed`、渲染器 `AgentError`、CLI `error:` 输出），不全局改写模型输出与工具正文，避免破坏代码内容
- **MCP 输出上限**：`McpTool.run` 对渲染后的内容应用 `_truncate_output`（`MAX_MCP_OUTPUT_CHARS = 20_000`，保留头尾各一半并插入 `[N chars truncated]` 标记），`is_error` 原样透传
- **配置权限提示**：POSIX 下加载 `config.toml` 时若 `st_mode & 0o077` 非零，logger 打印 `chmod 600` 警告（不阻断启动）
- **`stream_options` 自动降级**：`OpenAICompatibleProvider.stream` 在 HTTP 400/422 且错误信息包含 `stream_options` 时，去掉该字段重试一次（不消耗重试次数、不产出事件）；其他 400 仍直接抛 `ProviderError`
- **MCP 超时诊断**：超时与 pending 失败消息附带最后几行 stderr；`tests/test_mcp.py` 覆盖超时 stderr 摘要与关闭清理
- **CLI 体验**：主命令与 `mini eval` 支持 `--config PATH`；`mini doctor [--config] [--cwd] [--json]` 检查 python/config/api_key/workspace/trust/state/mcp 七项，`fail` 返回 1，`warn` 返回 0；`--json` 输出 `{"ok": bool, "checks": [...]}`
- **E2E 测试**：`tests/test_e2e.py` 用 `sys.executable -m mini_coding` 启动真实 CLI，配合标准库 `ThreadingHTTPServer` 本地 mock SSE 端点验证单次对话、`--version`、缺失 API key 与 `sessions --prune`
- **覆盖率门槛**：`fail_under = 90`；补充 loader/commands/render/stream/runner/mcp/doctor/--config/E2E 用例后总覆盖率约 94%
- **工程治理**：`CODE_OF_CONDUCT.md`、`.github/CODEOWNERS`、`.pre-commit-config.yaml`、`Makefile`（`make gate`）；`ci.yml` 增加 macOS 矩阵、版本一致性检查（pyproject vs `__version__`）、显式 wheel 路径 smoke、actionlint 工作流校验；`publish.yml` 同时校验 pyproject、`__version__` 与 tag；新增 `security.yml`（bandit、pip-audit、gitleaks）；`pyproject.toml` 增加 `[project.urls]`
- **文档**：新增 `README.en.md` 与中文 README 互链，`SECURITY.md` / `CONTRIBUTING.md` / `CHANGELOG.md` 同步更新，CHANGELOG 回填 0.1.0–0.3.0 摘要

### 23. 0.7.0 路径边界加固与评测集自证

- **symlink 逃逸修复**：`read` / `write` / `edit` 通过 `_resolve()` 解析符号链接后再判 `is_relative_to(root)`，早已覆盖；`glob` 用 `path.resolve().is_relative_to(root)` 过滤；唯独 `grep` 的 `_iter_files` 直接 `os.walk` 产出条目，工作区内指向工作区外的 symlink 文件会被读取。修复方式是在 `_iter_files` 内解析每条候选并丢弃逃逸条目（对 `../` 合成条目同样有效），`tests/test_path_safety.py` 用真实 symlink 回归 + 一个平台无关的 `os.walk` 合成用例守护；Windows 本地无 symlink 权限时真实 symlink 用例自动 skip，CI 的 Linux / macOS 会执行
- **评测集自证有效**：
  - 公开 `check_workspace(workspace, checks)`，`run_task` 与测试共用同一套检查逻辑
  - 参数化元测试：13 个内置任务在种子工作区上都必须至少有一个检查项失败，防止平凡任务虚高通过率
  - 3 个跨文件难题（TTL 边界根因、CLI 新增 flag、解除循环导入）只做行为级检查（测试套件 + CLI 实际输出/退出码），不绑定实现文本；各配一份 `FakeProvider` 脚本化参考解，离线跑通完整循环
  - 真实模型基线重跑：`deepseek-chat` 12/13，唯一失败 `fix-boundary-case` 是「检查全过但 8 轮 max_turns 耗尽」，如实保留在 README 与基线 JSON 中，说明评测同时度量「做对」与「及时收尾」
- **Python 3.13**：CI 在保留 `test (os)` 这三个必需检查名的前提下，新增 `test-py313` job 在 Ubuntu / Windows / macOS 上跑 3.13（仓库 ruleset 要求 `test (ubuntu-latest)` / `test (windows-latest)` / `test (macos-latest)` / `workflow-lint` / `scan` 这几个固定 context，所以不能把 3.13 塞进同一个 matrix 改名）；本地用 uv 隔离环境验证 3.13 下 387 passed, 9 skipped
- **可复现演示**：`scripts/render_demo.py` 启动本地 mock SSE 模型并运行真实 CLI 子进程，把转录文本渲染为 `docs/demo.svg`，不依赖网络与 API Key

### 24. 0.8.0 借鉴 tau 的深化：沙箱、锚定核算、可观测性

- **执行后端抽象**：`BashTool` 不再直接 `create_subprocess_exec`，而是委托 `ExecBackend.run(command, workspace, timeout) -> ExecResult`。`LocalBackend` 保留原平台 shell 语义（平台 shell 包装、进程组/taskkill 清理）；`DockerBackend` 把命令拼成 `docker run --rm --name mini-sandbox-<id> --network none --memory 512m --cpus 1 --pids-limit 256 --security-opt no-new-privileges -v <ws>:/workspace -w /workspace <image> /bin/sh -c <cmd>`，超时/取消先 `docker kill <name>` 再回收本地客户端，避免僵尸容器。`make_backend(mode, image)` 是唯一构造点；`sandbox` / `sandbox_image` 走 config.toml → `MINI_SANDBOX` → `--sandbox` 优先级，`mini doctor` 增加 `sandbox` 检查。设计文档与 `SECURITY.md` 都明确：容器降低爆炸半径，但工作区可写、共享宿主机 Docker daemon，不是完整隔离
- **锚定上下文核算**（思路来自 tau 的 provider-anchored accounting）：`ContextAnchor(input_tokens, message_index)` 记录最近一次成功响应的 `usage.input_tokens` 与产生它的 assistant 消息下标；下一次请求估算 = 锚点 + `messages[message_index:]` 的字符估算，无有效锚点（0 输入、下标越界、压缩后、模型切换、会话切换/分叉）回退全量估算。收益：不引入 tokenizer 也能跟住 token 密集的工具输出；`needs_compaction(..., anchor=)` 只改阈值输入，不改变压缩本身的切分规则
- **溢出恢复**：`is_context_overflow(status, body)` 只认 400/413 + 长度标记（`context_length_exceeded`、`maximum context length`、`prompt is too long` 等），避免把普通 400 误判；`ProviderError.kind` → `AgentError.kind` 让内核不依赖 httpx 也能传递分类。`CodingSession.prompt()` 捕获第一次 overflow：抑制该错误事件与终止事件，强制 `compact_history()` 一次，再通过 `AgentHarness.continue_loop()` 在已有历史上继续循环（不重复追加用户消息）；压缩失败、不可压缩或二次 overflow 时如实抛出 `AgentError(kind="context_overflow")`
- **可观测性**：`ResponseTiming` 由 `run_agent_loop` 在 provider 流两侧用 monotonic 时钟测量（首段文本/思考/工具调用为 TTFT），挂在 `AssistantMessage.timing` 上（`compare=False` 保持既有相等语义），JSONL 序列化为可选字段；`Renderer` 输出 `ttft=/speed=/cost=`；`mini_ai/pricing.py` 内置少量参考单价与上下文窗口，`[pricing."<model>"]` 可覆盖，`cost_usd` 进入 eval JSON / 表格并向后兼容旧基线；`context_limit` 未配置时取目录值
- **缓存亲和**：`AgentHarnessConfig.cache_key` 经 `run_agent_loop` 传进 `ModelProvider.stream(..., cache_key=)`，OpenAI 兼容客户端写入 `prompt_cache_key`（截断 64 字符）。`CodingSession` 把持久会话 id 作为 key（新会话/分叉新 id，恢复保留），压缩摘要与子 Agent 不传
- **错误归因**：传输异常写成 `request failed (ConnectError): ...`，HTTP 错误带 reason phrase，流内 `error` 带 code；测试用 `MockTransport` 覆盖
- **契约与规范**：`tests/test_event_contract.py` 钉住全部事件字段、默认值与消息线格式；根 `AGENTS.md` 写清三层边界、命令、测试/文档预期；真实模型基线重跑为 13/13（$0.0305），并如实记录上一轮 12/13 的 max_turns 波动（随后扩到 15 任务后单次 13/15，见第 25 节）
- **真实 Docker 验证**：本机 Docker 29.8.0 上实测（Docker Hub 直连超时，经镜像源拉取 `python:3.12-alpine` 并本地 tag，`Python 3.12.16`；另用本地 Ubuntu 镜像交叉验证一致）：容器写宿主机工作区可见；cgroup v2 读出 `memory.max=536870912`、`pids.max=256`、`cpu.max=100000 100000`；网络仅 `lo` 且 `/dev/tcp` 被拒；`exit 7` 透传；`sleep 30` 超时 2.7s 回收、取消 2.0s 回收且 `docker ps -a` 无 `mini-sandbox-*` 残留；真实模型 3 轮完成「写脚本→容器内 `sh` 执行」。默认镜像下可复现测试：`MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py`（4 passed in 6.21s）；真实模型 3 轮完成「写 `hello.py` → 容器内 `python hello.py` → 输出 `hello from python sandbox`」，`mini doctor` 报 `sandbox: ok docker image=python:3.12-alpine`。未覆盖：容器内 root 映射与不同宿主机卷权限差异、Docker daemon 被攻破的威胁模型

### 25. 评测升级为决策证据（0.9.x）

- **评测改走真实装配路径**：此前 `run_task` 直接构造裸 `AgentHarness`，与 CLI 的 `CodingSession` 差异很大（审批、工具装配、压缩、溢出恢复都不经过）。现在 `run_task` 用 `CodingSession.create(..., load_resources=False, enable_mcp=False)`：保留工具/审批/压缩/溢出恢复路径，同时隔离用户的 Skills、AGENTS.md 和 MCP 配置，保证评测可复现。`CodingSession.create` 为此新增 `load_resources` / `enable_mcp` 两个关键字参数
- **`EvalOptions`**：每个任务的会话设置（`compaction_enabled`、`parallel_tool_calls`、`context_limit`、`compact_threshold`）可被消融变体覆盖；`mini eval` 行为不变（默认仍为 `compaction_enabled=False`）
- **消融/重复性 runner**：`mini_coding/evals/ablation.py` 定义 `Variant`（配置 + 模型提示 + `repeats`）、`run_ablation`（变体×重复×任务，内置并发信号量，按任务创建并关闭 provider）、`summarize_variant`（通过率、每次重复通过率、总体标准差、轮数/tokens/耗时均值、总成本、失败原因）以及 rich 表格 / JSON 渲染；`scripts/run_ablation.py` 提供内置变体（`baseline`、`no-compaction`、`aggressive-compaction`、`sequential-tools`、`reasoner`）和 `name[:repeats]` 语法
- **新增任务**：`fix-config-precedence`（多文件配置优先级 bug）与 `fix-retry-boundary`（1-based 重试边界 bug），共 15 个任务、5 个行为级难题，各有离线 `FakeProvider` 参考解
- **真实消融结果（deepseek-chat，2026-12-31，15 任务，并发 4）**：
  - baseline 重复 3 次：43/45 = 95.6% ±6.3pp（单次 15/15、13/15、15/15），失败全部是 `max_turns`；全量单次 13/15（`break-import-cycle`、`fix-boundary-case` 均 8 轮耗尽）——±6pp 波动下，单次全绿不能当结论
  - `reasoner`：12/15 = 80%，tokens +36%，单次成本 $0.00733 vs $0.00256（≈2.9×）→ 当前任务集不配当默认模型
  - `no-compaction` / `aggressive-compaction` / `sequential-tools` 与 baseline 差异均在噪声内：并非证明压缩/并行无效，而是当前评测测不到——任务是单 prompt 约 5 轮结束，主动压缩只在每次 `prompt()` 开始前检查、不在工具轮之间触发；任务也很少诱发并行工具调用。这份阴性结果被如实记录，并把「mid-loop 压缩钩子 + 更长多轮/并行诱发任务」列为下一步
- **手动真实模型 workflow**：`.github/workflows/eval-real.yml`（`workflow_dispatch`，`mode=eval|ablation`；`DEEPSEEK_API_KEY` secret 缺失时输出 notice 并跳过，结果上传 artifact），保持离线 CI 不依赖密钥

### 26. mid-loop 压缩钩子与并行工具调用可测化（0.9.x）

- **内核 `before_turn` 钩子**：`run_agent_loop` / `AgentHarnessConfig` 新增 `before_turn: Callable[[int], AsyncIterator[AgentEvent]]`，在第 N 轮（1-based）调用 provider 之前异步产出事件。内核不懂压缩，只负责转发事件；`CodingSession` 在 `__init__` 里把自己的 `_before_turn` 绑上去
- **`CodingSession._before_turn`**：`turn <= 1` 直接返回（首轮由 `prompt()` 开始前的检查覆盖）；之后用与首轮相同的 `needs_compaction(..., anchor=self._anchor)` 判断，命中则 `yield CompactionStarted` → `await compact_history` → `_apply_compaction` → `yield CompactionFinished`。压缩摘要的 usage 累积到 `_pending_compaction_usage`，并入下一次 `TurnFinished` 展示并计入 tracker；若流被取消在 finally 里补记。摘要失败时 `yield AgentError("compaction failed: ...")` 后继续跑（与首轮压缩失败语义一致）
- **借用 `_apply_compaction` 的原位替换**：`AgentHarness.replace_messages` 用 `self._messages[:] = ...` 原地改列表，`run_agent_loop` 持有的 `messages` 正是同一个 list 对象，因此压缩后循环下一轮自动看到新历史；`_apply_compaction` 同时清空锚点，下一轮 `TurnFinished` 会重新锚定
- **修复 `safe_split_index` 并行结果 bug**：原实现只检查 `messages[split-1]` 是否是带 tool_calls 的 assistant，切点落在并行工具结果中间（如 `Assistant(c1,c2), ToolResult(c1), ToolResult(c2)` 从 c2 开始保留）时会把 `ToolResult(c2)` 留给 recent、把它的 call 留在 older，摘要请求与后续请求都被 provider 以 HTTP 400 拒绝。新增 `_splits_tool_exchange`：切点后首条是 `ToolResultMessage` 或切点前是带 tool_calls 的 assistant 时都继续左移，保证「call 与它的全部结果」永不被拆开；补 `test_safe_split_index_never_orphans_parallel_tool_results` 与 `test_compact_history_keeps_parallel_results_with_their_call`
- **并行可测任务**：新增 `parallel-independent-checks`（3 个各自 `sleep(1.5)` 的 bash 调用，要求同一轮并行发出，最后写 `result.txt`）；离线参考解同时断言耗时 <4s，证明并行执行；真实模型专项消融（`docs/results/ablation-parallel-deepseek.json`）：baseline 3/3、均值 **4.29s**；`sequential-tools` 3/3、均值 **7.89s**（约省 2×1.5s），tokens/成本/通过率一致
- **16 任务全量消融重跑**（`docs/results/ablation-deepseek-chat.json`）：baseline ×3 = 47/48（97.9% ±2.9pp）；`no-compaction` 15/16；`aggressive-compaction(context_limit=200)` 11/16（68.8%，tokens +44%、耗时 +183%、单次成本 +62%，失败全部 `max_turns`）；`sequential-tools` 15/16；`reasoner` 14/16（87.5%，tokens +26%、单次成本 ≈2.7×）。所有失败均为 `max_turns`：改对了但收不了尾仍是主因；决策是默认阈值和并行开关都保持不动，mid-loop 压缩只在真实长会话接近阈值时生效

### 27. 最后一轮收尾（final-turn wrap-up）

- **问题证据**：0.9.0 的 16 任务消融里所有失败都是 `max_turns`，且检查项通常已经通过——模型「改对了但收不了尾」。规格见 `docs/specs/0001-final-turn-wrap-up.md`（备选：调大 max_turns / steering 提示 / 最后一轮禁工具；选第三种）
- **内核实现**：`run_agent_loop` / `AgentHarnessConfig` 新增 `wrap_up_final_turn: bool = True`；当 `turn == max_turns` 且开关开启时，请求改为 `tools=[]` 且 `system_prompt += FINAL_TURN_NOTICE`（「这是最后一轮，没有工具可用，请总结已完成/剩余工作并给出最终回答」）。若模型仍返回 tool_calls，沿用原逻辑执行并在循环结束返回 `max_turns`，不崩溃、历史保持合法（`tests/test_loop.py` 三个用例覆盖）
- **配置透传**：`Settings.wrap_up_final_turn`（`config.toml` 键、默认 true）→ `CodingSession` → harness config；`EvalOptions.wrap_up_final_turn` / `Variant.wrap_up_final_turn`；`EvalOptions.max_turns` / `Variant.max_turns` 支持预算压力实验；脚本内置 `no-wrap-up`、`tight-wrap-up`、`tight-no-wrap-up`
- **实测**（deepseek-chat，2026-12-31/2027-01-01）：
  - 默认 16 任务全量：**16/16**，76 轮、136,581 tokens、74.80s、$0.0425（上一轮收尾前 15/16 `fix-cache-expiry` `max_turns`）
  - 正常预算消融（`docs/results/ablation-wrap-up-deepseek.json`）：baseline ×3 = 48/48（100% ±0.0pp）vs `no-wrap-up` 16/16（100%）——本轮无任务耗尽轮数，测不出差异，也没有回退（tokens +2% 噪声）
  - 预算压力（`max_turns=3`，`docs/results/ablation-wrapup-stress-deepseek.json`）：`tight-wrap-up` **6/16（37.5%）** vs `tight-no-wrap-up` **4/16（25.0%）**；收尾开启的失败中已无 `max_turns`（全变成检查未通过），关闭时 8 个失败全是 `max_turns`；tokens 3570 vs 4436（−19.5%），成本 $0.0189 vs $0.0222（−15%）
  - 结论：机制只在预算真正触底时生效，默认开启、长预算无副作用
- **局限**：最后一轮禁工具意味着还差最后一次修改的任务无法在最后轮完成（旧行为同样 `max_turns` 失败，但至少现在能保留已完成修改并总结）；效果依赖任务确实会触底，正常预算下需要靠压力实验或长会话任务才能观测

### 28. 长会话 mid-loop 压缩可测化（0.10.x）

- **任务级会话设置**：`EvalTask` 新增 `compaction_enabled` / `context_limit` / `compact_threshold`（TOML `[task]` 可选字段），`run_task` 解析优先级为 `EvalOptions`（变体显式覆盖）> 任务设置 > 默认（`compaction_enabled=False`、`compact_threshold=0.8`）；`EvalOptions.compaction_enabled` 改为 `bool | None`（`None` 表示未指定）。这样任务可以在**不改默认阈值**的前提下用小窗口在真实模型上触发 mid-loop 压缩
- **压缩可观测**：`EvalResult.compactions` 统计 `CompactionFinished` 事件数，写入 results JSON 并向后兼容旧基线（缺省 0）；消融汇总新增 `mean_compactions` 并在表格/JSON 展示
- **新任务 `long-session-compaction`**：8 个约 5KB 的日志 part 文件，要求按顺序逐 part `read` 并把 `flag=yes` 的 id 写入 `out_N.txt`；进度落在文件上（压缩后可从工作区恢复），检查脚本逐文件比对。任务设置 `context_limit=4000`、`compaction_enabled=true`、`max_turns=24`
- **实测（deepseek-chat，各 3 次重复，`docs/results/ablation-long-session-deepseek.json`）**：`baseline` 2/3、平均 3.3 次压缩、28,307 tokens、10.7s、$0.0260；`no-compaction` 3/3、0 次压缩、157,459 tokens、14.9s、$0.1314 → tokens 约 1/5.6、成本约 1/5.1
- **暴露的真实问题**：baseline 一次把整行日志而非 id 写入 `out_2.txt`；17 任务全量单次 16/17，`long-session-compaction` 发生 1 次压缩后 6 轮提前收尾（`out_3.txt` 缺失）。根因是 `compact_history` 用摘要替换了包含原始用户请求的旧消息，摘要提示未强制保留精确任务约束 → 记录为下一步（保留当前用户请求关键约束 / 改进摘要提示，再用更长任务复测），不通过放宽检查来掩盖

### 29. 压缩保留当前用户请求 / 转写式摘要（0.10.1）

- **复测暴露的三个根因**（2027-01-01，deepseek-chat）：未修复代码在长会话任务上 0/8 通过；① `_summarize` 原样重放 `messages[:split]`（含 tool_calls），模型把摘要请求当对话延续，输出 `out_1.txt written. Now reading part_2.txt.` + `<｜｜DSML｜｜ calls>` 工具调用标记文本污染摘要；② 压缩把原始用户请求替换成摘要，精确约束丢失；③ 压缩后的历史以摘要 user 消息开头，模型写完一个短工具结果就当作最终答复（`Next: part_3.txt.` 却不调用工具）。只固定请求原文（0/3）或把请求放摘要前（0/3）都不能解决
- **方案**：`render_transcript` 把旧消息渲染成 `## User` / `## Assistant`（含 `[tool call: name(args)]`）/ `## Tool result (name)` 纯文本，`summary_request` 作为**单条 user 消息**发给摘要器（`tools=[]`）；`summary_message(summary, preserved_request)` 在摘要后追加 `[Current user request — preserved verbatim]` 原文与 `CONTINUATION_NOTICE`（继续执行直到全部要求完成、不要在还有工作时停下来汇报进度）；`pinned_request(older)` 倒序取最新真实用户消息，只有摘要时沿用上次固定的请求；`compaction` 条目 payload 增加可选 `preserved_request`，重放兼容旧条目
- **实测（`docs/results/ablation-long-session-deepseek.json`，baseline ×5 vs no-compaction ×3）**：baseline **5/5**、19.2 轮、16.2 次压缩、98,851 tokens、36.9s、$0.0352/run；no-compaction 3/3、19.0 轮、162,674 tokens、15.6s、$0.0453/run。17 任务全量 **17/17**、236,162 tokens、116.12s、$0.0788（其中长会话 18 轮、94,556 tokens、35.60s、$0.0340）
- **如实记录的代价**：通过率修复以严格遵守「一轮一个 part」为代价（19 轮 vs 0.10.0 的 8.3 轮）；`context_limit=4000` 下系统+工具约 1.1k、一个 5KB part 约 1.1k，压缩几乎每轮触发（16.2 次/run），每次摘要都是独立 LLM 请求 → 耗时 ×2.4，成本优势从 0.10.0 的 1/5.1 缩小到 1/1.29（/run）。下一步：滞回、避免反复摘要仅有摘要的前缀、或在 8k 窗口复测

### 30. 压缩进度守卫、上一版摘要合并与 8k 窗口复测（0.11.0）

- **诊断证据**（2027-01-01，deepseek-chat，0.10.1 代码）：4k 长会话一次运行 19 次压缩里有 16 次 `removed=1` —— 待压缩前缀只剩上一条摘要消息；`safe_split_index` 为保住最近工具交换把切分点留在摘要之后，于是每轮都在重写摘要，tokens 出现 `1774→1793`、`1848→1850` 不降反增，摘要从 571 膨胀到 744 tokens，却继续触发压缩。另一些切分只把约 40 tokens 的写交换折进摘要，省 54 tokens 却付出一次完整摘要请求
- **`plan_compaction`（`mini_coding/context_window.py`）**：先按 `safe_split_index` 取贪心切分；若前缀中非摘要消息 token 少于 `max(1, keep_tokens // 8)`（包括仅剩摘要），就沿下一个安全的工具交换边界右移切分，把更多真实消息折进摘要；找不到安全边界则返回 `None`。`compact_history` 返回 `None`，`CodingSession._can_compact()` 在 `prompt()` 首轮检查、`_before_turn` 与溢出恢复前统一判断，跳过时不再发孤立的 `CompactionStarted` 或摘要请求
- **上一版摘要渲染**：`mini_agent/session/memory.py` 新增 `is_summary_message` / `summary_body`；`render_transcript` 把摘要消息渲染成 `## Previous summary`（只带摘要正文，不重复 pinned request 与继续指令）；`SUMMARY_SYSTEM_PROMPT` 要求合并上一版摘要、精简到 200 词内、删除过期细节，`summary_request` 同步说明
- **实测（`docs/results/ablation-long-session-deepseek.json`，baseline ×5 / wide-context ×5 / no-compaction ×3）**：4k `baseline` **5/5**、19.6 轮、**8.0 次压缩**、73,445 tokens、23.8s、$0.0240/run（对比 0.10.1：16.2 次、98,851 tokens、36.9s、$0.0352/run；对比 no-compaction 161,262 tokens、$0.0447/run 为 tokens −55%、成本 −46%，耗时 1.9×）；8k `wide-context`（`Variant.context_limit=8000`）**5/5**、18.6 轮、3.2 次压缩、103,951 tokens、15.6s、$0.0303/run（对比 no-compaction tokens −36%、成本 −32%、耗时 1.23×）。17 任务全量 **17/17**、209,672 tokens、94.19s、$0.0666（长会话 19 轮、70,500 tokens、22.74s、$0.0230；0.10.1 为 236,162 tokens、116.12s、$0.0788）
- **权衡与限制**：4k 更省 token/成本但摘要调用仍较多、延迟 1.9×；8k 更快但保留原文更多、token 略高；摘要输出仍约 420–700 tokens（200 词目标未严格达成）；`tests/test_evals.py` 任务级压缩测试改为两次工具调用，以符合「只做有进展压缩」的新语义

### 31. 原生 Anthropic Messages Provider（0.12.0）

- **不动内核协议**：`ModelProvider.stream(messages, system_prompt, tools, cancel, cache_key)` 与 `ProviderEvent` 完全不变；新适配器 `mini_ai/anthropic.py` 只用 `httpx`（不引入官方 `anthropic` SDK），复用 `build_client`、`RetryPolicy`、`parse_sse_data`/`parse_chunk` 与 `redact_secrets`。`cache_key` 按协议签名接收但忽略（Anthropic 没有 `prompt_cache_key`；`cache_control` prompt caching 暂不支持）
- **消息与工具转换**：`to_anthropic_messages` 把 system 提示放到 payload 顶层 `system` 字段，历史转成 `text` / `tool_use` / `tool_result` 内容块；`ToolResultMessage` 归入 user turn 的 `tool_result` 块（`is_error` 为真才带上），相邻同 role 消息合并成一条，保证严格交替且并行工具结果不会被拆成多条 user；`to_anthropic_tools` 把 OpenAI `function.parameters` 转为 `input_schema`
- **SSE 与 usage**：`content_block_delta` 支持 `text_delta`/`thinking_delta` 即时转发与 `input_json_delta.partial_json` 累积（`content_block_stop` 或流末尾统一产出 `ToolCallReady`；start 的 `input` 作为空增量回退；`signature_delta` 忽略，历史不保存 thinking 签名）；`stop_reason` 映射 `max_tokens`→`length`（触发终端截断提示）、`tool_use`→`tool_calls`、其余→`stop`；`input_tokens` 计入 `cache_read_input_tokens + cache_creation_input_tokens` 以防锚定上下文在缓存命中时被严重低估，`output_tokens` 取最新累计值，流末尾只发一次 `ProviderDone`
- **重试与溢出**：HTTP `529` overloaded 与 `overloaded_error`/`api_error`/`rate_limit_error` 流内错误可重试（已有输出后不重试）；HTTP 400/413 `prompt is too long` 归类 `context_overflow` 接入强制压缩 + `continue_loop()`；Anthropic `max_tokens` 必填，默认 8192（`max_output_tokens` 配置）
- **配置与选择**：`Settings.provider`（`openai`/`anthropic`）与 `max_output_tokens`，来自 `--provider` / `MINI_PROVIDER` / `config.toml` 的 `provider` 与 `max_output_tokens`；`provider="anthropic"` 默认 base_url `https://api.anthropic.com`（支持 `ANTHROPIC_BASE_URL`；URL 以 `/v1` 结尾时拼 `/messages`，否则拼 `/v1/messages`）、默认模型 `claude-sonnet-4-5`；Key 顺序 `MINI_API_KEY` → `ANTHROPIC_API_KEY` → `OPENAI_API_KEY` → `config.toml`；`mini eval` 与 `scripts/run_ablation.py` 同样支持 `--provider` / `provider`
- **真实验证**：本机无官方 `ANTHROPIC_API_KEY`，用 DeepSeek 的 Anthropic 兼容端点 `https://api.deepseek.com/anthropic` 跑 `deepseek-chat` 17 任务 **17/17**（228,125 tokens、101.89s、$0.0733；long-session 24 轮、12 次压缩），OpenAI 协议对照为 **17/17**（209,672 tokens、94.19s、$0.0666；long-session 19 轮、8 次）。单次运行差异（tokens +8.8%）在各任务上方向不一，视为模型行为波动而非协议差异；官方 Claude 事件格式由离线 `httpx.MockTransport` 测试钉住

## 错误处理约定

- 工具业务错误（文件不存在、替换不唯一、命令非零退出、超时、MCP 错误）作为 `AgentToolResult(is_error=True)` 回传给模型
- 工具意外异常由循环兜底转成错误结果，不打断整轮对话
- Provider 网络/协议错误抛 `ProviderError`，循环转成 `AgentError` 并以 `stop_reason="error"` 结束
- 配置缺失、会话文件损坏、eval 任务目录缺失在 CLI 层转成友好提示并返回退出码 2

## 已知限制

- 审批、路径校验、命令策略与项目信任都是防误操作护栏；可选 `sandbox = "docker"` 把 `bash` 放进断网、限额的一次性容器，但仍共享宿主机 Docker daemon 且工作区可写，不是完整隔离
- MCP 只支持 stdio 的 tools 子集：不自动重连、不支持 resources / prompts
- 会话文件没有跨进程写锁，维持单写者假设；用 `mini sessions --prune` 清理旧文件（含子 Agent 会话）
- 会话加密、全文搜索与导出尚未提供；计时是请求墙钟时间（TTFT 为流内首个输出到达），不含前端渲染耗时
- mid-loop 压缩已通过内核 `before_turn` 钩子支持；0.10.1 固定请求原文并把摘要请求改成单条转写消息后长会话 5/5；0.11.0 的 `plan_compaction` 进度守卫跳过仅剩摘要或回收过小的切分（改为把更多真实交换折进摘要），4k 窗口压缩 16.2→8.0 次/run、tokens −55%/成本 −46%（对比关闭压缩），但延迟仍 1.9×；8k 窗口 3.2 次/run、延迟 1.23×。摘要输出仍约 420–700 tokens（200 词目标未严格达成）；0.12.0 已加入原生 Anthropic Provider（真机 17/17）。并行工具调用只有在任务能诱发并行调用时才有收益（专项任务 4.29s vs 串行 7.89s），普通任务集里 `sequential-tools` 与 baseline 的差异落在重复噪声内
- TUI、JSONL RPC 与插件系统是明确非目标，暂不实现
- 原生支持 OpenAI Chat Completions 与 Anthropic Messages；不内置 Gemini 原生协议与 Anthropic OAuth/订阅登录；Anthropic `cache_control` prompt caching 与 thinking 签名回传未实现（thinking 只流式展示，`cache_key` 对 Anthropic 忽略）；缓存 token 计入 input_tokens，成本按参考价近似而非缓存价
- token 估算按字符近似（有 Provider usage 锚点时只用于增量），不引入精确 tokenizer；成本按 `[pricing]` 参考单价估算而非账单级精确值
- 流中断不续传；请求失败按重试策略整体重发
- shell 补全、Windows `readline` 上下键历史未提供（保持运行时依赖仅 `httpx` + `rich`）
- CI 覆盖 Python 3.12 / 3.13（三平台）；3.14 暂未纳入门禁

## 后续可以怎么演进

1. **交互增强**：更完整的 follow_up 终端交互（API 已有队列）、历史搜索（Ctrl-R）与编辑体验
2. **评测扩展**：批量对比不同模型 / 提示词 / 压缩策略，并沉淀真实模型基线
3. **MCP 扩展**：resources / prompts 能力、按 Server 的并发与重试策略
4. **配置增强**：项目级配置、配置热重载与 `mini config` 校验命令
5. **发布**：仓库已发布到 <https://github.com/li202412/minicoding>；在 PyPI 配置 trusted publishing（owner `li202412`、repo `minicoding`、workflow `publish.yml`、environment `pypi`）并设置仓库变量 `PYPI_PUBLISH_ENABLED=true` 后，打 tag 并创建 GitHub Release 即可通过 `publish.yml` 发版（未设置时只构建并上传 Release assets，PyPI 步骤跳过）
