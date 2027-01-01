# 0005 — Anthropic 原生 Messages Provider

## 背景与目标

项目此前只内置 OpenAI Chat Completions 协议客户端（`mini_ai/openai_compatible.py`）。
Claude 模型走第三方 OpenAI 兼容网关时，工具块、thinking 与停止原因容易经过有损转换。
本规格在 `mini_ai` 新增原生 Anthropic Messages API（`POST /v1/messages`）客户端，
保持内核 `mini_agent` 与 `ModelProvider` 协议完全不变（无第三方 SDK 依赖，继续只用 `httpx`）。

Anthropic 原生端点需要 `max_tokens`；同时 DeepSeek 提供 Anthropic 兼容端点
`https://api.deepseek.com/anthropic`（请求 URL `<base>/v1/messages`），可作为无 Anthropic
官方 Key 时的真实模型验证通道。

## 方案

1. **客户端与消息转换**（`src/mini_ai/anthropic.py`）：
   - `AnthropicProvider(api_key, base_url, model, max_tokens, timeout, transport, retry)`
     实现 `ModelProvider.stream` 与 `aclose`，复用 `build_client` / `RetryPolicy` /
     `sleep_cancellable`；`cache_key` 参数按协议签名接收但忽略（Anthropic 没有
     `prompt_cache_key` 字段）。
   - 请求头：`x-api-key`（非空时）、`anthropic-version: 2023-06-01`、JSON Content-Type。
   - URL：`base_url` 以 `/v1` 结尾时 POST `<base>/messages`，否则 POST `<base>/v1/messages`。
   - `to_anthropic_messages`：system 提示单独放在 payload `system` 字段；`UserMessage` →
     `text` 块；`AssistantMessage` → `text` 块（非空时）+ `tool_use` 块；`ToolResultMessage` →
     `tool_result` 块（`is_error` 为真时才带上）；相邻同 role 消息合并成一条，保证严格交替且
     并行工具结果与对应 tool_use 在同一组 user/assistant 内。
   - `to_anthropic_tools`：OpenAI `{type: "function", function: {name, description, parameters}}`
     转成 `{name, description, input_schema}`，已是 Anthropic 形态的原样透传。
2. **SSE 解析**（`parse_anthropic_stream`）：
   - `content_block_start`（`text` / `thinking` / `tool_use`）与 `content_block_delta`
     （`text_delta` / `thinking_delta` / `input_json_delta` / `signature_delta`）；
     `text_delta` → `TextDelta`，`thinking_delta` → `ThinkingDelta`，`partial_json` 累积到块
     结束（`content_block_stop`）或流末尾时生成 `ToolCallReady`（空 JSON 串回退到 start 的
     `input`），`signature_delta` 忽略（内核历史不保存 thinking 签名）。
   - 停止原因映射：`end_turn`/`stop_sequence` → `"stop"`，`tool_use` → `"tool_calls"`，
     `max_tokens` → `"length"`（触发终端截断告警）。
   - `usage`：`message_start` 与 `message_delta` 的 `input_tokens`、
     `cache_read_input_tokens`、`cache_creation_input_tokens` 合计作为 `input_tokens`
     （让 Provider 锚定上下文核算不因缓存命中而严重低估；成本估算对缓存 token 按全价近似，
     属已知近似项），`output_tokens` 取最新累计值；流末尾统一发出一次 `ProviderDone`。
   - `error` 事件：`overloaded_error` / `api_error` / `rate_limit_error` 标记为可重试
     （仅在尚未发出任何输出时重试），其余不重试。
3. **HTTP 错误与重试**：沿用 `RetryPolicy`（429/5xx 等 + Anthropic `529` overloaded），
   `is_context_overflow` 把 HTTP 400/413 的 prompt 过长错误标记为 `kind="context_overflow"`
   （接入已有的强制压缩 + `continue_loop()` 恢复路径）；错误消息统一 `redact_secrets`。
