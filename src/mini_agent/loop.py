"""The agent loop: stream a model reply, run tools, repeat until done."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

from mini_agent.cancel import CancelToken
from mini_agent.compaction import (
    CompactionError,
    compact_history,
    estimate_history_tokens,
    needs_compaction,
)
from mini_agent.config import Settings
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    AssistantMessageDone,
    CompactionFinished,
    CompactionStarted,
    ProviderDone,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
    ToolFinished,
    ToolStarted,
    TurnFinished,
)
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider import Provider, ProviderError
from mini_agent.tools import ToolContext, ToolRegistry, ToolResult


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


async def run_turn(
    prompt: str,
    *,
    history: list[Message],
    provider: Provider,
    tools: ToolRegistry,
    settings: Settings,
    cancel: CancelToken,
    on_message: Callable[[Message], None] | None = None,
) -> AsyncIterator[AgentEvent]:
    """Run one user prompt through the model/tool loop, yielding events.

    Messages are appended to ``history`` as they are produced and passed to
    ``on_message`` so a frontend can persist them incrementally.
    """

    def record(message: Message) -> None:
        history.append(message)
        if on_message is not None:
            on_message(message)

    record(UserMessage(content=prompt))
    for turn in range(1, settings.max_turns + 1):
        if cancel.cancelled:
            yield AgentFinished("cancelled")
            return

        if needs_compaction(history, settings=settings, tools=tools.schemas()):
            yield CompactionStarted(tokens_before=estimate_history_tokens(history))
            try:
                compacted = await compact_history(
                    history, provider=provider, settings=settings, cancel=cancel
                )
            except (ProviderError, CompactionError) as exc:
                yield AgentError(f"compaction failed: {exc}")
                compacted = None
            if compacted is not None:
                history[:] = compacted.messages
                yield CompactionFinished(
                    tokens_before=compacted.tokens_before,
                    tokens_after=compacted.tokens_after,
                    removed=compacted.removed,
                )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        try:
            async for event in provider.stream(
                history,
                system_prompt=settings.system_prompt,
                tools=tools.schemas(),
                cancel=cancel,
            ):
                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                    yield event
                elif isinstance(event, ThinkingDelta):
                    yield event
                elif isinstance(event, ToolCallReady):
                    tool_calls.append(event.tool_call)
                elif isinstance(event, ProviderDone):
                    continue
        except ProviderError as exc:
            yield AgentError(str(exc))
            yield AgentFinished("error")
            return

        if cancel.cancelled:
            partial = "".join(text_parts)
            if partial:
                message = AssistantMessage(content=partial)
                record(message)
                yield AssistantMessageDone(message)
            yield AgentFinished("cancelled")
            return

        assistant = AssistantMessage(content="".join(text_parts), tool_calls=tool_calls)
        record(assistant)
        yield AssistantMessageDone(assistant)

        if not tool_calls:
            yield TurnFinished(turn)
            yield AgentFinished("completed")
            return

        for call in tool_calls:
            if cancel.cancelled:
                result = ToolResultMessage(
                    tool_call_id=call.id,
                    name=call.name,
                    content="Cancelled before execution.",
                    is_error=True,
                )
            else:
                yield ToolStarted(call)
                result = await _execute_tool(call, tools, settings, cancel)
            record(result)
            yield ToolFinished(call=call, result=result)

        yield TurnFinished(turn)
        if cancel.cancelled:
            yield AgentFinished("cancelled")
            return

    yield AgentFinished("max_turns")


async def _execute_tool(
    call: ToolCall,
    tools: ToolRegistry,
    settings: Settings,
    cancel: CancelToken,
) -> ToolResultMessage:
    tool = tools.get(call.name)
    if tool is None:
        return ToolResultMessage(
            tool_call_id=call.id,
            name=call.name,
            content=f"Unknown tool: {call.name}",
            is_error=True,
        )

    ctx = ToolContext(workspace=settings.workspace, cancel=cancel)
    task = asyncio.create_task(tool.run(call.arguments, ctx))
    cancel_wait = asyncio.create_task(cancel.wait())
    try:
        done, pending = await asyncio.wait({task, cancel_wait}, return_when=asyncio.FIRST_COMPLETED)
        for pending_task in pending:
            pending_task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if task in done:
            result = task.result()
        else:
            result = ToolResult(content="Cancelled by user.", is_error=True)
    except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
        result = ToolResult(content=f"Tool error: {exc}", is_error=True)
    finally:
        if not cancel_wait.done():
            cancel_wait.cancel()
    return ToolResultMessage(
        tool_call_id=call.id,
        name=call.name,
        content=result.content,
        is_error=result.is_error,
    )
