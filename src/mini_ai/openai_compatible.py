"""OpenAI-compatible chat-completions provider with retries and usage."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from mini_agent.cancel import CancelToken
from mini_agent.messages import AssistantMessage, Message, UserMessage
from mini_agent.provider_events import ProviderDone, ProviderEvent
from mini_ai.errors import ProviderError
from mini_ai.http import build_client, build_headers
from mini_ai.redact import redact_secrets
from mini_ai.retry import RetryPolicy, parse_retry_after, retry_delay, sleep_cancellable
from mini_ai.stream import parse_stream

CONTEXT_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "context length",
    "maximum context length",
    "context window",
    "prompt is too long",
    "too many tokens",
    "reduce the length of the messages",
    "input is too long",
)


def is_context_overflow(status: int | None, body: str) -> bool:
    """Whether an HTTP error body reports an exhausted context window."""
    if status not in {400, 413}:
        return False
    lowered = body.lower()
    return any(marker in lowered for marker in CONTEXT_OVERFLOW_MARKERS)


def to_openai_messages(messages: list[Message], system_prompt: str) -> list[dict[str, Any]]:
    """Convert history to the OpenAI chat-completions message list."""
    payload: list[dict[str, Any]] = []
    if system_prompt:
        payload.append({"role": "system", "content": system_prompt})
    for message in messages:
        if isinstance(message, UserMessage):
            payload.append({"role": "user", "content": message.content})
        elif isinstance(message, AssistantMessage):
            entry: dict[str, Any] = {"role": "assistant", "content": message.content or None}
            if message.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for call in message.tool_calls
                ]
            payload.append(entry)
        else:
            payload.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message.content,
                }
            )
    return payload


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
        retry: RetryPolicy | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self.retry = retry or RetryPolicy()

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
            "messages": to_openai_messages(messages, system_prompt),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
        if cache_key:
            payload["prompt_cache_key"] = cache_key[:64]

        attempt = 0
        fallback_allowed = True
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
                    fallback_allowed
                    and exc.status in {400, 422}
                    and "stream_options" in str(exc).lower()
                    and "stream_options" in payload
                ):
                    payload = {
                        key: value for key, value in payload.items() if key != "stream_options"
                    }
                    fallback_allowed = False
                    attempt -= 1
                    continue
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
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=build_headers(self.api_key),
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise self._http_error(response, body)
                async for event in parse_stream(response.aiter_lines(), cancel=cancel):
                    yield event
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"request failed ({type(exc).__name__}): {redact_secrets(str(exc))}",
                retryable=True,
            ) from exc

    def _http_error(self, response: httpx.Response, body: str) -> ProviderError:
        status = response.status_code
        retryable = status in self.retry.retryable_status
        retry_after = parse_retry_after(response.headers.get("Retry-After")) if retryable else None
        reason = f" {response.reason_phrase}" if response.reason_phrase else ""
        return ProviderError(
            f"HTTP {status}{reason}: {redact_secrets(body)[:500]}",
            status=status,
            retryable=retryable,
            retry_after=retry_after,
            kind="context_overflow" if is_context_overflow(status, body) else None,
        )
