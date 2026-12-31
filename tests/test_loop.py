import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    SubagentStarted,
    ToolFinished,
    ToolStarted,
)
from mini_agent.loop import run_agent_loop
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider import ModelProvider, ProviderError
from mini_agent.provider_events import (
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ToolCallReady,
)
from mini_agent.tool_history import repair_tool_history
from mini_agent.tools import AgentToolResult, ToolContext, ToolRegistry
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.tools import create_coding_tools


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> ProviderEvent:
    return ToolCallReady(ToolCall(id=call_id, name=name, arguments=arguments))


async def _collect(
    provider: ModelProvider,
    history: list[Message],
    settings: Settings,
    *,
    tools: ToolRegistry | None = None,
    cancel: CancelToken | None = None,
    on_message: Callable[[Message], None] | None = None,
) -> list[AgentEvent]:
    return [
        event
        async for event in run_agent_loop(
            provider=provider,
            messages=history,
            system_prompt=settings.system_prompt,
            tools=tools or create_coding_tools(),
            workspace=settings.workspace,
            max_turns=settings.max_turns,
            cancel=cancel or CancelToken(),
            on_message=on_message,
        )
    ]


async def test_text_only_turn_completes(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("Hi"), ProviderDone()]])
    history: list[Message] = [UserMessage(content="hello")]
    events = await _collect(provider, history, _settings(tmp_path))

    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert history == [UserMessage(content="hello"), AssistantMessage(content="Hi")]
    request = provider.requests[0]
    assert request.system_prompt == Settings().system_prompt
    assert request.messages == [UserMessage(content="hello")]


async def test_tool_call_runs_tool_and_feeds_result_back(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                _tool_call("c1", "write", {"path": "note.txt", "content": "hello"}),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("Done"), ProviderDone()],
        ]
    )
    history: list[Message] = [UserMessage(content="write a note")]
    persisted: list[Message] = []
    events = await _collect(
        provider,
        history,
        _settings(tmp_path),
        on_message=persisted.append,
    )

    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hello"
    kinds = [type(event) for event in events]
    assert ToolStarted in kinds
    assert ToolFinished in kinds
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert persisted == history[1:]
    assert len(provider.requests) == 2
    second_request_messages = provider.requests[1].messages
    assert any(isinstance(message, ToolResultMessage) for message in second_request_messages)
    tool_result = next(message for message in history if isinstance(message, ToolResultMessage))
    assert tool_result.tool_call_id == "c1"
    assert not tool_result.is_error


async def test_unknown_tool_returns_error_result(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [_tool_call("c1", "missing", {}), ProviderDone("tool_calls")],
            [TextDelta("ok"), ProviderDone()],
        ]
    )
    history: list[Message] = [UserMessage(content="call missing")]
    _ = await _collect(provider, history, _settings(tmp_path))

    result = next(message for message in history if isinstance(message, ToolResultMessage))
    assert result.is_error
    assert "Unknown tool" in result.content


async def test_before_tool_call_hook_can_reject_a_call(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                _tool_call("c1", "write", {"path": "note.txt", "content": "hello"}),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("ok"), ProviderDone()],
        ]
    )
    history: list[Message] = [UserMessage(content="write a note")]

    async def deny(call: ToolCall) -> str | None:
        return f"denied {call.name}"

    events = [
        event
        async for event in run_agent_loop(
            provider=provider,
            messages=history,
            system_prompt="",
            tools=create_coding_tools(),
            workspace=tmp_path,
            max_turns=3,
            cancel=CancelToken(),
            before_tool_call=deny,
        )
    ]

    assert not (tmp_path / "note.txt").exists()
    result = next(message for message in history if isinstance(message, ToolResultMessage))
    assert result.is_error
    assert result.content == "denied write"
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"


async def test_max_turns_stops_the_loop(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[[_tool_call("c1", "read", {"path": "x"}), ProviderDone("tool_calls")]]
    )
    history: list[Message] = [UserMessage(content="loop forever")]
    events = await _collect(provider, history, _settings(tmp_path, max_turns=1))

    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "max_turns"
    assert len(provider.requests) == 1


async def test_provider_error_becomes_agent_error(tmp_path: Path) -> None:
    class FailingProvider:
        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: CancelToken,
        ) -> AsyncIterator[ProviderEvent]:
            raise ProviderError("boom")
            yield ProviderDone()  # pragma: no cover

    history: list[Message] = [UserMessage(content="hello")]
    events = await _collect(FailingProvider(), history, _settings(tmp_path))

    assert isinstance(events[0], AgentError)
    assert events[0].message == "boom"
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "error"


async def test_pre_cancelled_token_finishes_without_calling_provider(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("never"), ProviderDone()]])
    cancel = CancelToken()
    cancel.cancel()
    events = await _collect(
        provider,
        [UserMessage(content="hello")],
        _settings(tmp_path),
        cancel=cancel,
    )

    assert not provider.requests
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "cancelled"


async def test_cancelling_during_tool_call_yields_cancelled_result(tmp_path: Path) -> None:
    class SlowTool:
        name = "slow"
        description = "sleep until cancelled"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
            await asyncio.Event().wait()
            return AgentToolResult("should not be used")

    provider = FakeProvider(script=[[_tool_call("c1", "slow", {}), ProviderDone("tool_calls")]])
    cancel = CancelToken()
    history: list[Message] = [UserMessage(content="go")]
    events: list[AgentEvent] = []
    async for event in run_agent_loop(
        provider=provider,
        messages=history,
        system_prompt="",
        tools=ToolRegistry([SlowTool()]),
        workspace=tmp_path,
        max_turns=3,
        cancel=cancel,
    ):
        events.append(event)
        if isinstance(event, ToolStarted):
            cancel.cancel()

    finished = next(event for event in events if isinstance(event, ToolFinished))
    assert finished.result.is_error
    assert "Cancelled" in finished.result.content
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "cancelled"


async def test_tool_emitted_events_are_forwarded(tmp_path: Path) -> None:
    class EmittingTool:
        name = "emit"
        description = "emit an event"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
            if ctx.emit is not None:
                ctx.emit(SubagentStarted(agent="explore", task="hi"))
            return AgentToolResult("done")

    provider = FakeProvider(
        script=[
            [_tool_call("c1", "emit", {}), ProviderDone("tool_calls")],
            [TextDelta("ok"), ProviderDone()],
        ]
    )
    history: list[Message] = [UserMessage(content="go")]
    events = [
        event
        async for event in run_agent_loop(
            provider=provider,
            messages=history,
            system_prompt="",
            tools=ToolRegistry([EmittingTool()]),
            workspace=tmp_path,
            max_turns=3,
            cancel=CancelToken(),
        )
    ]

    kinds = [type(event) for event in events]
    assert kinds.index(ToolStarted) < kinds.index(SubagentStarted) < kinds.index(ToolFinished)


def test_repair_tool_history_inserts_missing_results_and_drops_orphans() -> None:
    messages: list[Message] = [
        UserMessage(content="hi"),
        ToolResultMessage(tool_call_id="orphan", name="read", content="stale"),
        AssistantMessage(
            content="",
            tool_calls=[
                ToolCall(id="c1", name="read", arguments={}),
                ToolCall(id="c2", name="read", arguments={}),
            ],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="ok"),
    ]

    repaired = repair_tool_history(messages)

    assert repaired[0] == UserMessage(content="hi")
    results = [message for message in repaired if isinstance(message, ToolResultMessage)]
    assert [result.tool_call_id for result in results] == ["c1", "c2"]
    assert results[0].content == "ok"
    assert results[1].is_error
    assert "interrupted" in results[1].content
