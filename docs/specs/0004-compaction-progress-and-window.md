# 0004 — 压缩进度守卫、上一版摘要合并与 8k 窗口复测

## 背景与证据

0.10.1 修复了「压缩后提前收尾」后，长会话任务在 `context_limit=4000` 下 5/5 通过，
但每次运行触发 16.2 次压缩、耗时 36.9s（关闭压缩 15.6s，2.4×），成本优势缩小到 1/1.29。

2027-01-01 用诊断脚本记录每次 `compact_history` 的前缀构成（`deepseek-chat`，4k 窗口）：

- 一次 19 次压缩的运行里，**16 次 `removed=1`**：待压缩前缀只有一条上一版摘要消息
  （`[Summary of earlier conversation] ...`）。`safe_split_index` 为保住最近的工具交换，
  把切分点留在 index 1（摘要之后），于是 `compact_history` 每次都在重写摘要；
  `tokens_before/tokens_after` 出现 `1774→1793`、`1848→1850`、`1881→1881` 不降反增，
  摘要从 571 膨胀到 744 tokens，却下一轮继续触发。
- 后期 C14–C18 `removed=1 kept=6..14`，保留下来的尾部越来越大，压缩没有真正回收上下文。
- 另一处浪费：`removed=3` 时前缀 = 上一条摘要 + 一个很小的写工具交换（约 40 tokens），
  tokens `1731→1677` 只省 54 tokens，却付出一次完整摘要请求（转写 + 系统提示 + 输出）。

结论：需要让压缩**只在能回收有意义内容时发生**，而不是每轮重写摘要。

## 方案

1. **`plan_compaction(messages, keep_tokens)`**（`mini_coding/context_window.py`）：
   - 先按 `safe_split_index` 取贪心切分，计算前缀中非摘要消息的 token 数；
   - 要求至少 `min_reclaim = max(1, keep_tokens // 8)`（4k 窗口 keep=800 → 100 tokens）；
     若不足（含仅剩摘要的情况），把切分点沿下一个**安全工具交换边界**右移，
     把更多真实消息折进摘要（例如把已完成的读交换折进摘要，只保留最近的写交换）；
   - 找不到安全边界则返回 `None`：不做无进展压缩。
2. **`compact_history` 与 `CodingSession._can_compact()`**：`compact_history` 在切分为
   `None` 时返回 `None`；`CodingSession` 在 `prompt()` 首轮检查、`_before_turn` mid-loop
   钩子与溢出恢复前统一用 `_can_compact()` 判断，跳过时不再发出孤立的
   `CompactionStarted`，也不发摘要请求。溢出恢复仍保留 `history could not be compacted
   further` 的明确错误。
3. **上一版摘要单独渲染**（`mini_agent/session/memory.py` + `context_window.py`）：
   - 新增 `is_summary_message(message)` 与 `summary_body(message)`（剥离固定请求与继续指令）；
   - `render_transcript` 把摘要消息渲染为 `## Previous summary\n<body>`，不再把 pinned
     request / 继续指令当普通 `## User` 消息重复送进摘要器；
   - `SUMMARY_SYSTEM_PROMPT` 要求：若开头有 `## Previous summary`，把上一版摘要与新增事件
     合并为一份更新的摘要，整份摘要保持简洁（200 词以内）、合并重复条目、丢弃已过期细节；
     `summary_request` 同步说明。
4. **8k 窗口复测**：`scripts/run_ablation.py` 新增 `wide-context` 变体
   （`Variant.context_limit=8000`，配合 `--filter long-session`），与任务原生 4k 窗口、
   关闭压缩一起比较。

## 验收与结果（2027-01-01，deepseek-chat）

- 单测：`520 passed / 13 skipped`，覆盖率 94.08%，ruff / mypy strict 全过。
  新增测试覆盖：`plan_compaction` 越过仅摘要前缀、回收阈值推进、仅剩摘要+单个交换返回
  `None`、`CodingSession` 跳过时不发事件/不请求摘要、`## Previous summary` 转写不含
  pinned request/继续指令、摘要辅助函数（含旧格式）。
- **长会话消融**（`docs/results/ablation-long-session-deepseek.json`，
  `--filter long-session --variants "baseline:5,wide-context:5,no-compaction:3"`）：

  | 变体 | 通过 | 平均轮数 | 平均压缩 | 平均 tokens | 平均耗时 | 每 run 成本 |
  | --- | --- | --- | --- | --- | --- | --- |
  | `baseline`（4k，5 次） | **5/5** | 19.6 | **8.0** | **73,445** | 23.8s | **$0.0240** |
  | `wide-context`（8k，5 次） | **5/5** | 18.6 | **3.2** | **103,951** | 15.6s | **$0.0303** |
  | `no-compaction`（3 次） | 3/3 | 19.0 | 0.0 | **161,262** | 12.6s | **$0.0447** |

  - 4k `baseline` 对比 0.10.1 基线（16.2 次压缩、98,851 tokens、36.9s、$0.0352/run）：
    压缩 −51%、tokens −26%、成本 −32%、耗时 −35%；对比关闭压缩：tokens −55%、
    成本 −46%，耗时仍为 1.9×。
  - 8k `wide-context` 对比关闭压缩：tokens −36%、成本 −32%、耗时仅 1.23×。
  - 4k 更省 token/成本但摘要调用仍较多；8k 更快但保留更多原文，tokens 略高。
- **17 任务全量基线**（`docs/results/eval-baseline-deepseek-chat.json`）：**17/17**，
  209,672 tokens、94.19s、$0.0666（0.10.1 为 236,162 tokens、116.12s、$0.0788）；
  其中 `long-session-compaction` 19 轮、70,500 tokens、22.74s、$0.0230。

## 权衡与后续

- 进度守卫改变了任务级压缩测试的构造：`tests/test_evals.py` 原先只经过一次工具交换
  （前缀只有短用户请求），在新语义下不值得压缩；测试改为两次工具调用，以验证
  「有意义的回收」而非空转压缩。
- 摘要输出仍约 420–700 tokens（200 词目标模型未严格遵循）；小窗口下压缩仍较频繁。
  后续：可进一步压缩摘要提示/结构或加入摘要长度上限，再进入 Anthropic 原生 Provider。
