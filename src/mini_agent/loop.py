"""The pure agent loop: stream a model reply, run tools, repeat until done."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    AssistantMessageDone,
    ToolFinished,
    ToolStarted,
    TurnFinished,
)
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
)
from mini_agent.provider import ModelProvider, ProviderError
from mini_agent.provider_events import (
    ProviderDone,
    TextDelta,
    ThinkingDelta,
    ToolCallReady,
)
from mini_agent.tools import AgentToolResult, ToolContext, ToolRegistry
from mini_agent.usage import Usage

BeforeToolCall = Callable[[ToolCall], Awaitable[str | None]]
MessageSource = Callable[[], list[Message]]


async def run_agent_loop(
    *,
    provider: ModelProvider,
    messages: list[Message],
    system_prompt: str,
    tools: ToolRegistry,
    workspace: Path,
    max_turns: int,
    cancel: CancelToken,
    get_steering_messages: MessageSource | None = None,
    get_follow_up_messages: MessageSource | None = None,
    on_message: Callable[[Message], None] | None = None,
    before_tool_call: BeforeToolCall | None = None,
) -> AsyncIterator[AgentEvent]:
    """Run the model/tool loop for the current conversation state.

    The caller is responsible for appending the initial user message to
    ``messages``. Messages produced by the loop are appended in place and
    passed to ``on_message`` so a frontend can persist them incrementally.
    The loop knows nothing about sessions, compaction, or approvals: those are
    injected through the callbacks and hooks above.
    """

    def record(message: Message) -> None:
        messages.append(message)
        if on_message is not None:
            on_message(message)

    turn = 0
    while turn < max_turns:
        if cancel.cancelled:
            yield AgentFinished("cancelled")
            return

        if get_steering_messages is not None:
            for message in get_steering_messages():
                record(message)

        turn += 1
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        usage: Usage | None = None
        try:
            async for event in provider.stream(
                messages,
                system_prompt=system_prompt,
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
                    if event.usage is not None:
                        usage = event.usage if usage is None else usage + event.usage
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
            if get_follow_up_messages is not None:
                follow_ups = get_follow_up_messages()
                if follow_ups:
                    for message in follow_ups:
                        record(message)
                    yield TurnFinished(turn, usage=usage)
                    continue
            yield TurnFinished(turn, usage=usage)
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
                result = ToolResultMessage(
                    tool_call_id=call.id,
                    name=call.name,
                    content="Tool produced no result.",
                    is_error=True,
                )
                async for item in _execute_tool(
                    call,
                    tools=tools,
                    workspace=workspace,
                    cancel=cancel,
                    before_tool_call=before_tool_call,
                ):
                    if isinstance(item, ToolResultMessage):
                        result = item
                    else:
                        yield item
            record(result)
            yield ToolFinished(call=call, result=result)

        yield TurnFinished(turn, usage=usage)
        if cancel.cancelled:
            yield AgentFinished("cancelled")
            return

    yield AgentFinished("max_turns")


async def _execute_tool(
    call: ToolCall,
    *,
    tools: ToolRegistry,
    workspace: Path,
    cancel: CancelToken,
    before_tool_call: BeforeToolCall | None,
) -> AsyncIterator[AgentEvent | ToolResultMessage]:
    """Run one tool, yielding any events it emits before its final result."""
    tool = tools.get(call.name)
    if tool is None:
        yield ToolResultMessage(
            tool_call_id=call.id,
            name=call.name,
            content=f"Unknown tool: {call.name}",
            is_error=True,
        )
        return

    if before_tool_call is not None:
        try:
            reason = await before_tool_call(call)
        except Exception as exc:  # noqa: BLE001 - a failing hook must not crash the loop
            reason = f"Tool call rejected: {exc}"
        if reason:
            yield ToolResultMessage(
                tool_call_id=call.id,
                name=call.name,
                content=reason,
                is_error=True,
            )
            return

    queue: asyncio.Queue[AgentEvent] = asyncio.Queue()

    def emit(event: AgentEvent) -> None:
        queue.put_nowait(event)

    ctx = ToolContext(workspace=workspace, cancel=cancel, emit=emit)
    task = asyncio.create_task(tool.run(call.arguments, ctx))
    cancel_wait = asyncio.create_task(cancel.wait())
    result: AgentToolResult | None = None
    try:
        while not task.done() and not cancel_wait.done():
            getter = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait(
                {task, cancel_wait, getter}, return_when=asyncio.FIRST_COMPLETED
            )
            if getter in done:
                yield getter.result()
            else:
                getter.cancel()
                await asyncio.gather(getter, return_exceptions=True)

        while not queue.empty():
            yield queue.get_nowait()

        if task.done() and not task.cancelled():
            try:
                result = task.result()
            except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
                result = AgentToolResult(content=f"Tool error: {exc}", is_error=True)
        else:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            result = AgentToolResult(content="Cancelled by user.", is_error=True)
    finally:
        if not cancel_wait.done():
            cancel_wait.cancel()
            await asyncio.gather(cancel_wait, return_exceptions=True)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    yield ToolResultMessage(
        tool_call_id=call.id,
        name=call.name,
        content=result.content,
        is_error=result.is_error,
    )
