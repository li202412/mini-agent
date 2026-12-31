"""Repair tool call/result pairs so a conversation stays valid for the model."""

from __future__ import annotations

from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolResultMessage,
)


def repair_tool_history(messages: list[Message]) -> list[Message]:
    """Return a history where every tool call has a matching tool result.

    Orphan tool results are dropped and interrupted calls get a synthetic
    error result, keeping the history valid for the next model request.
    """
    repaired: list[Message] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        index += 1
        if isinstance(message, ToolResultMessage):
            continue
        repaired.append(message)
        if not isinstance(message, AssistantMessage) or not message.tool_calls:
            continue
        expected = {call.id: call for call in message.tool_calls}
        seen: set[str] = set()
        while index < len(messages):
            candidate = messages[index]
            if not isinstance(candidate, ToolResultMessage):
                break
            index += 1
            if candidate.tool_call_id in expected and candidate.tool_call_id not in seen:
                repaired.append(candidate)
                seen.add(candidate.tool_call_id)
        for call in message.tool_calls:
            if call.id not in seen:
                repaired.append(
                    ToolResultMessage(
                        tool_call_id=call.id,
                        name=call.name,
                        content="Tool execution was interrupted.",
                        is_error=True,
                    )
                )
    return repaired
