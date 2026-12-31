import json

import httpx
import pytest

from mini_agent.cancel import CancelToken
from mini_agent.messages import UserMessage
from mini_agent.provider_events import ProviderDone, TextDelta, ThinkingDelta, ToolCallReady
from mini_ai.errors import ProviderError
from mini_ai.openai_compatible import OpenAICompatibleProvider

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


def _provider(transport: httpx.MockTransport) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        api_key="test-key",
        base_url="http://example.test/v1",
        model="test-model",
        transport=transport,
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
