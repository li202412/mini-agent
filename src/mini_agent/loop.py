"""The pure agent loop: stream a model reply, run tools, repeat until done."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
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
    ResponseTiming,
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
from mini_agent.tools import AgentTool, AgentToolResult, ToolContext, ToolRegistry
from mini_agent.usage import Usage

BeforeToolCall = Callable[[ToolCall], Awaitable[str | None]]
MessageSource = Callable[[], list[Message]]
BeforeTurn = Callable[[int], AsyncIterator[AgentEvent]]

FINAL_TURN_NOTICE = (
    "\n\nThis is your final turn. Tools are not available in this turn; "
    "do not request tool calls. Briefly summarize what was completed, what remains, "
    "and give your best final answer."
)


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
    parallel_tool_calls: bool = True,
    cache_key: str | None = None,
    before_turn: BeforeTurn | None = None,
    wrap_up_final_turn: bool = True,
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
        if before_turn is not None:
            async for hook_event in before_turn(turn):
                yield hook_event
        final_turn = wrap_up_final_turn and turn == max_turns
        request_system_prompt = system_prompt + FINAL_TURN_NOTICE if final_turn else system_prompt
        request_tools = [] if final_turn else tools.schemas()
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        usage: Usage | None = None
        finish_reason: str | None = None
        started = time.monotonic()
        first_output_at: float | None = None
        try:
            async for event in provider.stream(
                messages,
                system_prompt=request_system_prompt,
                tools=request_tools,
                cancel=cancel,
                cache_key=cache_key,
            ):
                if isinstance(event, TextDelta):
                    if first_output_at is None:
                        first_output_at = time.monotonic()
                    text_parts.append(event.text)
                    yield event
                elif isinstance(event, ThinkingDelta):
                    if first_output_at is None:
                        first_output_at = time.monotonic()
                    yield event
                elif isinstance(event, ToolCallReady):
                    if first_output_at is None:
                        first_output_at = time.monotonic()
                    tool_calls.append(event.tool_call)
                elif isinstance(event, ProviderDone):
                    if event.usage is not None:
                        usage = event.usage if usage is None else usage + event.usage
                    finish_reason = event.finish_reason
                    continue
        except ProviderError as exc:
            yield AgentError(str(exc), kind=_provider_error_kind(exc))
            yield AgentFinished("error")
            return
        timing = _response_timing(started, first_output_at)

        if cancel.cancelled:
            partial = "".join(text_parts)
            if partial:
                message = AssistantMessage(content=partial, timing=timing)
                record(message)
                yield AssistantMessageDone(message)
            yield AgentFinished("cancelled")
            return

        assistant = AssistantMessage(
            content="".join(text_parts), tool_calls=tool_calls, timing=timing
        )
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
            yield AgentFinished("completed", finish_reason=finish_reason)
            return

        calls_by_id = {call.id: call for call in tool_calls}
        queue: asyncio.Queue[AgentEvent] = asyncio.Queue()
        async for item in _execute_tools(
            tool_calls,
            tools=tools,
            workspace=workspace,
            cancel=cancel,
            before_tool_call=before_tool_call,
            parallel=parallel_tool_calls,
            queue=queue,
        ):
            if isinstance(item, ToolResultMessage):
                record(item)
                yield ToolFinished(call=calls_by_id[item.tool_call_id], result=item)
            else:
                yield item

        yield TurnFinished(turn, usage=usage)
        if cancel.cancelled:
            yield AgentFinished("cancelled")
            return

    yield AgentFinished("max_turns")


def _response_timing(started: float, first_output_at: float | None) -> ResponseTiming:
    """Wall-clock timing of one provider response: time to first output and total."""
    finished = time.monotonic()
    first = finished if first_output_at is None else first_output_at
    return ResponseTiming(
        time_to_first_output_ms=max(0, round((first - started) * 1000)),
        total_duration_ms=max(0, round((finished - started) * 1000)),
    )


def _provider_error_kind(exc: ProviderError) -> str | None:
    kind = getattr(exc, "kind", None)
    return kind if isinstance(kind, str) else None


async def _prepare_tool_call(
    call: ToolCall,
    *,
    tools: ToolRegistry,
    before_tool_call: BeforeToolCall | None,
) -> tuple[AgentTool | None, str | None]:
    """Resolve a tool and run the approval hook; return (tool, rejection reason)."""
    tool = tools.get(call.name)
    if tool is None:
        return None, f"Unknown tool: {call.name}"

    if before_tool_call is not None:
        try:
            reason = await before_tool_call(call)
        except Exception as exc:  # noqa: BLE001 - a failing hook must not crash the loop
            reason = f"Tool call rejected: {exc}"
        if reason:
            return None, reason
    return tool, None


async def _run_tool(
    call: ToolCall,
    tool: AgentTool,
    *,
    workspace: Path,
    cancel: CancelToken,
    emit: Callable[[AgentEvent], None],
) -> ToolResultMessage:
    """Run one tool to completion, racing it against cancellation."""
    ctx = ToolContext(workspace=workspace, cancel=cancel, emit=emit)
    task = asyncio.create_task(tool.run(call.arguments, ctx))
    cancel_wait = asyncio.create_task(cancel.wait())
    result: AgentToolResult | None = None
    try:
        await asyncio.wait({task, cancel_wait}, return_when=asyncio.FIRST_COMPLETED)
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

    return ToolResultMessage(
        tool_call_id=call.id,
        name=call.name,
        content=result.content,
        is_error=result.is_error,
    )


async def _execute_tools(
    calls: Sequence[ToolCall],
    *,
    tools: ToolRegistry,
    workspace: Path,
    cancel: CancelToken,
    before_tool_call: BeforeToolCall | None,
    parallel: bool,
    queue: asyncio.Queue[AgentEvent],
) -> AsyncIterator[AgentEvent | ToolResultMessage]:
    """Approve calls in order, run them (optionally concurrently), yield ordered results."""
    ordered: list[ToolResultMessage | None] = [None] * len(calls)
    runnable: list[tuple[int, ToolCall, AgentTool]] = []

    for index, call in enumerate(calls):
        if cancel.cancelled:
            ordered[index] = ToolResultMessage(
                tool_call_id=call.id,
                name=call.name,
                content="Cancelled before execution.",
                is_error=True,
            )
            continue
        yield ToolStarted(call)
        tool, reason = await _prepare_tool_call(
            call,
            tools=tools,
            before_tool_call=before_tool_call,
        )
        if tool is None:
            ordered[index] = ToolResultMessage(
                tool_call_id=call.id,
                name=call.name,
                content=reason or "Tool call rejected.",
                is_error=True,
            )
            continue
        runnable.append((index, call, tool))

    def emit(event: AgentEvent) -> None:
        queue.put_nowait(event)

    tasks: list[asyncio.Task[ToolResultMessage]] = []
    try:
        if parallel:
            task_map: dict[asyncio.Task[ToolResultMessage], int] = {}
            for index, call, tool in runnable:
                task = asyncio.create_task(
                    _run_tool(call, tool, workspace=workspace, cancel=cancel, emit=emit)
                )
                tasks.append(task)
                task_map[task] = index
            while task_map:
                getter: asyncio.Task[AgentEvent] = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {*task_map, getter}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    yield getter.result()
                else:
                    getter.cancel()
                    await asyncio.gather(getter, return_exceptions=True)
                for task in [item for item in task_map if item in done]:
                    ordered[task_map.pop(task)] = task.result()
            while not queue.empty():
                yield queue.get_nowait()
        else:
            for index, call, tool in runnable:
                task = asyncio.create_task(
                    _run_tool(call, tool, workspace=workspace, cancel=cancel, emit=emit)
                )
                tasks.append(task)
                while not task.done():
                    getter = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait(
                        {task, getter}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if getter in done:
                        yield getter.result()
                    else:
                        getter.cancel()
                        await asyncio.gather(getter, return_exceptions=True)
                while not queue.empty():
                    yield queue.get_nowait()
                ordered[index] = task.result()
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    for result in ordered:
        if result is not None:
            yield result
