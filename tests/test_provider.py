import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from mini_agent.cancel import CancelToken
from mini_agent.messages import UserMessage
from mini_agent.provider_events import ProviderDone, TextDelta, ThinkingDelta, ToolCallReady
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.retry import RetryPolicy
from mini_ai.stream import (
    accumulate_tool_delta,
    build_tool_call,
    parse_chunk,
    parse_stream,
    parse_usage,
)

SSE_BODY = "\n".join(
    [
        'data: {"choices":[{"delta":{"reasoning_content":"thinking"}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"Hel"}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"lo"}}]}',
        "",
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1",'
        '"type":"function","function":{"name":"read","arguments":"{\\"pa"}}]}}]}',
        "",
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"th\\": \\"a.txt\\"}"}}]}}]}',
        "",
        'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}',
        "",
        "data: [DONE]",
        "",
    ]
)


def _provider(
    transport: httpx.MockTransport,
    *,
    max_attempts: int = 3,
) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        api_key="test-key",
        base_url="http://example.test/v1",
        model="test-model",
        transport=transport,
        retry=RetryPolicy(max_attempts=max_attempts, base_delay=0.001, max_delay=0.001),
    )


async def test_stream_parses_text_thinking_and_tool_calls() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=SSE_BODY, headers={"content-type": "text/event-stream"})

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="system",
            tools=[{"type": "function", "function": {"name": "read"}}],
            cancel=CancelToken(),
        )
    ]

    assert events[:2] == [ThinkingDelta("thinking"), TextDelta("Hel")]
    assert events[2] == TextDelta("lo")
    tool_events = [event for event in events if isinstance(event, ToolCallReady)]
    assert len(tool_events) == 1
    assert tool_events[0].tool_call.id == "call_1"
    assert tool_events[0].tool_call.name == "read"
    assert tool_events[0].tool_call.arguments == {"path": "a.txt"}
    assert isinstance(events[-1], ProviderDone)
    assert events[-1].finish_reason == "tool_calls"

    request = seen[0]
    assert str(request.url) == "http://example.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    payload = json.loads(request.content)
    assert payload["model"] == "test-model"
    assert payload["stream"] is True
    assert payload["messages"][0] == {"role": "system", "content": "system"}
    assert payload["tools"] == [{"type": "function", "function": {"name": "read"}}]
    assert payload["stream_options"] == {"include_usage": True}


async def test_provider_reuses_client_until_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import mini_ai.openai_compatible as module

    created: list[int] = []
    original = module.build_client  # type: ignore[attr-defined]

    def counting_build(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "build_client", counting_build)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=SSE_BODY)

    provider = _provider(httpx.MockTransport(handler))
    try:
        for _ in range(2):
            events = [
                event
                async for event in provider.stream(
                    [UserMessage(content="hi")],
                    system_prompt="",
                    tools=[],
                    cancel=CancelToken(),
                )
            ]
            assert isinstance(events[-1], ProviderDone)
        assert len(created) == 1

        await provider.aclose()
        events = [
            event
            async for event in provider.stream(
                [UserMessage(content="hi")],
                system_prompt="",
                tools=[],
                cancel=CancelToken(),
            )
        ]
        assert isinstance(events[-1], ProviderDone)
        assert len(created) == 2
    finally:
        await provider.aclose()


async def test_stream_parses_usage_chunk() -> None:
    body = "\n".join(
        [
            'data: {"choices":[{"delta":{"content":"hi"}}]}',
            "",
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
            "",
            'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":7}}',
            "",
            "data: [DONE]",
            "",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        )
    ]

    done = events[-1]
    assert isinstance(done, ProviderDone)
    assert done.finish_reason == "stop"
    assert done.usage == Usage(input_tokens=12, output_tokens=7)


async def test_retries_429_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, text="slow down", headers={"Retry-After": "0"})
        return httpx.Response(200, text=SSE_BODY)

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        )
    ]

    assert len(calls) == 2
    assert any(isinstance(event, TextDelta) for event in events)
    assert isinstance(events[-1], ProviderDone)


async def test_retries_network_errors_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, text=SSE_BODY)

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        )
    ]

    assert len(calls) == 2
    assert any(isinstance(event, TextDelta) for event in events)


async def test_5xx_retries_are_exhausted() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="unavailable")

    provider = _provider(httpx.MockTransport(handler), max_attempts=2)
    with pytest.raises(ProviderError, match="HTTP 503"):
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert len(calls) == 2


async def test_400_is_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, text="bad request")

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="HTTP 400") as exc_info:
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert len(calls) == 1
    assert exc_info.value.status == 400
    assert not exc_info.value.retryable


async def test_429_exhausted_reports_status_and_retry_after() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, text="slow down", headers={"Retry-After": "3"})

    provider = _provider(httpx.MockTransport(handler), max_attempts=1)
    with pytest.raises(ProviderError, match="HTTP 429") as exc_info:
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert len(calls) == 1
    assert exc_info.value.status == 429
    assert exc_info.value.retryable
    assert exc_info.value.retry_after == 3.0


async def test_stream_raises_on_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="HTTP 401"):
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass


