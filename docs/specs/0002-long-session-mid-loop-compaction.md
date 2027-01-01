# 0002 — 长会话 mid-loop 压缩任务（让默认阈值在真实模型下触发压缩）

## 背景与证据

0.9.0 引入 mid-loop 压缩钩子后，只有在 `aggressive-compaction`（`context_limit=200`）这种极端窗口下
才观测到压缩发生，且该窗口把通过率从 97.9% 打到 68.8%——它是压力测试，不是真实场景。当前 16 个任务
都是单 prompt 约 5 轮结束，没有任何任务能在**默认 `compact_threshold=0.8`** 下触发压缩，因此没有任务级
证据说明「mid-loop 压缩在真实任务上按阈值触发、压缩后任务还能完成、成本和 tokens 确实下降」。

## 方案

1. **任务级会话设置**：`EvalTask` 新增可选 `compaction_enabled` / `context_limit` / `compact_threshold`，
   由 TOML `[task]` 提供；`run_task` 优先级为 `EvalOptions`（变体显式覆盖）> 任务设置 > 默认
   （`compaction_enabled=False`、`compact_threshold=0.8`）。`EvalOptions.compaction_enabled` 改为 `bool | None`。
2. **结果可观测**：`EvalResult.compactions` 统计 `CompactionFinished` 次数，进入 JSON 往返（旧基线缺省 0）；
   消融 JSON/表格新增 `mean_compactions`。
3. **新任务 `long-session-compaction`**：8 个 `part_N.txt`（每个约 60 行、约 5KB 日志），要求按顺序每轮
   读一个 part（`read`），把 `flag=yes` 行的 `id` 写入对应的 `out_N.txt`；检查脚本逐文件重算期望并比对。
   任务设置 `compaction_enabled=true`、`context_limit=4000`（**默认阈值 0.8** → 3200 tokens 触发，
   keep 800）、`max_turns=24`。进度落在 `out_N.txt` 上，模型可在压缩后通过查看工作区恢复进度。

## 验收与结果（2026-12-31 / 2027-01-01，deepseek-chat）

- 单测：任务字段解析与校验、`EvalOptions` 覆盖优先级、`compactions` 计数与 JSON 往返、消融
  `mean_compactions`、离线参考解（`SUMMARY_SYSTEM_PROMPT` 单独应答，8 读 + 8 写，断言 `passed`
  且 `compactions >= 1`）全部通过。
- 真实长会话消融（`docs/results/ablation-long-session-deepseek.json`，各 3 次重复）：
  `baseline` 2/3 通过、平均 3.3 次 mid-loop 压缩、28,307 tokens、10.7s、$0.0260；
  `no-compaction` 3/3 通过、0 次压缩、157,459 tokens、14.9s、$0.1314。
  压缩把 tokens 降到约 1/5.6、成本降到约 1/5.1。
- 代价与真实问题：baseline 的 3 次中 1 次是把整行（而非 id）写进 `out_2.txt` 的格式失误；17 任务全量
  单次基线 16/17，`long-session-compaction` 在 6 轮提前结束（`out_3.txt` 缺失，发生 1 次压缩）。
  说明当前摘要提示可能丢失「必须处理完全部 part 并核对 8 个输出」这类任务细节，导致压缩后提前收尾。
  记录的下一步：在摘要提示/压缩实现中保留当前用户请求的关键约束，并用更长的多轮任务复测。

## 权衡

- 任务不追求难题难度，只服务于验证压缩路径；`context_limit=4000` 是小窗口但保持默认阈值 0.8，不改全局配置。
- 任务成功率受压缩摘要质量影响（2/3），如实作为已知限制与下一步，而不是调低检查严苛度。
