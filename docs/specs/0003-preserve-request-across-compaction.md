# 0003 — 压缩保留当前用户请求原文（修复压缩后提前收尾 / 格式漂移）

## 背景与证据

0.10.0 的长会话证据（`docs/results/ablation-long-session-deepseek.json`、`docs/results/eval-baseline-deepseek-chat.json`）显示
压缩本身有效（tokens 约 1/5.6、成本约 1/5.1），但出现过两类退化：

- 长会话消融 baseline 3 次中 1 次把整行日志而不是 id 写入 `out_2.txt`（格式漂移）；
- 17 任务全量单次里 `long-session-compaction` 在发生 1 次压缩后第 6 轮提前收尾，`out_3.txt` 缺失。

2027-01-01 复测时（同一 `deepseek-chat`），未修复代码在长会话任务上 8 次运行全部失败（多次在压缩后
输出一句进度文本就结束回合，例如 `Next: part_3.txt.` 却没有发出 `read` 工具调用），并且暴露出第三个
根因。排查后定位到三处问题：

1. **摘要请求直接重放原始消息**：`_summarize` 把 `messages[:split]` 原样发给 Provider（`tools=[]`），
   其中包含 assistant 的 `tool_calls` 与 tool 结果。模型把摘要请求当成对话延续，输出
   `out_1.txt written. Now reading part_2.txt.` 加上原始 `<｜｜DSML｜｜ calls>` 工具调用标记文本，
   摘要消息被污染，随后模型在下一轮停止调用工具。
2. **摘要替换了原始用户请求**：待压缩前缀里的用户请求被模型重写为摘要，精确约束（按顺序逐 part 处理、
   共 25 条匹配、完成后确认 8 个输出文件存在、只写 id 不写整行）可能丢失。
3. **压缩后缺少继续执行的指令**：压缩后的历史以一条 user 角色的摘要消息开头，模型在写完一个短工具结果
   （如 `Wrote 18 characters to out_2.txt`）后容易把它当作最终答复直接结束回合。只保留请求原文
   （0/3）或把请求放在摘要前（0/3）都不能解决，加上明确的继续执行指令后 4/4 通过（连同探针实验共 7/7）。

## 方案

1. **摘要请求改为单条转写消息**（`mini_coding/context_window.py`）：新增 `render_transcript` /
   `summary_request`，把待压缩消息渲染成 `## User` / `## Assistant`（含 `[tool call: name(args)]`）/
   `## Tool result (name)` 的纯文本 `<transcript>`，作为一条 user 消息发送，始终 `tools=[]`。
   摘要提示 `SUMMARY_SYSTEM_PROMPT` 分 Progress / Key facts / Remaining work 三节，要求精确保留路径、
   标识符、命令、数字、格式与约束。
2. **压缩消息固定携带当前用户请求原文与继续执行指令**（`mini_agent/session/memory.py`）：
   - `summary_message(summary, preserved_request=None)` 在摘要之后追加
     `\n\n[Current user request — preserved verbatim]\n<原文>`，再追加 `CONTINUATION_NOTICE`
     （Continue the current user request from where you left off. Keep calling tools until every
     requirement in the request is complete; do not stop to report progress while work remains.）；
   - `compact_history` 在待压缩前缀 `messages[:split]` 中**倒序**找最新的真实用户消息（跳过摘要消息）；
     如果前缀里只有摘要消息（同一任务被反复压缩），沿用之前摘要里固定的请求原文；
   - `CompactionResult.preserved_request` 暴露固定下来的请求；`JsonlSessionStorage.append_compaction`
     在有值时把它写入 `compaction` 条目 payload；`SessionState.from_entries` 重放时还原（缺省为空，
     旧条目继续可读）。
3. **测试**（TDD）：请求固定（最新一条、多次压缩沿用、无请求时旧格式）、`compaction` 条目 JSONL
   往返、旧条目兼容、转写格式（含 tool_call / error 结果）、摘要请求只有一条 user 消息且不回放原始
   tool_calls、继续指令结尾等单测；`tests/test_eval_quality.py` 的离线参考解仍断言 `compactions >= 1`。

## 验收与结果（2027-01-01，deepseek-chat）

- 单测：`513 passed / 13 skipped`，覆盖率 94.05%，ruff / mypy strict 全过。
- **长会话消融**（`docs/results/ablation-long-session-deepseek.json`，`baseline` ×5 vs `no-compaction` ×3）：

  | 变体 | 通过 | 平均轮数 | 平均压缩 | 平均 tokens | 平均耗时 | 总成本（每 run） |
  | --- | --- | --- | --- | --- | --- | --- |
  | `baseline` | **5/5** | 19.2 | 16.2 | 98,851 | 36.9s | $0.1758（$0.0352） |
  | `no-compaction` | 3/3 | 19.0 | 0 | 162,674 | 15.6s | $0.1359（$0.0453） |

  修复前（同一代码路径的原始行为）：长会话任务 0/8 通过。修复后通过率 2/3 → 5/5，模型现在真正按
  「一轮读一个 part」完成任务（19 轮 vs 0.10.0 的 8.3 轮）。tokens 降到约 1/1.65、每 run 成本降到
  约 1/1.29；但耗时变为 2.4×（每次运行约 16 次压缩摘要调用，每次都是独立的 LLM 请求）。
- **17 任务全量基线**（`docs/results/eval-baseline-deepseek-chat.json`）：**17/17**，97 轮、236,162 tokens、
  116.12s、$0.0788；其中 `long-session-compaction` 18 轮、94,556 tokens、35.60s、$0.0340。
  其余 16 个任务合计 141,606 tokens、80.52s、$0.0448，与 0.10.0 的 16 任务基本一致（未回归）。

## 权衡与后续

- `context_limit=4000` 的几何结构决定了压缩几乎每轮触发：系统提示 + 工具 schema 约 1,101 tokens、
  一个 5KB part 的工具结果约 1,132 tokens、摘要 + 请求约 0.6–0.7k tokens，压缩后很快又超过
  3200 触发线；因此 16.2 次压缩/run、2.4× 耗时是任务参数的真实代价，而不是隐藏噪声。任务窗口
  保持不变以免事后调参；下一步可做「压缩滞回 / 避免反复摘要仅有摘要的前缀 / 在更接近真实比例的
  窗口（如 8k）上重测」来夺回延迟与成本优势。
- 固定请求原文会多占少量 tokens（约 150–200），换来约束不随摘要质量漂移；只固定「当前」用户请求，
  更早的历史请求仍由摘要负责。
- 摘要请求改为转写文本后，不再依赖模型正确区分「继续对话」与「总结对话」；代价是转写比原始消息
  略多出标题开销。
