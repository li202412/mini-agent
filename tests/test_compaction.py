from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    CompactionFinished,
    CompactionStarted,
)
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta, ToolCallReady
from mini_agent.session import JsonlSessionStorage
from mini_agent.session.memory import (
    CONTINUATION_NOTICE,
    PRESERVED_REQUEST_HEADER,
    SUMMARY_HEADER,
    is_summary_message,
    preserved_request_from,
    summary_body,
    summary_message,
)
from mini_agent.tools import ToolRegistry
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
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
    plan_compaction,
    render_transcript,
    safe_split_index,
    summarize_messages,
    summary_request,
)
from mini_coding.session import CodingSession


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def _storage_with(tmp_path: Path, messages: list[Message]) -> JsonlSessionStorage:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    for message in messages:
        storage.append_message(message)
    return storage


def _expected_compaction_content(summary: str, request: str | None = None) -> str:
    content = f"{SUMMARY_HEADER}{summary}"
    if request:
        content += f"\n\n{PRESERVED_REQUEST_HEADER}{request}"
    return f"{content}\n\n{CONTINUATION_NOTICE}"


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
    assert result.summary == "summary text"
    assert result.preserved_request == "c" * 400
    assert first.content == _expected_compaction_content("summary text", "c" * 400)
    assert result.messages[1] == AssistantMessage(content="d" * 400)

    request = provider.requests[0]
    assert request.system_prompt == SUMMARY_SYSTEM_PROMPT
    assert request.tools == []
    assert len(request.messages) == 1
    summary_prompt = request.messages[0]
    assert isinstance(summary_prompt, UserMessage)
    assert render_transcript(history[:3]) in summary_prompt.content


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
    request_prompt = provider.requests[0].messages[0]
    assert isinstance(request_prompt, UserMessage)
    assert "a" * 400 in request_prompt.content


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
            UserMessage(content="a" * 200),
            AssistantMessage(content="b" * 1000),
            AssistantMessage(content="c" * 1000),
        ],
    )
    settings = _settings(tmp_path, context_limit=200, compact_keep_tokens=20)
    session = await CodingSession.create(settings, provider, storage=storage)

    events = [event async for event in session.prompt("go")]

    assert any(isinstance(event, CompactionStarted) for event in events)
    finished = next(event for event in events if isinstance(event, CompactionFinished))
    assert finished.removed == 2
    assert finished.tokens_after < finished.tokens_before
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"

    assert provider.requests[0].system_prompt == SUMMARY_SYSTEM_PROMPT
    sent = provider.requests[1].messages
    assert isinstance(sent[0], UserMessage)
    assert sent[0].content == _expected_compaction_content("summary", "a" * 200)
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


class _SummaryFailProvider:
    """Provider whose turn 1 calls a tool, then fails the mid-loop summary."""

    def __init__(self) -> None:
        self.calls = 0
        self.summary_calls = 0

    async def stream(
        self,
        messages: list[Message],
        *,
        system_prompt: str,
        tools: list[dict[str, Any]],
        cancel: CancelToken,
        cache_key: str | None = None,
    ) -> AsyncIterator[ProviderEvent]:
        if system_prompt == SUMMARY_SYSTEM_PROMPT:
            self.summary_calls += 1
            raise ProviderError("summary down", retryable=False)
        self.calls += 1
        if self.calls == 1:
            yield ToolCallReady(
                ToolCall(id="c1", name="write", arguments={"path": "a.txt", "content": "x"})
            )
            yield ProviderDone(usage=Usage(input_tokens=1430, output_tokens=10))
            return
        yield TextDelta("still done")
        yield ProviderDone(usage=Usage(input_tokens=50, output_tokens=5))


