"""Contract tests for the provider-neutral event and message shapes.

Frontends, providers, and persisted sessions all meet at these types. The
tests pin field names, defaults, and wire formats so a change that breaks an
existing consumer fails here instead of silently corrupting sessions.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any, get_args, get_origin

import pytest

from mini_agent import events as agent_events
from mini_agent import provider_events
from mini_agent.messages import (
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
    message_from_dict,
    message_to_dict,
)
from mini_agent.usage import Usage


def _field_names(cls: type[Any]) -> list[str]:
    return [item.name for item in fields(cls)]


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (provider_events.TextDelta, ["text"]),
        (provider_events.ThinkingDelta, ["text"]),
        (provider_events.ToolCallReady, ["tool_call"]),
        (provider_events.ProviderDone, ["finish_reason", "usage"]),
    ],
)
def test_provider_event_fields(cls: type[Any], expected: list[str]) -> None:
    assert _field_names(cls) == expected


def test_provider_done_defaults() -> None:
    assert provider_events.ProviderDone() == provider_events.ProviderDone(
        finish_reason="stop", usage=None
    )


def test_agent_event_union_covers_expected_events() -> None:
    assert get_origin(agent_events.AgentEvent) is not None
    members = set(get_args(agent_events.AgentEvent))
    assert members == {
        provider_events.TextDelta,
        provider_events.ThinkingDelta,
        agent_events.AssistantMessageDone,
        agent_events.ToolStarted,
        agent_events.ToolFinished,
        agent_events.TurnFinished,
        agent_events.CompactionStarted,
        agent_events.CompactionFinished,
        agent_events.SubagentStarted,
        agent_events.SubagentFinished,
        agent_events.AgentError,
        agent_events.AgentFinished,
    }


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (agent_events.AssistantMessageDone, ["message"]),
        (agent_events.ToolStarted, ["call"]),
        (agent_events.ToolFinished, ["call", "result"]),
        (agent_events.TurnFinished, ["turn", "usage"]),
        (agent_events.CompactionStarted, ["tokens_before"]),
        (agent_events.CompactionFinished, ["tokens_before", "tokens_after", "removed"]),
        (agent_events.SubagentStarted, ["agent", "task"]),
        (agent_events.SubagentFinished, ["agent", "ok", "summary", "turns"]),
        (agent_events.AgentError, ["message", "kind"]),
        (agent_events.AgentFinished, ["stop_reason", "finish_reason"]),
    ],
)
def test_agent_event_fields(cls: type[Any], expected: list[str]) -> None:
    assert _field_names(cls) == expected


def test_turn_finished_and_error_defaults_are_stable() -> None:
    assert agent_events.TurnFinished(1) == agent_events.TurnFinished(1, usage=None)
    error = agent_events.AgentError("boom")
    assert error.message == "boom"
    assert error.kind is None
    finished = agent_events.AgentFinished("completed")
    assert finished.finish_reason is None


def test_user_and_tool_message_wire_format_is_stable() -> None:
    assert message_to_dict(UserMessage(content="hi")) == {"role": "user", "content": "hi"}
    tool = ToolResultMessage(tool_call_id="c1", name="read", content="body", is_error=True)
    assert message_to_dict(tool) == {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "read",
        "content": "body",
        "is_error": True,
    }
    assert message_from_dict(message_to_dict(tool)) == tool


def test_assistant_message_wire_format_keeps_optional_fields_optional() -> None:
    plain = {"role": "assistant", "content": "hi", "tool_calls": []}
    assert message_to_dict(AssistantMessage(content="hi")) == plain
    assert message_from_dict(plain) == AssistantMessage(content="hi")

    with_call = AssistantMessage(
        content="",
        tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a"})],
    )
    payload = message_to_dict(with_call)
    assert payload["tool_calls"] == [{"id": "c1", "name": "read", "arguments": {"path": "a"}}]
    restored = message_from_dict(payload)
    assert isinstance(restored, AssistantMessage)
    assert restored.tool_calls == with_call.tool_calls


def test_usage_contract() -> None:
    usage = Usage(input_tokens=3, output_tokens=4)
    assert usage.total == 7
    assert usage + Usage(1, 1) == Usage(4, 5)
    defaults = Usage()
    assert defaults.input_tokens == 0
    assert defaults.output_tokens == 0
