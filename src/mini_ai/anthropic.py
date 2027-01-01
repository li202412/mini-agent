"""Native Anthropic Messages API provider (streaming, tool calls, retries, usage)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from mini_agent.cancel import CancelToken
from mini_agent.messages import AssistantMessage, Message, ToolCall, UserMessage
from mini_agent.provider_events import (
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
)
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.http import build_client as build_client
from mini_ai.openai_compatible import is_context_overflow
from mini_ai.redact import redact_secrets
from mini_ai.retry import RetryPolicy, parse_retry_after, retry_delay, sleep_cancellable
from mini_ai.stream import parse_chunk, parse_sse_data

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"
DEFAULT_MAX_TOKENS = 8192

_RETRYABLE_ERROR_TYPES = frozenset({"overloaded_error", "api_error", "rate_limit_error"})


def to_anthropic_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert history into Anthropic user/assistant content-block messages.

    Consecutive messages of the same role are merged into one turn so the list
    alternates cleanly and parallel tool results stay in one user turn.
    """
    turns: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, UserMessage):
            role = "user"
            blocks: list[dict[str, Any]] = [{"type": "text", "text": message.content}]
        elif isinstance(message, AssistantMessage):
            role = "assistant"
            blocks = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            for call in message.tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.name,
                        "input": call.arguments,
                    }
                )
            if not blocks:
                blocks.append({"type": "text", "text": "(empty)"})
        else:
            role = "user"
            result_block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id,
                "content": message.content,
            }
            if message.is_error:
                result_block["is_error"] = True
            blocks = [result_block]
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    return turns


def to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI function tool schemas into Anthropic tool definitions."""
    converted: list[dict[str, Any]] = []
    for tool in tools:
        function = tool.get("function")
        if isinstance(function, dict):
            converted.append(
                {
                    "name": function.get("name", ""),
                    "description": function.get("description", ""),
                    "input_schema": function.get("parameters", {"type": "object"}),
                }
            )
        else:
            converted.append(dict(tool))
    return converted


def map_stop_reason(reason: str | None) -> str:
    """Map Anthropic ``stop_reason`` values onto the kernel's finish reasons."""
    if reason == "max_tokens":
        return "length"
    if reason == "tool_use":
        return "tool_calls"
    return "stop"


def _build_anthropic_tool(entry: dict[str, Any]) -> ToolCall:
    name = entry["name"]
    raw_json = entry["json"].strip()
    if raw_json:
        try:
            arguments = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ProviderError(
                f"invalid tool arguments for {name or 'unknown tool'}: {exc}"
            ) from exc
    else:
        arguments = entry["input"]
    if not isinstance(arguments, dict):
        raise ProviderError(f"tool arguments for {name or 'unknown tool'} must be an object")
    return ToolCall(id=entry["id"], name=name, arguments=arguments)