async def test_prompt_compacts_between_tool_turns(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(id="c1", name="write", arguments={"path": "a.txt", "content": "x"})
                ),
                ProviderDone(usage=Usage(input_tokens=1430, output_tokens=20)),
            ],
            [TextDelta("summary"), ProviderDone(usage=Usage(input_tokens=100, output_tokens=10))],
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=200, output_tokens=20))],
        ]
    )
    settings = _settings(
        tmp_path,
        context_limit=1800,
        compact_keep_tokens=8,
        approval_mode="auto",
        audit_log=False,
    )
    session = await CodingSession.create(settings, provider)

    events = [event async for event in session.prompt("hi")]

    summary_requests = [r for r in provider.requests if r.system_prompt == SUMMARY_SYSTEM_PROMPT]
    assert len(summary_requests) == 1
    kinds = [type(event).__name__ for event in events]
    first_turn = kinds.index("TurnFinished")
    assert kinds.index("CompactionStarted") > first_turn
    assert kinds.index("CompactionFinished") > kinds.index("CompactionStarted")
    assert kinds.index("CompactionFinished") < len(kinds) - 3

    assert provider.requests[0].system_prompt != SUMMARY_SYSTEM_PROMPT
    assert provider.requests[1].system_prompt == SUMMARY_SYSTEM_PROMPT
    assert len(provider.requests[2].messages) == 3
    assert isinstance(provider.requests[2].messages[0], UserMessage)
    assert provider.requests[2].messages[0].content.startswith(SUMMARY_HEADER)
    assert preserved_request_from(provider.requests[2].messages[0]) == "hi"

    turns = [event for event in events if hasattr(event, "usage")]
    assert turns[-1].usage == Usage(input_tokens=300, output_tokens=30)
    assert session.harness.messages[-1] == AssistantMessage(content="done")
    assert session.harness.messages[0].content.startswith(SUMMARY_HEADER)


async def test_mid_loop_compaction_failure_keeps_running(tmp_path: Path) -> None:
    provider = _SummaryFailProvider()
    settings = _settings(
        tmp_path,
        context_limit=1800,
        compact_keep_tokens=8,
        approval_mode="auto",
        audit_log=False,
    )
    session = await CodingSession.create(settings, provider)

    events = [event async for event in session.prompt("hi")]

    errors = [event for event in events if isinstance(event, AgentError)]
    assert len(errors) == 1
    assert "compaction failed" in errors[0].message
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"
    assert provider.summary_calls == 1
    assert provider.calls == 2
    assert session.harness.messages[-1] == AssistantMessage(content="still done")


async def test_before_turn_hook_sees_turn_numbers_and_events(tmp_path: Path) -> None:
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="unknown", arguments={})),
                ProviderDone(usage=Usage(input_tokens=10, output_tokens=5)),
            ],
            [TextDelta("second"), ProviderDone(usage=Usage(input_tokens=20, output_tokens=5))],
        ]
    )
    seen: list[int] = []

    async def hook(turn: int) -> AsyncIterator[AgentEvent]:
        seen.append(turn)
        if turn == 2:
            yield CompactionStarted(tokens_before=1)

    harness = AgentHarness(
        AgentHarnessConfig(
            provider=provider,
            system_prompt="sys",
            tools=ToolRegistry([]),
            workspace=tmp_path,
            max_turns=3,
            before_turn=hook,
        )
    )

    events = [event async for event in harness.prompt("go")]

    assert seen == [1, 2]
    assert any(isinstance(event, CompactionStarted) for event in events)
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"


def test_safe_split_index_never_orphans_parallel_tool_results() -> None:
    messages: list[Message] = [
        UserMessage(content="x" * 400),
        AssistantMessage(
            content="",
            tool_calls=[
                ToolCall(id="c1", name="read", arguments={"path": "a"}),
                ToolCall(id="c2", name="read", arguments={"path": "b"}),
            ],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 200),
        ToolResultMessage(tool_call_id="c2", name="read", content="z" * 200),
        AssistantMessage(content="done"),
    ]

    for keep in (1, 10, 30, 60, 120, 400):
        split = safe_split_index(messages, keep)
        older, recent = messages[:split], messages[split:]
        assert not (recent and isinstance(recent[0], ToolResultMessage)), (keep, split)
        assert not (older and isinstance(older[-1], AssistantMessage) and older[-1].tool_calls), (
            keep,
            split,
        )


