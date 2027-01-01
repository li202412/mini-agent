"""Offline tests for the native Anthropic Messages provider and its wiring."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from mini_agent.cancel import CancelToken
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider_events import (
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
)
from mini_agent.usage import Usage
from mini_ai.anthropic import (
    DEFAULT_MAX_TOKENS,
    AnthropicProvider,
    parse_anthropic_stream,
    to_anthropic_messages,
    to_anthropic_tools,
)
from mini_ai.errors import ProviderError
from mini_ai.retry import RetryPolicy
from mini_coding.cli import _default_provider, main
from mini_coding.config import (
    DEFAULT_ANTHROPIC_BASE_URL,
    DEFAULT_ANTHROPIC_MODEL,
    ConfigError,
    Settings,
    load_settings,
)
from mini_coding.config_file import load_config_file

SAMPLE_PAYLOADS = [
    {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "content": [],
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 4,
                "cache_creation_input_tokens": 2,
                "output_tokens": 1,
            },
        },
    },
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "thinking_delta", "thinking": "plan"},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "signature_delta", "signature": "s"},
    },
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hel"}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "lo"}},
    {"type": "content_block_stop", "index": 1},
    {
        "type": "content_block_start",
        "index": 2,
        "content_block": {"type": "tool_use", "id": "toolu_1", "name": "read", "input": {}},
    },
    {
        "type": "content_block_delta",
        "index": 2,
        "delta": {"type": "input_json_delta", "partial_json": '{"pa'},
    },
    {"type": "ping"},
    {
        "type": "content_block_delta",
        "index": 2,
        "delta": {"type": "input_json_delta", "partial_json": 'th": "a.txt"}'},
    },
    {"type": "content_block_stop", "index": 2},
    {
        "type": "content_block_start",
        "index": 3,
        "content_block": {"type": "tool_use", "id": "toolu_2", "name": "write", "input": {"x": 1}},
    },
    {"type": "content_block_stop", "index": 3},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"output_tokens": 25},
    },
    {"type": "message_stop"},
]
SAMPLE_SSE = "".join(f"data: {json.dumps(p)}\n\n" for p in SAMPLE_PAYLOADS)


def _provider(
    transport: httpx.MockTransport,
    *,
    max_attempts: int = 3,
    max_tokens: int = 8192,
) -> AnthropicProvider:
    return AnthropicProvider(
        api_key="test-anthropic-key",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4-5",
        max_tokens=max_tokens,
        transport=transport,
        retry=RetryPolicy(max_attempts=max_attempts, base_delay=0.001, max_delay=0.001),
    )


def _sse(*payloads: dict[str, Any]) -> str:
    return "".join(f"data: {json.dumps(p)}\n\n" for p in payloads)


async def _collect(stream: AsyncIterator[ProviderEvent]) -> list[ProviderEvent]:
    return [event async for event in stream]


def test_to_anthropic_messages_merges_blocks_and_roles() -> None:
    messages: list[Message] = [
        UserMessage(content="first"),
        UserMessage(content="steer"),
        AssistantMessage(
            content="reading",
            tool_calls=[
                ToolCall(id="t1", name="read", arguments={"path": "a"}),
                ToolCall(id="t2", name="read", arguments={"path": "b"}),
            ],
        ),
        ToolResultMessage(tool_call_id="t1", name="read", content="A"),
        ToolResultMessage(tool_call_id="t2", name="read", content="B", is_error=True),
        UserMessage(content="thanks"),
    ]

    converted = to_anthropic_messages(messages)

    assert converted == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "first"},
                {"type": "text", "text": "steer"},
            ],
        },
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "reading"},
                {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a"}},
                {"type": "tool_use", "id": "t2", "name": "read", "input": {"path": "b"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "A"},
                {"type": "tool_result", "tool_use_id": "t2", "content": "B", "is_error": True},
                {"type": "text", "text": "thanks"},
            ],
        },
    ]


def test_to_anthropic_messages_empty_assistant_uses_placeholder() -> None:
    converted = to_anthropic_messages([AssistantMessage(content="")])
    assert converted == [{"role": "assistant", "content": [{"type": "text", "text": "(empty)"}]}]


def test_to_anthropic_tools_converts_function_schemas() -> None:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read a file",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    assert to_anthropic_tools(tools) == [
        {
            "name": "read",
            "description": "Read a file",
            "input_schema": {"type": "object", "properties": {}},
        }
    ]
    already = [{"name": "read", "input_schema": {"type": "object"}}]
    assert to_anthropic_tools(already) == already


async def test_stream_sends_anthropic_request_and_parses_sse() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=SAMPLE_SSE, headers={"content-type": "text/event-stream"})

    provider = _provider(httpx.MockTransport(handler))
    try:
        events = await _collect(
            provider.stream(
                [UserMessage(content="hi")],
                system_prompt="be helpful",
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "read",
                            "description": "Read",
                            "parameters": {"type": "object"},
                        },
                    }
                ],
                cancel=CancelToken(),
                cache_key="ignored-cache-key",
            )
        )
    finally:
        await provider.aclose()

    assert events == [
        ThinkingDelta("plan"),
        TextDelta("Hel"),
        TextDelta("lo"),
        ToolCallReady(ToolCall(id="toolu_1", name="read", arguments={"path": "a.txt"})),
        ToolCallReady(ToolCall(id="toolu_2", name="write", arguments={"x": 1})),
        ProviderDone(finish_reason="tool_calls", usage=Usage(input_tokens=16, output_tokens=25)),
    ]
    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == "test-anthropic-key"
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in request.headers
    payload = json.loads(request.content)
    assert payload["model"] == "claude-sonnet-4-5"
    assert payload["max_tokens"] == 8192
    assert payload["stream"] is True
    assert payload["system"] == "be helpful"
    assert payload["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    assert payload["tools"] == [
        {"name": "read", "description": "Read", "input_schema": {"type": "object"}}
    ]


async def test_base_url_ending_in_v1_is_not_doubled() -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, text=SAMPLE_SSE)

    provider = AnthropicProvider(
        api_key="k",
        base_url="http://localhost:1234/v1/",
        model="m",
        transport=httpx.MockTransport(handler),
    )
    await _collect(provider.stream([], system_prompt="", tools=[], cancel=CancelToken()))
    assert urls == ["http://localhost:1234/v1/messages"]


async def test_parse_stream_flushes_unclosed_tool_block_and_maps_max_tokens() -> None:
    payloads = [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "tool_use", "id": "t1", "name": "read", "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": "{}"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "max_tokens"},
            "usage": {"output_tokens": 5},
        },
    ]
    text = "".join(f"data: {json.dumps(p)}\n\n" for p in payloads)

    async def gen() -> AsyncIterator[str]:
        for line in text.splitlines():
            yield line

    events = await _collect(parse_anthropic_stream(gen(), cancel=CancelToken()))
    assert events == [
        ToolCallReady(ToolCall(id="t1", name="read", arguments={})),
        ProviderDone(finish_reason="length", usage=Usage(input_tokens=0, output_tokens=5)),
    ]


def _tool_start_payload() -> dict[str, Any]:
    return {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "tool_use", "id": "t1", "name": "read", "input": {}},
    }


async def test_parse_stream_rejects_invalid_tool_json() -> None:
    start_line = "data: " + json.dumps(_tool_start_payload())
    delta_line = "data: " + json.dumps(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": "not json"},
        }
    )

    async def gen() -> AsyncIterator[str]:
        yield start_line
        yield delta_line
        yield 'data: {"type":"content_block_stop","index":0}'

    with pytest.raises(ProviderError, match="invalid tool arguments"):
        await _collect(parse_anthropic_stream(gen(), cancel=CancelToken()))


@pytest.mark.parametrize("bad_line", ["data: {bad json", "data: [1, 2]"])
async def test_parse_stream_rejects_malformed_chunk_and_non_object(bad_line: str) -> None:
    async def gen() -> AsyncIterator[str]:
        yield bad_line

    with pytest.raises(ProviderError):
        await _collect(parse_anthropic_stream(gen(), cancel=CancelToken()))


async def test_parse_stream_skips_unknown_event_types_and_empty_user_content() -> None:
    async def gen() -> AsyncIterator[str]:
        yield "not an sse data line"
        yield ""
        yield 'data: {"type":"unknown_future_event"}'
        yield 'data: {"type":"content_block_delta","index":0,"delta":{"type":"citation_delta"}}'

    events = await _collect(parse_anthropic_stream(gen(), cancel=CancelToken()))
    assert events == [ProviderDone(finish_reason="stop", usage=None)]
    empty: list[Message] = []
    assert to_anthropic_messages(empty) == []


async def test_cancelled_stream_does_not_emit_unclosed_tools() -> None:
    cancel = CancelToken()
    start_line = "data: " + json.dumps(_tool_start_payload())

    async def gen() -> AsyncIterator[str]:
        yield start_line
        cancel.cancel()
        yield 'data: {"type":"content_block_stop","index":0}'

    events = await _collect(parse_anthropic_stream(gen(), cancel=cancel))
    assert not any(isinstance(event, ToolCallReady) for event in events)
    assert isinstance(events[-1], ProviderDone)


async def test_provider_with_pre_cancelled_token_emits_no_text() -> None:
    cancel = CancelToken()
    cancel.cancel()
    provider = _provider(httpx.MockTransport(lambda request: httpx.Response(200, text=SAMPLE_SSE)))
    events = await _collect(
        provider.stream([UserMessage(content="hi")], system_prompt="", tools=[], cancel=cancel)
    )
    assert not [e for e in events if isinstance(e, (TextDelta, ToolCallReady))]


async def test_stream_error_overloaded_retries_before_output_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(
                200,
                text=_sse(
                    {
                        "type": "error",
                        "error": {"type": "overloaded_error", "message": "Overloaded"},
                    }
                ),
            )
        return httpx.Response(200, text=SAMPLE_SSE)

    provider = _provider(httpx.MockTransport(handler))
    events = await _collect(
        provider.stream(
            [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
        )
    )
    assert calls == [1, 1]
    assert isinstance(events[-1], ProviderDone)


@pytest.mark.parametrize("error_type", ["invalid_request_error", "permission_error"])
async def test_stream_error_non_retryable_does_not_retry(error_type: str) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            text=_sse({"type": "error", "error": {"type": error_type, "message": "bad request"}}),
        )

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="bad request") as exc_info:
        await _collect(
            provider.stream(
                [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
            )
        )
    assert exc_info.value.retryable is False
    assert calls == [1]


async def test_stream_error_after_emitted_text_is_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            text=_sse(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "partial"},
                },
                {
                    "type": "error",
                    "error": {"type": "overloaded_error", "message": "overloaded mid-stream"},
                },
            ),
        )

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="overloaded mid-stream"):
        await _collect(
            provider.stream(
                [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
            )
        )
    assert calls == [1]


@pytest.mark.parametrize("status", [429, 529])
async def test_http_retryable_statuses_retry_then_succeed(status: int) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(
                status,
                text='{"type":"error","error":{"type":"overloaded_error","message":"try later"}}',
            )
        return httpx.Response(200, text=SAMPLE_SSE)

    provider = _provider(httpx.MockTransport(handler))
    events = await _collect(
        provider.stream(
            [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
        )
    )
    assert calls == [1, 1]
    assert isinstance(events[-1], ProviderDone)


async def test_429_exhausted_exposes_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited", headers={"Retry-After": "1.5"})

    provider = _provider(httpx.MockTransport(handler), max_attempts=1)
    with pytest.raises(ProviderError) as exc_info:
        await _collect(
            provider.stream(
                [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
            )
        )
    assert exc_info.value.status == 429
    assert exc_info.value.retryable is True
    assert exc_info.value.retry_after == 1.5


async def test_context_overflow_is_classified_and_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            400,
            json={
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": "prompt is too long: 210000 tokens > 200000 maximum",
                },
            },
        )

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc_info:
        await _collect(
            provider.stream(
                [UserMessage(content="hi")], system_prompt="", tools=[], cancel=CancelToken()
            )
        )
    assert exc_info.value.kind == "context_overflow"
    assert exc_info.value.retryable is False
    assert calls == [1]


async def test_http_error_body_is_redacted_and_max_tokens_zero_rejected() -> None:
    secret = "sk-ant-api03-abcdefghijklmnop1234567890"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"invalid key {secret}")

    provider = AnthropicProvider(
        api_key="k",
        base_url="http://example.test",
        model="m",
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(ProviderError) as exc_info:
        await _collect(provider.stream([], system_prompt="", tools=[], cancel=CancelToken()))
    assert secret not in str(exc_info.value)
    with pytest.raises(ValueError, match="max_tokens"):
        AnthropicProvider(api_key="k", base_url="http://x", model="m", max_tokens=0)


async def test_network_error_is_wrapped_and_retry_stops_on_cancel() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("connection refused", request=request)

    provider = _provider(httpx.MockTransport(handler), max_attempts=3)
    with pytest.raises(ProviderError, match=r"request failed \(ConnectError\)") as exc_info:
        await _collect(provider.stream([], system_prompt="", tools=[], cancel=CancelToken()))
    assert exc_info.value.retryable is True
    assert len(calls) == 3

    cancel = CancelToken()
    provider2 = AnthropicProvider(
        api_key="k",
        base_url="http://example.test",
        model="m",
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=5.0),
    )

    async def cancel_soon() -> None:
        await asyncio.sleep(0.05)
        cancel.cancel()

    task = asyncio.create_task(cancel_soon())
    events = await _collect(provider2.stream([], system_prompt="", tools=[], cancel=cancel))
    await task
    assert isinstance(events[-1], ProviderDone)
    assert len(calls) == 3 + 1


async def test_client_is_reused_and_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import mini_ai.anthropic as module

    original = module.build_client
    built: list[httpx.AsyncClient] = []

    def counting(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        client = original(*args, **kwargs)
        built.append(client)
        return client

    monkeypatch.setattr(module, "build_client", counting)
    provider = _provider(httpx.MockTransport(lambda request: httpx.Response(200, text=SAMPLE_SSE)))
    assert provider._client is None
    for _ in range(2):
        await _collect(provider.stream([], system_prompt="", tools=[], cancel=CancelToken()))
    assert len(built) == 1
    await provider.aclose()
    await provider.aclose()
    assert provider._client is None


def test_anthropic_settings_defaults_env_and_config(tmp_path: Path) -> None:
    env = {"ANTHROPIC_API_KEY": "ant-key"}
    settings = load_settings(provider="anthropic", env=env, config_path=tmp_path / "none.toml")
    assert settings.provider == "anthropic"
    assert settings.base_url == DEFAULT_ANTHROPIC_BASE_URL.rstrip("/")
    assert settings.model == DEFAULT_ANTHROPIC_MODEL
    assert settings.api_key == "ant-key"
    assert settings.context_limit == 200_000
    assert settings.max_output_tokens == 8192

    env2 = {
        "MINI_PROVIDER": "anthropic",
        "MINI_API_KEY": "mini-key",
        "ANTHROPIC_API_KEY": "ant-key",
        "ANTHROPIC_BASE_URL": "https://proxy.example.com/anthropic",
        "MINI_MAX_OUTPUT_TOKENS": "4096",
    }
    s2 = load_settings(env=env2, config_path=tmp_path / "none.toml")
    assert s2.provider == "anthropic"
    assert s2.api_key == "mini-key"
    assert s2.base_url == "https://proxy.example.com/anthropic"
    assert s2.max_output_tokens == 4096

    cfg = tmp_path / "config.toml"
    cfg.write_text('provider = "anthropic"\nmax_output_tokens = 6000\n', encoding="utf-8")
    s3 = load_settings(env={}, config_path=cfg)
    assert s3.provider == "anthropic"
    assert s3.max_output_tokens == 6000
    fc = load_config_file(cfg)
    assert fc.provider == "anthropic"
    assert fc.max_output_tokens == 6000

    with pytest.raises(ConfigError, match="provider"):
        load_settings(provider="gemini", env={}, config_path=tmp_path / "none.toml")
    with pytest.raises(ConfigError, match="provider"):
        Settings(provider="other")
    with pytest.raises(ConfigError):
        load_settings(provider="anthropic", max_output_tokens=0, env={}, config_path=cfg)
    with pytest.raises(ConfigError, match="MINI_MAX_OUTPUT_TOKENS"):
        load_settings(env={"MINI_MAX_OUTPUT_TOKENS": "bad"}, config_path=tmp_path / "none.toml")

    bad = tmp_path / "bad.toml"
    bad.write_text('provider = "ollama"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config_file(bad)


def test_default_provider_selects_anthropic_and_validates_key(tmp_path: Path) -> None:
    settings = Settings(
        provider="anthropic",
        api_key="k",
        workspace=tmp_path,
        base_url=DEFAULT_ANTHROPIC_BASE_URL,
    )
    provider = _default_provider(settings)
    assert isinstance(provider, AnthropicProvider)
    assert provider.max_tokens == settings.max_output_tokens

    missing = Settings(
        provider="anthropic",
        api_key="",
        workspace=tmp_path,
        base_url=DEFAULT_ANTHROPIC_BASE_URL,
    )
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        _default_provider(missing)


async def test_default_output_token_constant_matches_settings() -> None:
    assert Settings().max_output_tokens == DEFAULT_MAX_TOKENS


def test_cli_eval_and_chat_accept_provider_flag(tmp_path: Path) -> None:
    captured: list[Settings] = []

    def factory(settings: Settings) -> Any:
        captured.append(settings)
        from mini_agent.provider_events import ProviderDone, TextDelta
        from mini_ai.fake import FakeProvider

        return FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    code = main(
        [
            "--provider",
            "anthropic",
            "--model",
            "claude-sonnet-4-5",
            "--no-session",
            "--no-retry",
            "--yolo",
            "--cwd",
            str(tmp_path),
            "hello",
        ],
        provider_factory=factory,
    )
    assert code == 0
    assert captured[0].provider == "anthropic"

    code = main(
        [
            "eval",
            "--filter",
            "does-not-match-anything",
            "--provider",
            "anthropic",
            "--base-url",
            "http://localhost:9999/anthropic",
        ],
        provider_factory=factory,
    )
    assert code == 2  # no tasks matched filter, but CLI parsed flags cleanly

    cfg = tmp_path / "cfg.toml"
    cfg.write_text('provider = "anthropic"\nmax_output_tokens = 1024\n', encoding="utf-8")
    code = main(
        [
            "eval",
            "--config",
            str(cfg),
            "--filter",
            "create-config",
            "--base-url",
            "http://localhost:9999/anthropic",
            "--timeout",
            "10",
        ],
        provider_factory=factory,
    )
    assert captured[-1].provider == "anthropic"
    assert captured[-1].max_output_tokens == 1024
    assert captured[-1].base_url == "http://localhost:9999/anthropic"
    assert code in (0, 1)


async def test_parse_stream_handles_edge_payloads_and_non_object_tool_args() -> None:
    from mini_ai.anthropic import map_stop_reason

    assert map_stop_reason("stop_sequence") == "stop"
    assert map_stop_reason(None) == "stop"

    async def list_tool() -> AsyncIterator[str]:
        yield "data: " + json.dumps(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "t1", "name": "", "input": {}},
            }
        )
        yield "data: " + json.dumps(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": "[1]"},
            }
        )
        yield 'data: {"type":"content_block_stop","index":0}'

    with pytest.raises(ProviderError, match="must be an object"):
        await _collect(parse_anthropic_stream(list_tool(), cancel=CancelToken()))

    async def odd() -> AsyncIterator[str]:
        for payload in (
            {"type": "message_start", "message": None},
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": True, "output_tokens": "x"}},
            },
            {"type": "content_block_delta", "index": 0, "delta": "not-dict"},
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": 123},
            },
            {"type": "message_delta", "delta": None},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": "bad"},
        ):
            yield "data: " + json.dumps(payload)

    assert await _collect(parse_anthropic_stream(odd(), cancel=CancelToken())) == [
        ProviderDone(finish_reason="stop", usage=None)
    ]

    async def non_dict_error() -> AsyncIterator[str]:
        yield "data: " + json.dumps({"type": "error", "error": "raw error"})

    with pytest.raises(ProviderError, match=r"stream error \(unknown\): raw error"):
        await _collect(parse_anthropic_stream(non_dict_error(), cancel=CancelToken()))


def test_anthropic_headers_omit_key_when_empty() -> None:
    provider = AnthropicProvider(api_key="", base_url="http://localhost:9000", model="m")
    assert "x-api-key" not in provider._headers()
