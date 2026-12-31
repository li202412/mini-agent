"""Events emitted by providers and by the agent loop."""

from __future__ import annotations

from dataclasses import dataclass

from mini_agent.messages import AssistantMessage, ToolCall, ToolResultMessage

# -- provider events ---------------------------------------------------------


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


ProviderEvent = TextDelta | ThinkingDelta | ToolCallReady | ProviderDone


# -- agent loop events -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssistantMessageDone:
    message: AssistantMessage


@dataclass(frozen=True, slots=True)
class ToolStarted:
    call: ToolCall


@dataclass(frozen=True, slots=True)
class ToolFinished:
    call: ToolCall
    result: ToolResultMessage


@dataclass(frozen=True, slots=True)
class TurnFinished:
    turn: int


@dataclass(frozen=True, slots=True)
class CompactionStarted:
    tokens_before: int


@dataclass(frozen=True, slots=True)
class CompactionFinished:
    tokens_before: int
    tokens_after: int
    removed: int


@dataclass(frozen=True, slots=True)
class AgentError:
    message: str


@dataclass(frozen=True, slots=True)
class AgentFinished:
    """Terminal event for one user prompt.

    ``stop_reason`` is one of ``completed``, ``cancelled``, ``max_turns``, ``error``.
    """

    stop_reason: str


AgentEvent = (
    TextDelta
    | ThinkingDelta
    | AssistantMessageDone
    | ToolStarted
    | ToolFinished
    | TurnFinished
    | CompactionStarted
    | CompactionFinished
    | AgentError
    | AgentFinished
)
