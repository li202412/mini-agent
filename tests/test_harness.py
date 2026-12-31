import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mini_agent.events import (
    AgentEvent,
    AgentFinished,
    AssistantMessageDone,
    ToolStarted,
)
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider_events import ProviderDone, TextDelta, ToolCallReady
from mini_agent.session import JsonlSessionStorage
from mini_agent.tools import AgentToolResult, ToolContext, ToolRegistry
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.session import CodingSession
from mini_coding.tools import create_coding_tools


def _harness(
    tmp_path: Path,
    provider: FakeProvider,
    *,
    messages: list[Message] | None = None,
    on_message: Callable[[Message], None] | None = None,
    tools: ToolRegistry | None = None,
    max_turns: int = 12,
) -> AgentHarness:
    return AgentHarness(
        AgentHarnessConfig(
            provider=provider,
            system_prompt="system",
            tools=tools or create_coding_tools(),
            workspace=tmp_path,
            max_turns=max_turns,
            on_message=on_message,
        ),
        messages=messages or (),
    )


async def test_prompt_streams_events_and_notifies_listeners(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("Hello"), ProviderDone()]])
    persisted: list[Message] = []
    harness = _harness(tmp_path, provider, on_message=persisted.append)
    seen: list[AgentEvent] = []
    unsubscribe = harness.subscribe(seen.append)

    events = [event async for event in harness.prompt("hi")]

    assert events == seen
    assert harness.messages == [UserMessage(content="hi"), AssistantMessage(content="Hello")]
    assert persisted == harness.messages
    assert provider.requests[0].messages == [UserMessage(content="hi")]

    unsubscribe()
    _ = [event async for event in harness.prompt("again")]
    assert seen == events


async def test_prompt_rejects_concurrent_run(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("one"), ProviderDone()],
            [TextDelta("two"), ProviderDone()],
        ]
    )
    harness = _harness(tmp_path, provider)
    first = harness.prompt("first")
    await anext(first)

    with pytest.raises(RuntimeError):
        harness.prompt("second")

    await first.aclose()
    assert not harness.is_running
    events = [event async for event in harness.prompt("second")]
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"


async def test_steering_message_is_injected_before_next_turn(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(
                        id="c1",
                        name="write",
                        arguments={"path": "a.txt", "content": "x"},
                    )
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    harness = _harness(tmp_path, provider)

    async for event in harness.prompt("start"):
        if isinstance(event, ToolStarted):
            harness.steer("also explain")

    assert provider.requests[1].messages[-1] == UserMessage(content="also explain")
    assert UserMessage(content="also explain") in harness.messages
    assert harness.messages[-1] == AssistantMessage(content="done")


async def test_follow_up_message_continues_after_completion(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("first"), ProviderDone()],
            [TextDelta("second"), ProviderDone()],
        ]
    )
    harness = _harness(tmp_path, provider)
    harness.follow_up("and then?")

    events = [event async for event in harness.prompt("start")]

    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert [type(message).__name__ for message in harness.messages] == [
        "UserMessage",
        "AssistantMessage",
        "UserMessage",
        "AssistantMessage",
    ]
    assert harness.messages[2] == UserMessage(content="and then?")
    assert len(provider.requests) == 2


async def test_harness_parallel_tool_calls_setting_is_forwarded(tmp_path: Path) -> None:
    timeline: list[str] = []

    class RecordingTool:
        name = "rec"
        description = "record start and end"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
            timeline.append(f"start:{arguments['tag']}")
            await asyncio.sleep(0)
            timeline.append(f"end:{arguments['tag']}")
            return AgentToolResult("ok")

    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="rec", arguments={"tag": "a"})),
                ToolCallReady(ToolCall(id="c2", name="rec", arguments={"tag": "b"})),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("ok"), ProviderDone()],
        ]
    )
    harness = AgentHarness(
        AgentHarnessConfig(
            provider=provider,
            system_prompt="system",
            tools=ToolRegistry([RecordingTool()]),
            workspace=tmp_path,
            parallel_tool_calls=False,
        )
    )

    _ = [event async for event in harness.prompt("go")]

    assert timeline == ["start:a", "end:a", "start:b", "end:b"]


async def test_cancel_during_tool_marks_history_valid(tmp_path: Path) -> None:
    class SlowTool:
        name = "slow"
        description = "sleep until cancelled"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
            await asyncio.Event().wait()
            return AgentToolResult("should not be used")

    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="slow", arguments={})),
                ProviderDone("tool_calls"),
            ]
        ]
    )
    harness = _harness(tmp_path, provider, tools=ToolRegistry([SlowTool()]))
    events: list[AgentEvent] = []

    async for event in harness.prompt("go"):
        events.append(event)
        if isinstance(event, ToolStarted):
            harness.cancel()

    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "cancelled"
    assert [type(message).__name__ for message in harness.messages] == [
        "UserMessage",
        "AssistantMessage",
        "ToolResultMessage",
    ]
    result = harness.messages[-1]
    assert isinstance(result, ToolResultMessage)
    assert result.is_error


async def test_early_close_repairs_dangling_tool_call(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(
                        id="c1",
                        name="write",
                        arguments={"path": "a.txt", "content": "x"},
                    )
                ),
                ProviderDone("tool_calls"),
            ]
        ]
    )
    harness = _harness(tmp_path, provider)
    stream = harness.prompt("go")
    async for event in stream:
        if isinstance(event, AssistantMessageDone):
            break
    await stream.aclose()

    assert [type(message).__name__ for message in harness.messages] == [
        "UserMessage",
        "AssistantMessage",
        "ToolResultMessage",
    ]
    result = harness.messages[-1]
    assert isinstance(result, ToolResultMessage)
    assert "interrupted" in result.content
    assert not harness.is_running


def test_repair_fixes_history_in_place(tmp_path: Path) -> None:
    messages: list[Message] = [
        UserMessage(content="hi"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={})],
        ),
    ]
    harness = _harness(tmp_path, FakeProvider(), messages=messages)

    harness.repair()

    assert len(harness.messages) == 3
    result = harness.messages[-1]
    assert isinstance(result, ToolResultMessage)
    assert result.tool_call_id == "c1"


async def test_coding_session_persists_repaired_history_when_closed_early(tmp_path: Path) -> None:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(
                        id="c1",
                        name="write",
                        arguments={"path": "a.txt", "content": "x"},
                    )
                ),
                ProviderDone("tool_calls"),
            ]
        ]
    )
    settings = Settings(api_key="test", workspace=tmp_path)
    session = await CodingSession.create(settings, provider, storage=storage)

    stream = session.prompt("go")
    async for event in stream:
        if isinstance(event, AssistantMessageDone):
            break
    await stream.aclose()

    stored = JsonlSessionStorage.load(storage.path)
    messages = stored.messages()
    assert isinstance(messages[-1], ToolResultMessage)
    assert "interrupted" in messages[-1].content
    await session.aclose()
