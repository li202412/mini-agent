from pathlib import Path

from mini_agent.cancel import CancelToken
from mini_agent.events import TurnFinished
from mini_agent.loop import run_agent_loop
from mini_agent.messages import AssistantMessage, Message, UserMessage
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.usage import Usage
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.context_window import compact_history
from mini_coding.session import CodingSession, UsageTracker
from mini_coding.tools import create_coding_tools


def test_usage_add_and_total() -> None:
    usage = Usage(input_tokens=10, output_tokens=5)
    assert usage.total == 15
    assert usage + Usage(1, 2) == Usage(input_tokens=11, output_tokens=7)


def test_usage_tracker_accumulates_turns_and_tokens() -> None:
    tracker = UsageTracker()
    tracker.record_turn(None)
    tracker.record_turn(Usage(10, 5))
    tracker.add(Usage(2, 1))

    assert tracker.turns == 2
    assert tracker.total == Usage(12, 6)
    assert tracker.total.total == 18


async def test_loop_attaches_turn_usage(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("hi"), ProviderDone(usage=Usage(7, 3))]])
    messages: list[Message] = [UserMessage(content="hello")]
    events = [
        event
        async for event in run_agent_loop(
            provider=provider,
            messages=messages,
            system_prompt="",
            tools=create_coding_tools(),
            workspace=tmp_path,
            max_turns=3,
            cancel=CancelToken(),
        )
    ]

    finished = next(event for event in events if isinstance(event, TurnFinished))
    assert finished.usage == Usage(7, 3)


async def test_compaction_result_reports_usage_and_kept_count(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary"), ProviderDone(usage=Usage(11, 4))]])
    messages: list[Message] = [
        UserMessage(content="a" * 400),
        AssistantMessage(content="b" * 400),
        UserMessage(content="c" * 400),
        AssistantMessage(content="d" * 400),
    ]
    settings = Settings(api_key="test", workspace=tmp_path, compact_keep_tokens=1)

    result = await compact_history(
        messages,
        provider=provider,
        settings=settings,
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.kept_count == 1
    assert result.usage == Usage(11, 4)


async def test_coding_session_merges_compaction_usage_into_turn(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("summary"), ProviderDone(usage=Usage(20, 10))],
            [TextDelta("done"), ProviderDone(usage=Usage(30, 5))],
        ]
    )
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    storage.append_message(UserMessage(content="a" * 1000))
    storage.append_message(AssistantMessage(content="b" * 1000))
    settings = Settings(
        api_key="test", workspace=tmp_path, context_limit=200, compact_keep_tokens=20
    )
    session = await CodingSession.create(settings, provider, storage=storage)

    events = [event async for event in session.prompt("go")]

    finished = next(event for event in events if isinstance(event, TurnFinished))
    assert finished.usage == Usage(50, 15)
    assert session.tracker.total == Usage(50, 15)
    assert session.tracker.turns == 1