4. **配置与装配**：
   - `Settings.provider`（`openai` / `anthropic`，默认 `openai`）、
     `Settings.max_output_tokens`（默认 `8192`）；`config.toml` 同名键 `provider`、
     `max_output_tokens`；环境变量 `MINI_PROVIDER`、`MINI_MAX_OUTPUT_TOKENS`；
     CLI `--provider {openai,anthropic}`（主命令与 `mini eval` 均支持）。
   - `provider = "anthropic"` 且未显式给 `base_url` 时默认 `https://api.anthropic.com`
     （也读 `ANTHROPIC_BASE_URL`），模型默认 `claude-sonnet-4-5`；API Key 顺序
     `MINI_API_KEY` → `ANTHROPIC_API_KEY` → `OPENAI_API_KEY` → `config.toml`。
   - CLI `_default_provider` 与 `scripts/run_ablation.py` 按 `settings.provider` 选择客户端；
     `mini_ai/pricing.py` 补充常见 Claude 模型参考价与 200k 上下文目录（可被 `[pricing]` 覆盖）。
5. **测试与真实验证**：
   - 离线 `httpx.MockTransport` 测试请求/转换/SSE/重试/取消/错误分类，E2E 子进程测试
     `--provider anthropic` 完整跑工具循环。
   - 用 DeepSeek 的 Anthropic 兼容端点（`https://api.deepseek.com/anthropic`）跑真实
     `mini eval`，并与 OpenAI 协议基线对比。

## 验收结果（2027-01-01）

- **门禁**：`550 passed / 13 skipped`，总覆盖率 94.46%（`mini_ai/anthropic.py` 单文件覆盖率 99.4%），
  ruff format/check、mypy strict、bandit 全过；架构 AST 测试确认 `mini_ai` 未引入 `rich` / `mini_coding`。
- **离线覆盖**（`tests/test_anthropic.py` + `tests/test_e2e.py`）：`httpx.MockTransport` 覆盖消息块合并/
  并行 `tool_result` 合并、工具 schema 转换、thinking/text/tool_use SSE 流、`signature_delta` 忽略、
  空增量回退 start `input`、非法 JSON/非对象参数、`max_tokens`→`length`、缓存 token 计入
  `input_tokens`、429/529 与流内 `overloaded_error` 重试、已输出后不重试、`context_overflow` 分类与
  不重试、脱敏、客户端复用与关闭、配置优先级与默认模型/base_url/Key；真实 CLI 子进程 E2E 对本地
  Anthropic mock SSE 服务完成 `write` 工具调用 + 文本收尾两轮循环。
- **真机结果**（DeepSeek Anthropic 兼容端点 `https://api.deepseek.com/anthropic`，`deepseek-chat`，
  `docs/results/eval-anthropic-deepseek-chat.json`）：

  | 协议 | 通过 | 总 tokens（输入 / 输出） | 总耗时 | 总成本（参考价） | long-session 轮数 / 压缩 |
  | --- | --- | --- | --- | --- | --- |
  | OpenAI（`docs/results/eval-baseline-deepseek-chat.json`） | 17/17 | 209,672（197,680 / 11,992） | 94.19s | $0.0666 | 19 / 8 |
  | Anthropic（本次） | **17/17** | 228,125（213,987 / 14,138，+8.8%） | 101.89s（+8.2%） | $0.0733 | 24 / 12 |

  两者 17/17 全过；约 8% 的总差异在各任务上方向不一（如 `fix-cache-expiry` 18,244→13,147），符合
  单次运行模型行为波动，不据此宣称协议更优或更差。官方 `api.anthropic.com` 因本机无
  `ANTHROPIC_API_KEY` 未做真机调用；DeepSeek 端点同时接受 `x-api-key` 与 Bearer，本实现使用
  Anthropic 标准的 `x-api-key` + `anthropic-version: 2023-06-01`。
