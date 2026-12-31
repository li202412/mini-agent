from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentFinished,
    CompactionFinished,
    CompactionStarted,
)
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.session.memory import SUMMARY_HEADER
from mini_ai.fake import FakeProvider
from mini_coding.cli import main
from mini_coding.config import ConfigError, Settings, load_settings
from mini_coding.context_window import (
    SUMMARY_SYSTEM_PROMPT,
    CompactionError,
    compact_history,
    estimate_history_tokens,
    estimate_tokens,
    needs_compaction,
    safe_split_index,
    summarize_messages,
)
from mini_coding.session import CodingSession


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def _storage_with(tmp_path: Path, messages: list[Message]) -> JsonlSessionStorage:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    for message in messages:
        storage.append_message(message)
    return storage


def test_estimate_tokens_handles_ascii_and_cjk() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("ab你好") == 3


def test_estimate_message_tokens_counts_tool_arguments() -> None:
    without_args = AssistantMessage(
        content="",
        tool_calls=[ToolCall(id="c1", name="read", arguments={})],
    )
    with_args = AssistantMessage(
        content="",
        tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a" * 400})],
    )
    assert estimate_history_tokens([with_args]) > estimate_history_tokens([without_args])


def test_safe_split_index_never_splits_tool_call_from_results() -> None:
    messages: list[Message] = [
        UserMessage(content="x" * 400),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 400),
        AssistantMessage(content="done"),
    ]

    assert safe_split_index(messages, 1) == 3
    # 100 tokens covers the final answer and the tool result, which would orphan the call.
    assert safe_split_index(messages, 100) == 1
    assert safe_split_index(messages, 10_000) == 0


async def test_compact_history_summarizes_older_messages(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary text"), ProviderDone()]])
    history: list[Message] = [
        UserMessage(content="a" * 400),
        AssistantMessage(content="b" * 400),
        UserMessage(content="c" * 400),
        AssistantMessage(content="d" * 400),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.removed == 3
    assert result.tokens_after < result.tokens_before
    assert len(result.messages) == 2
    first = result.messages[0]
    assert isinstance(first, UserMessage)
    assert first.content == f"{SUMMARY_HEADER}summary text"
    assert result.messages[1] == AssistantMessage(content="d" * 400)

    request = provider.requests[0]
    assert request.system_prompt == SUMMARY_SYSTEM_PROMPT
    assert request.tools == []
    assert request.messages == history[:3]


async def test_compact_history_keeps_newest_even_when_it_exceeds_budget(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary text"), ProviderDone()]])
    history: list[Message] = [
        UserMessage(content="a" * 400),
        AssistantMessage(content="b" * 4000),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=10),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.removed == 1
    assert result.kept_count == 1
    assert result.messages[1] == AssistantMessage(content="b" * 4000)
    assert provider.requests[0].messages == history[:1]


async def test_compact_history_returns_none_when_nothing_to_compact(tmp_path: Path) -> None:
    provider = FakeProvider()
    messages: list[Message] = [UserMessage(content="only one")]

    result = await compact_history(
        messages,
        provider=provider,
        settings=_settings(tmp_path),
        cancel=CancelToken(),
    )

    assert result is None
    assert not provider.requests


async def test_summarize_rejects_empty_reply() -> None:
    provider = FakeProvider(script=[[ProviderDone()]])
    with pytest.raises(CompactionError):
        await summarize_messages(
            [UserMessage(content="hi")],
            provider=provider,
            cancel=CancelToken(),
        )


def test_needs_compaction_respects_threshold_and_switch(tmp_path: Path) -> None:
    small: list[Message] = [
        UserMessage(content="a" * 100),
        AssistantMessage(content="b" * 100),
    ]
    large: list[Message] = [
        UserMessage(content="a" * 400),
        AssistantMessage(content="b" * 400),
    ]
    settings = _settings(tmp_path, context_limit=200, compact_threshold=0.8)

    assert not needs_compaction(small, settings=settings)
    assert needs_compaction(large, settings=settings)
    assert not needs_compaction(large, settings=_settings(tmp_path, compaction_enabled=False))
    assert not needs_compaction([large[0]], settings=settings)


async def test_prompt_auto_compacts_before_request(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [TextDelta("summary"), ProviderDone()],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    storage = _storage_with(
        tmp_path,
        [
            UserMessage(content="a" * 1000),
            AssistantMessage(content="b" * 1000),
        ],
    )
    settings = _settings(tmp_path, context_limit=200, compact_keep_tokens=20)
    session = await CodingSession.create(settings, provider, storage=storage)

    events = [event async for event in session.prompt("go")]

    assert any(isinstance(event, CompactionStarted) for event in events)
    finished = next(event for event in events if isinstance(event, CompactionFinished))
    assert finished.removed == 1
    assert finished.tokens_after < finished.tokens_before
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"

    assert provider.requests[0].system_prompt == SUMMARY_SYSTEM_PROMPT
    sent = provider.requests[1].messages
    assert isinstance(sent[0], UserMessage)
    assert sent[0].content == f"{SUMMARY_HEADER}summary"
    history = session.harness.messages
    assert history[0] == sent[0]
    assert history[-1] == AssistantMessage(content="done")


async def test_prompt_skips_compaction_when_disabled(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])
    storage = _storage_with(
        tmp_path,
        [
            UserMessage(content="a" * 1000),
            AssistantMessage(content="b" * 1000),
        ],
    )
    settings = _settings(
        tmp_path, context_limit=200, compact_keep_tokens=20, compaction_enabled=False
    )
    session = await CodingSession.create(settings, provider, storage=storage)

    _ = [event async for event in session.prompt("go")]

    assert len(provider.requests) == 1
    assert provider.requests[0].system_prompt.startswith(Settings().system_prompt)


def test_settings_validation_and_env_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigError):
        Settings(context_limit=0)
    with pytest.raises(ConfigError):
        Settings(compact_threshold=0)
    with pytest.raises(ConfigError):
        Settings(compact_keep_tokens=0)

    settings = load_settings(env={"MINI_CONTEXT_LIMIT": "4096"})
    assert settings.context_limit == 4096
    assert settings.trigger_tokens == 3276
    assert settings.keep_tokens == 819

    with pytest.raises(ConfigError):
        load_settings(env={"MINI_CONTEXT_LIMIT": "lots"})


def test_interactive_compact_command_rewrites_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_path = tmp_path / "chat.jsonl"
    answers = iter(["x" * 400, "/compact", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(
        script=[
            [TextDelta("y" * 400), ProviderDone()],
            [TextDelta("short summary"), ProviderDone()],
        ]
    )

    def factory(_settings: Any) -> FakeProvider:
        return provider

    code = main(
        ["--cwd", str(tmp_path), "--session", str(session_path), "--context-limit", "100"],
        provider_factory=factory,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "compacted context" in out
    stored = JsonlSessionStorage.load(session_path)
    messages = stored.messages()
    assert len(messages) == 2
    assert isinstance(messages[0], UserMessage)
    assert "short summary" in messages[0].content
    assert provider.requests[1].system_prompt == SUMMARY_SYSTEM_PROMPT