async def test_stream_raises_on_invalid_tool_arguments() -> None:
    body = (
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1",'
        '"function":{"name":"read","arguments":"not json"}}]}}]}\n'
        "data: [DONE]\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="invalid tool arguments"):
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass


async def test_stream_raises_on_sse_error_field() -> None:
    body = 'data: {"error":{"message":"quota exceeded"}}\n\ndata: [DONE]\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="quota exceeded") as exc_info:
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert not exc_info.value.retryable


async def test_http_error_body_is_redacted() -> None:
    body = '{"error":{"message":"bad api_key=secret123 sk-abcdefghijk Bearer abc.def"}}'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text=body)

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc_info:
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    message = str(exc_info.value)
    assert "api_key=***" in message
    assert "sk-***" in message
    assert "Bearer ***" in message
    assert "secret123" not in message


async def test_sse_error_message_is_redacted() -> None:
    body = 'data: {"error":{"message":"bad api_key=secret123"}}\n\ndata: [DONE]\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc_info:
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert "api_key=***" in str(exc_info.value)
    assert "secret123" not in str(exc_info.value)


async def test_stream_falls_back_without_stream_options() -> None:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return httpx.Response(400, text='{"error":{"message":"unknown field: stream_options"}}')
        body = (
            'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body)

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        )
    ]

    assert [event for event in events if isinstance(event, TextDelta)] == [TextDelta("ok")]
    assert isinstance(events[-1], ProviderDone)
    assert len(payloads) == 2
    assert "stream_options" in payloads[0]
    assert "stream_options" not in payloads[1]


async def test_stream_does_not_fallback_for_other_400() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, text='{"error":{"message":"bad request"}}')

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="bad request"):
        async for _ in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=CancelToken(),
        ):
            pass
    assert len(calls) == 1


def test_parse_chunk_rejects_invalid_payloads() -> None:
    with pytest.raises(ProviderError, match="invalid stream chunk"):
        parse_chunk("{not json")
    with pytest.raises(ProviderError, match="must be a JSON object"):
        parse_chunk("[1, 2]")


def test_accumulate_tool_delta_handles_partial_payloads() -> None:
    state: dict[int, dict[str, str]] = {}

    accumulate_tool_delta(state, "nope")
    accumulate_tool_delta(state, {"index": 0})
    accumulate_tool_delta(state, {"index": 1, "function": {}})
    accumulate_tool_delta(
        state,
        {"index": 2, "id": "c2", "function": {"name": "read", "arguments": "{}"}},
    )

    assert state[0] == {"id": "", "name": "", "arguments": ""}
    assert state[1] == {"id": "", "name": "", "arguments": ""}
    assert state[2] == {"id": "c2", "name": "read", "arguments": "{}"}


def test_parse_usage_requires_integer_tokens() -> None:
    assert parse_usage({"prompt_tokens": "1", "completion_tokens": 2}) is None
    assert parse_usage("nope") is None


def test_build_tool_call_rejects_non_object_arguments() -> None:
    with pytest.raises(ProviderError, match="must be an object"):
        build_tool_call(0, {"id": "c1", "name": "read", "arguments": "[1, 2]"})


async def test_parse_stream_skips_malformed_choices() -> None:
    async def lines() -> AsyncIterator[str]:
        yield 'data: {"choices":["bad"]}'
        yield 'data: {"choices":[{"delta":"bad"}]}'
        yield 'data: {"choices":[{"delta":{"tool_calls":["bad"]}}]}'
        yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
        yield "data: [DONE]"

    events = [event async for event in parse_stream(lines(), cancel=CancelToken())]

    assert [event for event in events if isinstance(event, TextDelta)] == [TextDelta("ok")]
    assert isinstance(events[-1], ProviderDone)


async def test_parse_stream_stops_when_cancelled_mid_stream() -> None:
    cancel = CancelToken()

    async def lines() -> AsyncIterator[str]:
        yield 'data: {"choices":[{"delta":{"content":"first"}}]}'
        cancel.cancel()
        yield 'data: {"choices":[{"delta":{"content":"second"}}]}'

    events = [event async for event in parse_stream(lines(), cancel=cancel)]

    assert [event for event in events if isinstance(event, TextDelta)] == [TextDelta("first")]
    assert isinstance(events[-1], ProviderDone)


async def test_retry_sleep_aborts_when_cancelled() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="unavailable")

    cancel = CancelToken()
    provider = OpenAICompatibleProvider(
        api_key="test-key",
        base_url="http://example.test/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=5.0),
    )

    async def cancel_soon() -> None:
        await asyncio.sleep(0.05)
        cancel.cancel()

    canceller = asyncio.create_task(cancel_soon())
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=cancel,
        )
    ]
    await canceller

    assert isinstance(events[-1], ProviderDone)
    assert len(calls) == 1


async def test_cancelled_token_stops_stream() -> None:
    cancel = CancelToken()
    cancel.cancel()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=SSE_BODY)

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="",
            tools=[],
            cancel=cancel,
        )
    ]
    assert not [event for event in events if isinstance(event, (TextDelta, ToolCallReady))]
