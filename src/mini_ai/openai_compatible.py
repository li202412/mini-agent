"""OpenAI-compatible chat-completions provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from mini_agent.cancel import CancelToken
from mini_agent.messages import AssistantMessage, Message, UserMessage
from mini_agent.provider import ProviderError
from mini_agent.provider_events import ProviderEvent
from mini_ai.http import build_client, build_headers
from mini_ai.stream import parse_stream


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

        client = build_client(timeout=self.timeout, transport=self._transport)
        try:
            async with client.stream(
                "POST",
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=build_headers(self.api_key),
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise ProviderError(f"HTTP {response.status_code}: {body[:500]}")
                async for event in parse_stream(response.aiter_lines(), cancel=cancel):
                    yield event
        except httpx.HTTPError as exc:
            raise ProviderError(f"request failed: {exc}") from exc
        finally:
            await client.aclose()
