"""Anchored context accounting and overflow recovery tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    CompactionFinished,
    CompactionStarted,
    TurnFinished,
)
from mini_agent.messages import AssistantMessage, Message, UserMessage
from mini_agent.provider import ProviderRequest
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.context_window import (
    SUMMARY_SYSTEM_PROMPT,
    ContextAnchor,
    anchored_context_tokens,
    estimate_history_tokens,
    needs_compaction,
)
from mini_coding.session import CodingSession


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def _storage_with(tmp_path: Path, messages: list[Message]) -> JsonlSessionStorage:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    for message in messages:
        storage.append_message(message)
    return storage


def test_anchored_context_prefers_provider_usage_over_estimate() -> None:
    settings = Settings(context_limit=2000, compact_threshold=0.8)
    messages: list[Message] = [UserMessage(content="hi"), AssistantMessage(content="hello")]
    assert not needs_compaction(messages, settings=settings)

    anchor = ContextAnchor(input_tokens=1594, message_index=1)
    expected = 1594 + estimate_history_tokens(messages[1:])
    assert anchored_context_tokens(messages, anchor) == expected
    assert expected == 1600
    assert needs_compaction(messages, settings=settings, anchor=anchor)


def test_unusable_anchor_falls_back_to_estimate() -> None:
    settings = Settings(context_limit=2000, compact_threshold=0.8)
    messages: list[Message] = [UserMessage(content="hi"), AssistantMessage(content="hello")]

    for anchor in (
        ContextAnchor(input_tokens=0, message_index=1),
        ContextAnchor(input_tokens=900, message_index=5),
        ContextAnchor(input_tokens=900, message_index=-1),
    ):
        assert anchored_context_tokens(messages, anchor) is None
        assert not needs_compaction(messages, settings=settings, anchor=anchor)


async def test_prompt_compacts_using_provider_anchored_usage(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("hello"), ProviderDone(usage=Usage(input_tokens=1594, output_tokens=2))],
            [TextDelta("summary"), ProviderDone(usage=Usage(input_tokens=10, output_tokens=2))],
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=20, output_tokens=3))],
        ]
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider)

    first = [event async for event in session.prompt("hi")]
    assert not any(isinstance(event, CompactionStarted) for event in first)

    second = [event async for event in session.prompt("next")]
    assert any(isinstance(event, CompactionStarted) for event in second)
    assert isinstance(second[-1], AgentFinished)
    assert second[-1].stop_reason == "completed"
    assert provider.requests[1].system_prompt == SUMMARY_SYSTEM_PROMPT
    assert isinstance(session.harness.messages[0], UserMessage)


async def test_set_model_invalidates_provider_anchor(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("hello"), ProviderDone(usage=Usage(input_tokens=1594, output_tokens=2))],
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=20, output_tokens=3))],
        ]
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider)

    _ = [event async for event in session.prompt("hi")]
    session.set_model("other-model")
    second = [event async for event in session.prompt("next")]

    assert not any(isinstance(event, CompactionStarted) for event in second)
    assert provider.requests[1].system_prompt != SUMMARY_SYSTEM_PROMPT


async def test_zero_input_usage_does_not_create_anchor(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("hello"), ProviderDone(usage=Usage(input_tokens=0, output_tokens=2))],
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=20, output_tokens=3))],
        ]
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider)

    _ = [event async for event in session.prompt("hi")]
    second = [event async for event in session.prompt("next")]

    assert not any(isinstance(event, CompactionStarted) for event in second)


class _OverflowProvider:
    """Provider that reports a context overflow on its first normal requests."""

    def __init__(
        self,
        *,
        model: str = "gpt-4o-mini",
        summary_error: Exception | None = None,
        overflow_times: int = 1,
    ) -> None:
        self.model = model
        self.summary_error = summary_error
        self.overflow_times = overflow_times
        self.calls = 0
        self.summary_calls = 0
        self.requests: list[ProviderRequest] = []

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
        cache_key: str | None = None,
    ) -> AsyncIterator[ProviderEvent]:
        self.requests.append(
            ProviderRequest(
                messages=list(messages),
                system_prompt=system_prompt,
                tools=tools,
                cache_key=cache_key,
            )
        )
        if system_prompt == SUMMARY_SYSTEM_PROMPT:
            self.summary_calls += 1
            if self.summary_error is not None:
                raise self.summary_error
            yield TextDelta("summary of earlier work")
            yield ProviderDone(usage=Usage(input_tokens=12, output_tokens=4))
            return
        self.calls += 1
        if self.calls <= self.overflow_times:
            raise ProviderError(
                "HTTP 400 Bad Request: maximum context length exceeded",
                status=400,
                retryable=False,
                kind="context_overflow",
            )
        yield TextDelta("recovered answer")
        yield ProviderDone(usage=Usage(input_tokens=50, output_tokens=5))


async def test_overflow_compacts_once_and_retries_same_history(tmp_path: Path) -> None:
    provider = _OverflowProvider(model="gpt-4o-mini")
    storage = _storage_with(
        tmp_path,
        [UserMessage(content="old task"), AssistantMessage(content="old answer")],
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider, storage=storage)

    events: list[AgentEvent] = [event async for event in session.prompt("new question")]

    assert not any(isinstance(event, AgentError) for event in events)
    assert any(isinstance(event, CompactionStarted) for event in events)
    assert any(isinstance(event, CompactionFinished) for event in events)
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert provider.calls == 2
    assert provider.summary_calls == 1
    turns = [event for event in events if isinstance(event, TurnFinished)]
    assert turns[-1].usage == Usage(input_tokens=50, output_tokens=5)
    messages = session.harness.messages
    assert messages[0].content.startswith("[Summary")
    assert messages[-1] == AssistantMessage(content="recovered answer")


async def test_overflow_recovery_reports_compaction_failure(tmp_path: Path) -> None:
    provider = _OverflowProvider(
        summary_error=ProviderError("summary endpoint down", retryable=False),
    )
    storage = _storage_with(
        tmp_path,
        [UserMessage(content="old task"), AssistantMessage(content="old answer")],
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider, storage=storage)

    events: list[AgentEvent] = [event async for event in session.prompt("new question")]

    errors = [event for event in events if isinstance(event, AgentError)]
    assert len(errors) == 1
    assert errors[0].kind == "context_overflow"
    assert "recovery failed" in errors[0].message
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "error"


async def test_overflow_without_compactable_history_reports_error(tmp_path: Path) -> None:
    provider = _OverflowProvider()
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider)

    events: list[AgentEvent] = [event async for event in session.prompt("solo")]

    errors = [event for event in events if isinstance(event, AgentError)]
    assert len(errors) == 1
    assert errors[0].kind == "context_overflow"
    assert "could not be compacted further" in errors[0].message
    assert provider.summary_calls == 0
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "error"


async def test_second_overflow_is_surfaced_without_another_retry(tmp_path: Path) -> None:
    provider = _OverflowProvider(overflow_times=2)
    storage = _storage_with(
        tmp_path,
        [UserMessage(content="old task"), AssistantMessage(content="old answer")],
    )
    settings = _settings(tmp_path, context_limit=2000, compact_keep_tokens=1)
    session = await CodingSession.create(settings, provider, storage=storage)

    events: list[AgentEvent] = [event async for event in session.prompt("new question")]

    errors = [event for event in events if isinstance(event, AgentError)]
    assert len(errors) == 1
    assert errors[0].kind == "context_overflow"
    assert "maximum context length" in errors[0].message
    assert provider.summary_calls == 1
    assert provider.calls == 2
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "error"


async def test_session_carries_durable_session_id_as_cache_key(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])
    settings = _settings(tmp_path)
    storage = JsonlSessionStorage.create(tmp_path / "cache.jsonl", metadata={})
    session = await CodingSession.create(settings, provider, storage=storage)

    session_id = storage.metadata["id"]
    assert session.harness.config.cache_key == session_id
    _ = [event async for event in session.prompt("hi")]
    assert provider.requests[-1].cache_key == session_id

    session.use_storage(None)
    assert session.harness.config.cache_key is None


async def test_continue_loop_does_not_append_a_user_message(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("first"), ProviderDone()],
            [TextDelta("second"), ProviderDone()],
        ]
    )
    settings = _settings(tmp_path)
    session = await CodingSession.create(settings, provider)

    _ = [event async for event in session.prompt("hello")]
    _ = [event async for event in session.harness.continue_loop()]

    assert [type(message).__name__ for message in session.harness.messages] == [
        "UserMessage",
        "AssistantMessage",
        "AssistantMessage",
    ]
    assert len(provider.requests) == 2
    assert len(provider.requests[1].messages) == 2


async def test_session_passes_wrap_up_setting_to_harness(tmp_path: Path) -> None:
    settings = _settings(tmp_path, wrap_up_final_turn=False)
    session = await CodingSession.create(settings, FakeProvider())

    assert session.harness.config.wrap_up_final_turn is False
