"""Conversation message models and JSON serialization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypeGuard, cast


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolCall:
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            arguments=cast(dict[str, Any], data.get("arguments", {})),
        )


@dataclass(slots=True)
class UserMessage:
    content: str
    role: Literal["user"] = "user"


@dataclass(frozen=True, slots=True)
class ResponseTiming:
    """Monotonic timings for one model response, in milliseconds."""

    time_to_first_output_ms: int
    total_duration_ms: int

    def to_dict(self) -> dict[str, int]:
        return {
            "time_to_first_output_ms": self.time_to_first_output_ms,
            "total_duration_ms": self.total_duration_ms,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResponseTiming | None:
        first = data.get("time_to_first_output_ms")
        total = data.get("total_duration_ms")
        if not _is_number(first) or not _is_number(total):
            return None
        return cls(
            time_to_first_output_ms=max(0, round(first)),
            total_duration_ms=max(0, round(total)),
        )


def _is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(slots=True)
class AssistantMessage:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    role: Literal["assistant"] = "assistant"
    timing: ResponseTiming | None = field(default=None, compare=False)


@dataclass(slots=True)
class ToolResultMessage:
    tool_call_id: str
    name: str
    content: str
    is_error: bool = False
    role: Literal["tool"] = "tool"


Message = UserMessage | AssistantMessage | ToolResultMessage


def message_to_dict(message: Message) -> dict[str, Any]:
    """Serialize a message to a JSON-friendly dictionary."""
    if isinstance(message, UserMessage):
        return {"role": "user", "content": message.content}
    if isinstance(message, AssistantMessage):
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": message.content,
            "tool_calls": [call.to_dict() for call in message.tool_calls],
        }
        if message.timing is not None:
            payload["timing"] = message.timing.to_dict()
        return payload
    return {
        "role": "tool",
        "tool_call_id": message.tool_call_id,
        "name": message.name,
        "content": message.content,
        "is_error": message.is_error,
    }


def message_from_dict(data: dict[str, Any]) -> Message:
    """Rebuild a message from :func:`message_to_dict` output."""
    role = data.get("role")
    if role == "user":
        return UserMessage(content=str(data.get("content", "")))
    if role == "assistant":
        calls = [ToolCall.from_dict(item) for item in data.get("tool_calls", [])]
        raw_timing = data.get("timing")
        timing = ResponseTiming.from_dict(raw_timing) if isinstance(raw_timing, dict) else None
        return AssistantMessage(
            content=str(data.get("content", "")), tool_calls=calls, timing=timing
        )
    if role == "tool":
        return ToolResultMessage(
            tool_call_id=str(data["tool_call_id"]),
            name=str(data.get("name", "")),
            content=str(data.get("content", "")),
            is_error=bool(data.get("is_error", False)),
        )
    raise ValueError(f"unknown message role: {role!r}")