async def parse_anthropic_stream(
    lines: AsyncIterator[str],
    *,
    cancel: CancelToken,
) -> AsyncIterator[ProviderEvent]:
    """Parse Anthropic Messages SSE lines into normalized provider events."""
    tools: dict[int, dict[str, Any]] = {}
    emitted: set[int] = set()
    input_tokens = 0
    output_tokens = 0
    has_usage = False
    finish_reason = "stop"

    def update_usage(raw: object) -> None:
        nonlocal input_tokens, output_tokens, has_usage
        if not isinstance(raw, dict):
            return
        raw_input = raw.get("input_tokens")
        cache_read = raw.get("cache_read_input_tokens")
        cache_creation = raw.get("cache_creation_input_tokens")
        raw_output = raw.get("output_tokens")
        if isinstance(raw_input, int) and not isinstance(raw_input, bool):
            # Include cached tokens in input_tokens so anchored context sizing is not
            # under-counted when prompt caching hits.
            input_tokens = (
                raw_input
                + (
                    cache_read
                    if isinstance(cache_read, int) and not isinstance(cache_read, bool)
                    else 0
                )
                + (
                    cache_creation
                    if isinstance(cache_creation, int) and not isinstance(cache_creation, bool)
                    else 0
                )
            )
            has_usage = True
        if isinstance(raw_output, int) and not isinstance(raw_output, bool):
            output_tokens = raw_output
            has_usage = True

    async for raw_line in lines:
        if cancel.cancelled:
            break
        data = parse_sse_data(raw_line)
        if data is None or data == "[DONE]":
            continue
        payload = parse_chunk(data)
        kind = payload.get("type")
        if kind == "error":
            error = payload.get("error")
            if isinstance(error, dict):
                error_type = str(error.get("type") or "unknown")
                err_message = str(error.get("message") or error)
            else:
                error_type = "unknown"
                err_message = str(error)
            raise ProviderError(
                f"stream error ({error_type}): {redact_secrets(err_message)}",
                retryable=error_type in _RETRYABLE_ERROR_TYPES,
                kind="context_overflow" if is_context_overflow(400, err_message) else None,
            )
        if kind == "message_start":
            msg_obj = payload.get("message")
            if isinstance(msg_obj, dict):
                update_usage(msg_obj.get("usage"))
        elif kind == "content_block_start":
            index_raw = payload.get("index")
            index = (
                index_raw if isinstance(index_raw, int) and not isinstance(index_raw, bool) else 0
            )
            block = payload.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use":
                initial_input = block.get("input")
                tools[index] = {
                    "id": str(block.get("id") or f"toolu_{index}"),
                    "name": str(block.get("name") or ""),
                    "json": "",
                    "input": initial_input if isinstance(initial_input, dict) else {},
                }
        elif kind == "content_block_delta":
            index_raw = payload.get("index")
            index = (
                index_raw if isinstance(index_raw, int) and not isinstance(index_raw, bool) else 0
            )
            delta = payload.get("delta")
            if not isinstance(delta, dict):
                continue
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    yield TextDelta(text)
            elif delta_type == "thinking_delta":
                thinking = delta.get("thinking")
                if isinstance(thinking, str) and thinking:
                    yield ThinkingDelta(thinking)
            elif delta_type == "input_json_delta" and index in tools:
                partial = delta.get("partial_json")
                if isinstance(partial, str):
                    tools[index]["json"] += partial
        elif kind == "content_block_stop":
            index_raw = payload.get("index")
            index = (
                index_raw if isinstance(index_raw, int) and not isinstance(index_raw, bool) else 0
            )
            if index in tools and index not in emitted:
                emitted.add(index)
                yield ToolCallReady(_build_anthropic_tool(tools[index]))
        elif kind == "message_delta":
            delta = payload.get("delta")
            if isinstance(delta, dict):
                stop_reason = delta.get("stop_reason")
                if isinstance(stop_reason, str) and stop_reason:
                    finish_reason = map_stop_reason(stop_reason)
            update_usage(payload.get("usage"))
        elif kind == "message_stop":
            break

    if not cancel.cancelled:
        for index in sorted(tools):
            if index not in emitted:
                emitted.add(index)
                yield ToolCallReady(_build_anthropic_tool(tools[index]))
    usage = Usage(input_tokens=input_tokens, output_tokens=output_tokens) if has_usage else None
    yield ProviderDone(finish_reason=finish_reason, usage=usage)


class AnthropicProvider:
    """Stream Anthropic Messages completions (Claude or compatible endpoints)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        model: str = DEFAULT_ANTHROPIC_MODEL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self.retry = retry or RetryPolicy()

    def _endpoint(self) -> str:
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/messages"
        return f"{self.base_url}/v1/messages"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
        }
        if self.api_key:
            headers["x-api-key"] = self.api_key
        return headers

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_client(timeout=self.timeout, transport=self._transport)
        return self._client

    async def aclose(self) -> None:
        """Close the shared HTTP client, if one has been created."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
        cache_key: str | None = None,
    ) -> AsyncIterator[ProviderEvent]:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": to_anthropic_messages(messages),
            "stream": True,
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = to_anthropic_tools(tools)

        attempt = 0
        while True:
            attempt += 1
            emitted = False
            try:
                async for event in self._stream_once(payload, cancel):
                    emitted = True
                    yield event
                return
            except ProviderError as exc:
                if (
                    cancel.cancelled
                    or not exc.retryable
                    or emitted
                    or attempt >= self.retry.max_attempts
                ):
                    raise
                delay = retry_delay(attempt, self.retry, exc.retry_after)
                if not await sleep_cancellable(delay, cancel):
                    yield ProviderDone()
                    return

    async def _stream_once(
        self,
        payload: dict[str, Any],
        cancel: CancelToken,
    ) -> AsyncIterator[ProviderEvent]:
        client = self._get_client()
        try:
            async with client.stream(
                "POST",
                self._endpoint(),
                json=payload,
                headers=self._headers(),
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise self._http_error(response, body)
                async for event in parse_anthropic_stream(response.aiter_lines(), cancel=cancel):
                    yield event
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"request failed ({type(exc).__name__}): {redact_secrets(str(exc))}",
                retryable=True,
            ) from exc

    def _http_error(self, response: httpx.Response, body: str) -> ProviderError:
        status = response.status_code
        retryable = status in self.retry.retryable_status or status == 529
        retry_after = parse_retry_after(response.headers.get("Retry-After")) if retryable else None
        reason = f" {response.reason_phrase}" if response.reason_phrase else ""
        return ProviderError(
            f"HTTP {status}{reason}: {redact_secrets(body)[:500]}",
            status=status,
            retryable=retryable,
            retry_after=retry_after,
            kind="context_overflow" if is_context_overflow(status, body) else None,
        )
