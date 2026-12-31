"""Events emitted by model providers while streaming one response."""

from __future__ import annotations

from dataclasses import dataclass

from mini_agent.messages import ToolCall
from mini_agent.usage import Usage


@dataclass(frozen=True, slots=True)
class TextDelta:
    """A chunk of assistant text."""

    text: str


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    """A chunk of model reasoning text, when the provider exposes it."""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallReady:
    """A fully assembled tool call."""

    tool_call: ToolCall


@dataclass(frozen=True, slots=True)
class ProviderDone:
    """The provider finished one response."""

    finish_reason: str = "stop"
    usage: Usage | None = None


ProviderEvent = TextDelta | ThinkingDelta | ToolCallReady | ProviderDone