async def test_compact_history_keeps_parallel_results_with_their_call(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary"), ProviderDone()]])
    history: list[Message] = [
        UserMessage(content="x" * 400),
        AssistantMessage(
            content="",
            tool_calls=[
                ToolCall(id="c1", name="read", arguments={"path": "a"}),
                ToolCall(id="c2", name="read", arguments={"path": "b"}),
            ],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 200),
        ToolResultMessage(tool_call_id="c2", name="read", content="z" * 200),
    ]
    settings = _settings(tmp_path, context_limit=600, compact_keep_tokens=10)

    result = await compact_history(
        history,
        provider=provider,
        settings=settings,
        cancel=CancelToken(),
    )

    assert result is not None
    compacted = result.messages
    assert isinstance(compacted[0], UserMessage)
    assert compacted[0].content.startswith(SUMMARY_HEADER)
    assistant_index = next(
        index for index, message in enumerate(compacted) if isinstance(message, AssistantMessage)
    )
    following = compacted[assistant_index + 1 :]
    tool_call_ids = [
        message.tool_call_id for message in following if isinstance(message, ToolResultMessage)
    ]
    assert tool_call_ids == ["c1", "c2"]


async def test_compact_history_pins_current_user_request(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary text"), ProviderDone()]])
    request = "Process part_1..part_8 in order and verify all eight out_N.txt files exist."
    history: list[Message] = [
        UserMessage(content=request),
        AssistantMessage(content="b" * 400),
        AssistantMessage(content="d" * 400),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.removed == 2
    assert result.summary == "summary text"
    assert result.preserved_request == request
    first = result.messages[0]
    assert isinstance(first, UserMessage)
    assert first.content == _expected_compaction_content("summary text", request)
    assert first.content.count(request) == 1
    assert preserved_request_from(first) == request
    assert result.messages[1] == AssistantMessage(content="d" * 400)
    summary_prompt = provider.requests[0].messages[0]
    assert isinstance(summary_prompt, UserMessage)
    assert render_transcript(history[:2]) in summary_prompt.content


async def test_compact_history_pins_latest_user_request(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary"), ProviderDone()]])
    history: list[Message] = [
        UserMessage(content="first request"),
        AssistantMessage(content="a" * 400),
        UserMessage(content="second request"),
        AssistantMessage(content="b" * 400),
        AssistantMessage(content="c" * 400),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.preserved_request == "second request"
    first = result.messages[0]
    assert isinstance(first, UserMessage)
    assert first.content == _expected_compaction_content("summary", "second request")
    assert "first request" not in first.content
    assert preserved_request_from(first) == "second request"


async def test_repeated_compaction_keeps_pinned_request(tmp_path: Path) -> None:
    request = "Process parts in order and verify all outputs."
    first_provider = FakeProvider(script=[[TextDelta("summary one"), ProviderDone()]])
    first = await compact_history(
        [
            UserMessage(content=request),
            AssistantMessage(content="a" * 400),
            AssistantMessage(content="b" * 400),
        ],
        provider=first_provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )
    assert first is not None
    assert first.preserved_request == request

    second_provider = FakeProvider(script=[[TextDelta("summary two"), ProviderDone()]])
    second = await compact_history(
        [
            first.messages[0],
            AssistantMessage(content="c" * 400),
            AssistantMessage(content="d" * 400),
        ],
        provider=second_provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert second is not None
    assert second.preserved_request == request
    first_message = second.messages[0]
    assert isinstance(first_message, UserMessage)
    assert first_message.content == _expected_compaction_content("summary two", request)
    second_older = [first.messages[0], AssistantMessage(content="c" * 400)]
    second_prompt = second_provider.requests[0].messages[0]
    assert isinstance(second_prompt, UserMessage)
    assert render_transcript(second_older) in second_prompt.content


async def test_compact_history_without_user_message_keeps_legacy_shape(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary text"), ProviderDone()]])
    history: list[Message] = [
        AssistantMessage(content="a" * 400),
        AssistantMessage(content="b" * 400),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.preserved_request is None
    first = result.messages[0]
    assert isinstance(first, UserMessage)
    assert first.content == _expected_compaction_content("summary text")


def test_summary_message_and_preserved_request_helpers() -> None:
    plain = summary_message("points")
    assert plain.content == _expected_compaction_content("points")
    assert preserved_request_from(plain) is None

    pinned = summary_message("points", "  exact request  ")
    assert pinned.content == _expected_compaction_content("points", "exact request")
    assert preserved_request_from(pinned) == "exact request"

    assert summary_message("points", "   ").content == _expected_compaction_content("points")
    assert preserved_request_from(UserMessage(content="plain")) is None
    assert preserved_request_from(AssistantMessage(content="x")) is None


async def test_compaction_entry_roundtrips_preserved_request(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary"), ProviderDone()]])
    request = "keep every exact constraint"
    history: list[Message] = [
        UserMessage(content=request),
        AssistantMessage(content="a" * 400),
        AssistantMessage(content="b" * 400),
    ]
    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )
    assert result is not None

    storage = _storage_with(tmp_path, history)
    storage.append_compaction(result)
    reloaded = JsonlSessionStorage.load(storage.path)

    messages = reloaded.messages()
    assert messages[0] == result.messages[0]
    assert isinstance(messages[0], UserMessage)
    assert preserved_request_from(messages[0]) == request
    entry = next(entry for entry in reloaded.entries if entry.kind == "compaction")
    assert entry.payload["preserved_request"] == request


def test_legacy_compaction_entry_without_preserved_request_replays(tmp_path: Path) -> None:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    storage.append_message(UserMessage(content="old request"))
    storage.append_entry("compaction", summary="old summary", kept_count=0)
    reloaded = JsonlSessionStorage.load(storage.path)

    messages = reloaded.messages()
    assert len(messages) == 1
    assert isinstance(messages[0], UserMessage)
    assert messages[0].content == _expected_compaction_content("old summary")


def test_render_transcript_formats_tool_turns() -> None:
    messages: list[Message] = [
        UserMessage(content="fix it"),
        AssistantMessage(
            content="reading",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a.py"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="boom", is_error=True),
    ]

    transcript = render_transcript(messages)

    assert "## User\nfix it" in transcript
    assert '## Assistant\nreading\n[tool call: read({"path": "a.py"})]' in transcript
    assert "## Tool result (read) [error]\nboom" in transcript
    request = summary_request(messages)
    assert len(request) == 1
    assert isinstance(request[0], UserMessage)
    assert transcript in request[0].content


async def test_summary_request_does_not_replay_raw_tool_turns(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("summary"), ProviderDone()]])
    history: list[Message] = [
        UserMessage(content="do the task"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="file body"),
        AssistantMessage(content="more"),
    ]

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=1),
        cancel=CancelToken(),
    )

    assert result is not None
    request = provider.requests[0]
    assert request.system_prompt == SUMMARY_SYSTEM_PROMPT
    assert request.tools == []
    assert len(request.messages) == 1
    only = request.messages[0]
    assert isinstance(only, UserMessage)
    assert 'tool call: read({"path": "a.txt"})' in only.content
    assert "file body" in only.content


def test_summary_message_ends_with_continuation_notice() -> None:
    message = summary_message("points", "request")
    assert message.content.endswith(f"\n\n{CONTINUATION_NOTICE}")
    assert preserved_request_from(message) == "request"


def test_summary_message_helpers_identify_summary_and_extract_body() -> None:
    plain = summary_message("points")
    pinned = summary_message("points", "exact request")
    assert is_summary_message(plain)
    assert is_summary_message(pinned)
    assert not is_summary_message(UserMessage(content="plain"))
    assert not is_summary_message(AssistantMessage(content="x"))
    assert summary_body(plain) == "points"
    assert summary_body(pinned) == "points"
    assert summary_body(UserMessage(content="plain")) is None
    # Legacy summary shape without the continuation notice or pinned request.
    legacy = UserMessage(content=f"{SUMMARY_HEADER}old points")
    assert summary_body(legacy) == "old points"


def test_plan_compaction_advances_past_summary_only_prefix() -> None:
    messages: list[Message] = [
        summary_message("old summary", "exact request"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "part_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 800),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c2", name="write", arguments={"path": "out_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c2", name="write", content="Wrote out_2.txt"),
    ]

    # 100-token keep budget greedily keeps both exchanges and leaves only the
    # previous summary in the prefix; compaction must advance to keep only the
    # newest exchange so the older real exchange is folded into the summary.
    assert plan_compaction(messages, keep_tokens=100) == 3


async def test_compaction_never_rewrites_a_summary_only_prefix(tmp_path: Path) -> None:
    history: list[Message] = [
        summary_message("old summary", "exact request"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "part_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 800),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c2", name="write", arguments={"path": "out_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c2", name="write", content="Wrote out_2.txt"),
    ]
    provider = FakeProvider(script=[[TextDelta("updated summary"), ProviderDone()]])

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=100),
        cancel=CancelToken(),
    )

    assert result is not None
    assert result.removed == 3
    assert result.kept_count == 2
    assert result.preserved_request == "exact request"
    assert [type(message).__name__ for message in result.messages] == [
        "UserMessage",
        "AssistantMessage",
        "ToolResultMessage",
    ]
    assert result.messages[1] == history[3]
    assert result.messages[2] == history[4]
    summary_prompt = provider.requests[0].messages[0]
    assert isinstance(summary_prompt, UserMessage)
    assert "## Previous summary\nold summary" in summary_prompt.content
    assert "y" * 800 in summary_prompt.content
    assert "exact request" not in summary_prompt.content


async def test_compact_history_returns_none_when_only_a_summary_and_one_exchange_exist(
    tmp_path: Path,
) -> None:
    history: list[Message] = [
        summary_message("old summary", "exact request"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "part_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="y" * 800),
    ]
    provider = FakeProvider()

    result = await compact_history(
        history,
        provider=provider,
        settings=_settings(tmp_path, compact_keep_tokens=20),
        cancel=CancelToken(),
    )

    assert result is None
    assert not provider.requests


async def test_prompt_skips_compaction_that_cannot_make_progress(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])
    storage = _storage_with(
        tmp_path,
        [
            summary_message("old summary", "exact request"),
            AssistantMessage(
                content="",
                tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "part_2.txt"})],
            ),
            ToolResultMessage(tool_call_id="c1", name="read", content="y" * 800),
        ],
    )
    settings = _settings(
        tmp_path,
        context_limit=200,
        compact_keep_tokens=100,
        approval_mode="auto",
        audit_log=False,
    )
    session = await CodingSession.create(settings, provider, storage=storage)

    events = [event async for event in session.prompt("hi")]

    assert not any(isinstance(event, CompactionStarted) for event in events)
    assert provider.requests and provider.requests[0].system_prompt != SUMMARY_SYSTEM_PROMPT
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "completed"


def test_render_transcript_uses_previous_summary_section_without_pinned_request() -> None:
    messages: list[Message] = [
        summary_message("progress so far", "verbatim request"),
        AssistantMessage(content="new work"),
    ]

    transcript = render_transcript(messages)

    assert "## Previous summary\nprogress so far" in transcript
    assert "verbatim request" not in transcript
    assert CONTINUATION_NOTICE not in transcript
    assert "## Assistant\nnew work" in transcript


def test_plan_compaction_advances_until_meaningful_content_is_folded_in() -> None:
    messages: list[Message] = [
        summary_message("old summary", "exact request"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="write", arguments={"path": "out_2.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="write", content="Wrote out_2.txt"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c2", name="read", arguments={"path": "part_3.txt"})],
        ),
        ToolResultMessage(tool_call_id="c2", name="read", content="y" * 4000),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c3", name="write", arguments={"path": "out_3.txt"})],
        ),
        ToolResultMessage(tool_call_id="c3", name="write", content="Wrote out_3.txt"),
    ]

    # The greedy split leaves only the tiny write exchange in the prefix (far
    # less than the 100-token minimum reclaim for an 800-token keep budget), so
    # the split advances to fold the read exchange in and keep only the final write.
    assert plan_compaction(messages, keep_tokens=800) == 5
