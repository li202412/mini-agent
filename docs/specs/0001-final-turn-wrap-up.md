# 0001 — 最后一轮收尾（final-turn wrap-up）

## 背景与证据

0.9.0 的 16 任务真实消融显示：**所有失败都是 `max_turns`**，且检查项往往已经通过——
模型「改对了但收不了尾」。

- 全量单次：15/16（`fix-cache-expiry` 8 轮耗尽）
- `docs/results/ablation-deepseek-chat.json`：baseline 47/48（唯一失败 `break-import-cycle#2` `max_turns`）、
  `no-compaction` 15/16、`sequential-tools` 15/16、`reasoner` 14/16、`aggressive-compaction` 11/16，
  失败原因全部为 `stop_reason=max_turns`

## 备选方案

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| A | 增大 `max_turns` | 只是推迟问题，成本更高，仍无收尾保证 |
| B | 最后几轮注入 steering 提示「请收尾」 | 模型可以无视，仍可能继续发起工具调用 |
| C（采用） | 最后一轮（`turn == max_turns`）**不提供工具**，并在 system prompt 末尾追加最终轮提示 | 确定性约束：模型没有工具可用，只能输出文本并正常 `completed`；保留开关便于消融与回退 |

## 行为规范

- `AgentHarnessConfig.wrap_up_final_turn: bool = True`（内核，默认开启）
- `Settings.wrap_up_final_turn: bool = True`，`config.toml` 可写 `wrap_up_final_turn = false`；`load_settings` 支持显式参数覆盖
- `EvalOptions.wrap_up_final_turn: bool = True`、`Variant.wrap_up_final_turn: bool = True`，脚本新增内置变体 `no-wrap-up`
- 当 `wrap_up_final_turn=True` 且 `turn == max_turns` 时：
  - `provider.stream(..., tools=[], system_prompt=system_prompt + FINAL_TURN_NOTICE)`
  - 若模型仍（无视工具为空）返回 `tool_calls`，沿用原逻辑执行并在循环结束时返回 `stop_reason="max_turns"`，不崩溃、不丢消息
- 其余轮次行为完全不变；不影响默认 12 轮内完成的正常会话

## 测试清单（TDD）

1. 最后一轮 `requests[-1].tools == []`、system prompt 末尾含 final-turn 提示；最后一轮文本回复 → `completed`
2. 关闭开关时最后一轮仍带工具、system prompt 不变
3. 模型无视禁用工具仍发 tool_call → 正常执行、`stop_reason="max_turns"`、历史合法
4. `config.toml` 读取/校验 `wrap_up_final_turn`；`CodingSession` 透传 Setting 到 harness config
5. `Variant(wrap_up_final_turn=False).options()` 进入 `run_ablation` 的 `EvalOptions`

## 验证计划

- 本地门禁（ruff / mypy strict / pytest --cov）
- 真实消融：`scripts/run_ablation.py --variants "baseline:3,no-wrap-up:1" --concurrency 4 --save docs/results/ablation-wrap-up-deepseek.json`
  对比同一轮里 baseline（收尾开启）与 no-wrap-up（关闭）的通过率、turns、tokens、成本
- 重跑 16 任务单次基线，更新 README / design.md / CHANGELOG

## 已知权衡

- 最后一轮禁用工具意味着「还差最后一次修改」的任务在最后轮无法完成——但旧行为在同样情况下也会因
  `max_turns` 判失败，收尾至少能保留已完成的修改并给出总结
- 这是对模型行为的确定性约束，可能略微增加最后轮的总结 tokens（实测以消融为准）
