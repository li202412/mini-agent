"""Parse OpenAI-compatible SSE streams into normalized provider events."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from mini_agent.cancel import CancelToken
from mini_agent.messages import ToolCall
from mini_agent.provider_events import (
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
)
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.redact import redact_secrets


def parse_sse_data(raw_line: str) -> str | None:
    """Return the payload of one SSE ``data:`` line, or ``None`` to skip it."""
    line = raw_line.strip()
    if not line or not line.startswith("data:"):
        return None
    return line[len("data:") :].strip()


def parse_chunk(data: str) -> dict[str, Any]:
    try:
        chunk = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"invalid stream chunk: {data[:200]}") from exc
    if not isinstance(chunk, dict):
        raise ProviderError("stream chunk must be a JSON object")
    return chunk


def accumulate_tool_delta(state: dict[int, dict[str, str]], tool_delta: object) -> None:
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


def parse_usage(raw: object) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    input_tokens = raw.get("prompt_tokens")
    output_tokens = raw.get("completion_tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return None
    return Usage(input_tokens=input_tokens, output_tokens=output_tokens)


def build_tool_call(index: int, entry: dict[str, str]) -> ToolCall:
    name = entry["name"]
    raw_arguments = entry["arguments"] or "{}"
    try:
        arguments = json.loads(raw_arguments)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"invalid tool arguments for {name or 'unknown tool'}: {exc}") from exc
    if not isinstance(arguments, dict):
        raise ProviderError(f"tool arguments for {name or 'unknown tool'} must be an object")
    return ToolCall(id=entry["id"] or f"call_{index}", name=name, arguments=arguments)


async def parse_stream(
    lines: AsyncIterator[str],
    *,
    cancel: CancelToken,
) -> AsyncIterator[ProviderEvent]:
    """Turn an OpenAI SSE line stream into provider events."""
    tool_state: dict[int, dict[str, str]] = {}
    finish_reason = "stop"
    usage: Usage | None = None
    async for raw_line in lines:
        if cancel.cancelled:
            break
        data = parse_sse_data(raw_line)
        if data is None:
            continue
        if data == "[DONE]":
            break
        chunk = parse_chunk(data)
        error = chunk.get("error")
        if error is not None:
            if isinstance(error, dict):
                message = str(error.get("message") or error)
                code = error.get("code") or error.get("type")
                prefix = f"stream error ({code})" if code else "stream error"
            else:
                message = str(error)
                prefix = "stream error"
            raise ProviderError(f"{prefix}: {redact_secrets(message)}", retryable=False)
        usage = parse_usage(chunk.get("usage")) or usage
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
            accumulate_tool_delta(tool_state, tool_delta)

    if not cancel.cancelled:
        for index in sorted(tool_state):
            yield ToolCallReady(build_tool_call(index, tool_state[index]))
    yield ProviderDone(finish_reason=finish_reason, usage=usage)
