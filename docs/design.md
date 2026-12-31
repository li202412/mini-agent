# 设计说明

这份文档记录 mini-agent 的目标、模块边界和几个关键取舍，方便在面试或 code review 时讲清楚“为什么这么做”。

## 目标与非目标

**目标**

- 用约 1400 行 Python 实现一个能实际干活的 Coding Agent 最小闭环
- 每个模块只做一件事，依赖方向清晰，方便单测
- 流式输出、工具调用、取消、会话恢复、上下文压缩这些“生产可用”的边界都要有

**非目标（v1 不做）**

- 多 Provider 适配（先只做 OpenAI 兼容协议，覆盖大多数模型服务）
- 扩展系统 / 插件 / Skills（复杂度和收益不匹配）
- 完整 TUI（先用 rich + 命令行 REPL）
- 重试退避（放在路线图，保持 v1 简单）

## 模块边界

```
cli.py ──▶ loop.py ──▶ provider.py（协议）
   │          │  │
   │          │  └──▶ compaction.py ──▶ provider.py / messages.py
   │          ├──▶ tools/（协议 + 实现）
   │          └──▶ messages.py / events.py
   └──▶ session.py / render.py / config.py
```

- `loop.py` 不关心模型是哪家、UI 长什么样，只依赖 `Provider` 和 `ToolRegistry` 协议
- `provider.py` 只负责把流式响应变成 `ProviderEvent`，不碰工具执行
- `tools/` 只接收参数字典和 `ToolContext`，不依赖 CLI
- `compaction.py` 只做 token 估算与“旧消息 → 摘要”的替换，不直接写会话文件
- 事件用 frozen dataclass，前端用 `isinstance` 分发

## 关键取舍

### 1. 流式事件分两层

Provider 层事件：`TextDelta`、`ThinkingDelta`、`ToolCallReady`、`ProviderDone`。
Agent 层事件：在 Provider 事件之上增加 `AssistantMessageDone`、`ToolStarted`、`ToolFinished`、`TurnFinished`、`AgentError`、`AgentFinished`。

原因：Provider 只该表达“模型吐了什么”，而“工具开始/结束、轮次结束、整体停止原因”是循环的概念。两层分开后，换 Provider 不影响前端，前端也不需要知道流式增量如何拼接。

### 2. 工具调用的参数累积放在 Provider 内

OpenAI 流式协议里 `tool_calls[].function.arguments` 是按片段下发的，而且 `index` 可能交错。Provider 内部用 `index -> {id, name, arguments}` 累积，结束时一次性 `json.loads` 并产出完整的 `ToolCallReady`。

这样循环拿到的一定是“参数完整的工具调用”，不用处理半截 JSON；代价是无法把参数增量实时渲染给用户（v1 不需要）。

### 3. 取消用“取消令牌 + 竞速”，而不是 task.cancel 直接穿透

- Provider 在每个 SSE chunk 之间检查 `cancel.cancelled`，提前关闭流
- 工具执行用 `asyncio.wait({tool_task, cancel_wait}, FIRST_COMPLETED)` 竞速：取消先到就 cancel 工具任务，并把结果记为 `Cancelled by user.`
- `bash` 工具在 `CancelledError` 分支里 kill 子进程，避免留下僵尸进程
- 循环在取消后为未执行的工具调用补 `Cancelled before execution.` 结果

目的：取消后**历史仍然合法**（每个 tool_call 都有对应 tool 结果），下一次请求不会因为消息配对错误被模型 API 拒绝。

### 4. 会话用 append-only JSONL + 历史修复

- 每条消息写一行 JSON，追加后 `flush + fsync`，进程崩溃最多丢最后一行
- 加载时忽略最后一行截断，中间损坏直接报错（不静默吞数据）
- `repair_tool_history` 在加载会话和 Ctrl+C 中断后运行：丢弃孤儿 tool 结果、为缺失结果的 tool_call 补一条错误结果
- 需要改写时用临时文件 + `os.replace` 原子替换

不用 SQLite 的原因：v1 只需要顺序追加与整段恢复，JSONL 可读、可 grep、diff 友好；并发写、索引等需求出现后再换存储也不影响上层接口。

### 5. 路径安全用 resolve + is_relative_to

所有文件工具都先把 `workspace / path` 解析成绝对路径，再检查是否仍在 workspace 内，防止 `../` 或绝对路径越界。注意这不是沙箱：bash 仍然可以执行任意命令，真正的隔离要靠容器/OS 权限。

### 6. 不用 pydantic，手写序列化

消息模型就是普通 dataclass，`to_dict` / `from_dict` 手写，显式且无魔法；配合 `mypy --strict` 已经能保证字段类型。少一个依赖，也更容易读。

### 7. 上下文压缩：估算 + 摘要 + 安全切分点

- **token 估算**不引入 tokenizer：ASCII 按 4 字符/token、非 ASCII 按 1 字符/token，再加每条消息的固定开销与工具 schema 的 JSON 长度。目的不是精确计费，而是给出稳定、可测的预算信号
- **触发时机**在循环每次请求模型之前：`system prompt + 工具 schema + 历史` 估算值达到 `context_limit × 0.8` 时自动压缩，因此工具结果撑爆上下文也能在下一轮请求前被处理
- **切分规则**从最新消息往前累计到 `keep_tokens` 为止，若切分点落在 assistant(tool_calls) 与其 tool 结果之间，则继续往前挪，保证留下的历史合法；切不出任何可压缩内容时返回 `None`，不调用模型
- **摘要方式**复用 `Provider.stream`，用单独的摘要 system prompt、`tools=[]` 让模型把旧消息写成要点；结果作为一条 user 消息放回历史开头（而不是 system，避免破坏“system prompt 固定”的假设）
- **可观测**：循环发出 `CompactionStarted` / `CompactionFinished(tokens_before, tokens_after, removed)` 事件，前端渲染压缩前后 token 数；会话文件在压缩完成后原子重写，避免旧消息继续堆积
- **降级**：摘要请求失败或返回空摘要只发一条 `AgentError`，不终止当前轮次，继续用原历史请求模型

## 错误处理约定

- 工具的业务错误（文件不存在、替换不唯一、命令非零退出、超时）作为 `ToolResult(is_error=True)` 返回给模型，让模型自己修正
- 工具意外抛异常由循环兜底转成错误结果，不会打断整轮对话
- Provider 网络/协议错误抛 `ProviderError`，循环转成 `AgentError` 并以 `stop_reason="error"` 结束
- 配置缺失、会话文件损坏在 CLI 层转成友好提示并返回退出码 2

## 后续可以怎么演进

1. **命令审批**：bash 执行前按白名单/危险模式匹配，需用户确认或直接拒绝
2. **重试**：对 429/5xx 做指数退避，尊重 `Retry-After`
3. **并行工具调用**：同一轮多个 tool_call 在无依赖时并发执行，注意取消与结果顺序
4. **评测**：准备若干小任务，统计成功率、token 消耗、耗时，对比模型/提示词/压缩策略
