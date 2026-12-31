"""Events emitted by the agent loop and consumed by frontends."""

from __future__ import annotations

from dataclasses import dataclass

from mini_agent.messages import AssistantMessage, ToolCall, ToolResultMessage
from mini_agent.provider_events import TextDelta, ThinkingDelta
from mini_agent.usage import Usage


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
    usage: Usage | None = None


@dataclass(frozen=True, slots=True)
class CompactionStarted:
    tokens_before: int


@dataclass(frozen=True, slots=True)
class CompactionFinished:
    tokens_before: int
    tokens_after: int
    removed: int


@dataclass(frozen=True, slots=True)
class SubagentStarted:
    agent: str
    task: str


@dataclass(frozen=True, slots=True)
class SubagentFinished:
    agent: str
    ok: bool
    summary: str
    turns: int


@dataclass(frozen=True, slots=True)
class AgentError:
    message: str
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class AgentFinished:
    """Terminal event for one user prompt.

    ``stop_reason`` is one of ``completed``, ``cancelled``, ``max_turns``, ``error``.
    ``finish_reason`` mirrors the provider's final ``finish_reason`` when completed.
    """

    stop_reason: str
    finish_reason: str | None = None


AgentEvent = (
    TextDelta
    | ThinkingDelta
    | AssistantMessageDone
    | ToolStarted
    | ToolFinished
    | TurnFinished
    | CompactionStarted
    | CompactionFinished
    | SubagentStarted
    | SubagentFinished
    | AgentError
    | AgentFinished
)
