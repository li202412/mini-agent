import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from mini_agent.cancel import CancelToken
from mini_agent.config import Settings
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    ProviderDone,
    ProviderEvent,
    TextDelta,
    ToolCallReady,
    ToolFinished,
    ToolStarted,
)
from mini_agent.loop import repair_tool_history, run_turn
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider import FakeProvider, ProviderError
from mini_agent.tools import ToolContext, ToolRegistry, ToolResult, default_tools


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> ProviderEvent:
    return ToolCallReady(ToolCall(id=call_id, name=name, arguments=arguments))


async def test_text_only_turn_completes(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("Hi"), ProviderDone()]])
    history: list[Message] = []
    events = [
        event
        async for event in run_turn(
            "hello",
            history=history,
            provider=provider,
            tools=default_tools(),
            settings=_settings(tmp_path),
            cancel=CancelToken(),
        )
    ]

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
    history: list[Message] = []
    persisted: list[Message] = []
    events = [
        event
        async for event in run_turn(
            "write a note",
            history=history,
            provider=provider,
            tools=default_tools(),
            settings=_settings(tmp_path),
            cancel=CancelToken(),
            on_message=persisted.append,
        )
    ]

    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hello"
    kinds = [type(event) for event in events]
    assert ToolStarted in kinds
    assert ToolFinished in kinds
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert persisted == history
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
    history: list[Message] = []
    _ = [
        event
        async for event in run_turn(
            "call missing",
            history=history,
            provider=provider,
            tools=default_tools(),
            settings=_settings(tmp_path),
            cancel=CancelToken(),
        )
    ]

    result = next(message for message in history if isinstance(message, ToolResultMessage))
    assert result.is_error
    assert "Unknown tool" in result.content


async def test_max_turns_stops_the_loop(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[[_tool_call("c1", "read", {"path": "x"}), ProviderDone("tool_calls")]]
    )
    history: list[Message] = []
    events = [
        event
        async for event in run_turn(
            "loop forever",
            history=history,
            provider=provider,
            tools=default_tools(),
            settings=_settings(tmp_path, max_turns=1),
            cancel=CancelToken(),
        )
    ]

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

    history: list[Message] = []
    events = [
        event
        async for event in run_turn(
            "hello",
            history=history,
            provider=FailingProvider(),
            tools=default_tools(),
            settings=_settings(tmp_path),
            cancel=CancelToken(),
        )
    ]

    assert isinstance(events[0], AgentError)
    assert events[0].message == "boom"
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "error"


async def test_pre_cancelled_token_finishes_without_calling_provider(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("never"), ProviderDone()]])
    cancel = CancelToken()
    cancel.cancel()
    events = [
        event
        async for event in run_turn(
            "hello",
            history=[],
            provider=provider,
            tools=default_tools(),
            settings=_settings(tmp_path),
            cancel=cancel,
        )
    ]

    assert not provider.requests
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "cancelled"


async def test_cancelling_during_tool_call_yields_cancelled_result(tmp_path: Path) -> None:
    class SlowTool:
        name = "slow"
        description = "sleep until cancelled"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
            await asyncio.Event().wait()
            return ToolResult("should not be used")

    provider = FakeProvider(script=[[_tool_call("c1", "slow", {}), ProviderDone("tool_calls")]])
    cancel = CancelToken()
    history: list[Message] = []
    events: list[AgentEvent] = []
    async for event in run_turn(
        "go",
        history=history,
        provider=provider,
        tools=ToolRegistry([SlowTool()]),
        settings=_settings(tmp_path),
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
