"""Model provider protocol, OpenAI-compatible streaming provider, and a test fake."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
)
from mini_agent.messages import Message, ToolCall, to_openai_messages


class ProviderError(RuntimeError):
    """Raised when a provider request fails or returns an unusable stream."""


class Provider(Protocol):
    def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
    ) -> AsyncIterator[ProviderEvent]: ...


class OpenAICompatibleProvider:
    """Stream chat completions from any OpenAI-compatible endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._transport = transport

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
    ) -> AsyncIterator[ProviderEvent]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages, system_prompt),
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        client = httpx.AsyncClient(timeout=self.timeout, transport=self._transport)
        try:
            async with client.stream(
                "POST",
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise ProviderError(f"HTTP {response.status_code}: {body[:500]}")

                tool_state: dict[int, dict[str, str]] = {}
                finish_reason = "stop"
                async for raw_line in response.aiter_lines():
                    if cancel.cancelled:
                        break
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if data == "[DONE]":
                        break
                    chunk = _parse_chunk(data)
                    choices = chunk.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        continue
                    if isinstance(choice.get("finish_reason"), str):
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(reasoning, str) and reasoning:
                        yield ThinkingDelta(reasoning)
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        yield TextDelta(content)
                    for tool_delta in delta.get("tool_calls") or []:
                        _accumulate_tool_delta(tool_state, tool_delta)

                if not cancel.cancelled:
                    for index in sorted(tool_state):
                        yield ToolCallReady(_build_tool_call(index, tool_state[index]))
                yield ProviderDone(finish_reason=finish_reason)
        except httpx.HTTPError as exc:
            raise ProviderError(f"request failed: {exc}") from exc
        finally:
            await client.aclose()


def _parse_chunk(data: str) -> dict[str, Any]:
    try:
        chunk = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"invalid stream chunk: {data[:200]}") from exc
    if not isinstance(chunk, dict):
        raise ProviderError("stream chunk must be a JSON object")
    return chunk


def _accumulate_tool_delta(state: dict[int, dict[str, str]], tool_delta: object) -> None:
    if not isinstance(tool_delta, dict):
        return
    raw_index = tool_delta.get("index", 0)
    index = raw_index if isinstance(raw_index, int) else 0
    entry = state.setdefault(index, {"id": "", "name": "", "arguments": ""})
    if isinstance(tool_delta.get("id"), str) and tool_delta["id"]:
        entry["id"] = tool_delta["id"]
    function = tool_delta.get("function")
    if isinstance(function, dict):
        if isinstance(function.get("name"), str) and function["name"]:
            entry["name"] += function["name"]
        if isinstance(function.get("arguments"), str) and function["arguments"]:
            entry["arguments"] += function["arguments"]


def _build_tool_call(index: int, entry: dict[str, str]) -> ToolCall:
    name = entry["name"]
    raw_arguments = entry["arguments"] or "{}"
    try:
        arguments = json.loads(raw_arguments)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"invalid tool arguments for {name or 'unknown tool'}: {exc}") from exc
    if not isinstance(arguments, dict):
        raise ProviderError(f"tool arguments for {name or 'unknown tool'} must be an object")
    return ToolCall(id=entry["id"] or f"call_{index}", name=name, arguments=arguments)


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """Snapshot of one call made to :class:`FakeProvider`."""

    messages: list[Message]
    system_prompt: str
    tools: list[dict[str, Any]]


@dataclass
class FakeProvider:
    """Deterministic provider that replays scripted event batches."""

    script: list[Sequence[ProviderEvent]] = field(default_factory=list)
    requests: list[ProviderRequest] = field(default_factory=list)

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
    ) -> AsyncIterator[ProviderEvent]:
        self.requests.append(
            ProviderRequest(messages=list(messages), system_prompt=system_prompt, tools=tools)
        )
        batch = list(self.script.pop(0)) if self.script else [ProviderDone()]
        for event in batch:
            if cancel.cancelled:
                break
            yield event
