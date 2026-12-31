import io
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from mini_agent.messages import AssistantMessage, Message, UserMessage
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.usage import Usage
from mini_ai.fake import FakeProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_coding.commands import CommandRegistry, CommandResult, default_commands
from mini_coding.config import Settings
from mini_coding.session import CodingSession


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, approval_mode="auto", **overrides)


async def _session(
    tmp_path: Path,
    provider: Any,
    messages: list[Message] | None = None,
    **settings_overrides: Any,
) -> CodingSession:
    storage = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    for message in messages or []:
        storage.append_message(message)
    return await CodingSession.create(
        _settings(tmp_path, **settings_overrides), provider, storage=storage
    )


async def test_dispatch_ignores_plain_prompts_and_reports_unknown(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    assert await commands.dispatch(session, "hello") is None
    result = await commands.dispatch(session, "/nope")
    assert result is not None
    assert "unknown command" in (result.output or "")


async def test_help_lists_commands(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/help")

    assert result is not None
    output = result.output or ""
    for name in ("/help", "/usage", "/tools", "/model", "/compact", "/sessions", "/resume"):
        assert name in output
    assert commands.get("/help") is not None
    assert len(commands.help_lines()) == len(commands.names())


async def test_registry_supports_custom_commands(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    registry = CommandRegistry()

    async def echo(session: CodingSession, args: str) -> CommandResult:
        return CommandResult(output=f"got {args}")

    registry.register("/echo", echo, help="echo arguments")

    assert await registry.dispatch(session, "/echo hi there") == CommandResult(
        output="got hi there"
    )


async def test_usage_and_tools_commands(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()
    session.tracker.record_turn(Usage(10, 5))

    usage = await commands.dispatch(session, "/usage")
    assert usage is not None
    assert usage.output == "usage: in=10 out=5 total=15 turns=1"

    tools = await commands.dispatch(session, "/tools")
    assert tools is not None
    assert "read" in (tools.output or "")
    assert "grep" in (tools.output or "")


async def test_history_command_lists_recent_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (home / "history.jsonl").write_text('"first"\n"second\\nline"\n', encoding="utf-8")
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/history 1")

    assert result is not None
    assert result.output == "2. second line"


async def test_history_command_handles_empty_and_invalid_args(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    empty = await commands.dispatch(session, "/history")
    invalid = await commands.dispatch(session, "/history abc")

    assert empty is not None and "no history yet" in (empty.output or "")
    assert invalid is not None and "usage" in (invalid.output or "")


async def test_model_command_updates_provider(tmp_path: Path) -> None:
    provider = OpenAICompatibleProvider(api_key="k", base_url="http://example.test/v1", model="m1")
    session = await _session(tmp_path, provider)
    commands = default_commands()

    current = await commands.dispatch(session, "/model")
    assert current is not None
    assert current.output == "model: m1"

    changed = await commands.dispatch(session, "/model m2")
    assert changed is not None
    assert changed.output == "model set to m2"
    assert provider.model == "m2"
    assert session.model == "m2"


async def test_compact_command_rewrites_session(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("short summary"), ProviderDone()]])
    session = await _session(
        tmp_path,
        provider,
        [UserMessage(content="a" * 400), AssistantMessage(content="b" * 400)],
        compact_keep_tokens=1,
    )
    commands = default_commands()

    result = await commands.dispatch(session, "/compact")

    assert result is not None
    assert "compacted context" in (result.output or "")
    assert session.storage is not None
    stored = JsonlSessionStorage.load(session.storage.path)
    messages = stored.messages()
    assert isinstance(messages[0], UserMessage)
    assert "short summary" in messages[0].content


async def test_compact_command_reports_nothing_to_compact(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/compact")

    assert result is not None
    assert "nothing to compact" in (result.output or "")


async def test_new_sessions_and_resume_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("MINI_HOME", str(home))
    first_path = sessions / "20260101-000000-aaaaaa.jsonl"
    storage = JsonlSessionStorage.create(first_path, metadata={})
    storage.append_message(UserMessage(content="first"))
    session = await CodingSession.create(_settings(tmp_path), FakeProvider(), storage=storage)
    commands = default_commands()

    listing = await commands.dispatch(session, "/sessions")
    assert listing is not None
    assert "20260101-000000-aaaaaa.jsonl" in (listing.output or "")

    created = await commands.dispatch(session, "/new")
    assert created is not None
    assert "new session" in (created.output or "")
    assert session.storage is not None
    assert session.storage.path != first_path
    assert session.storage.path.parent == sessions
    assert session.harness.messages == []

    listing = await commands.dispatch(session, "/sessions")
    assert listing is not None
    assert "20260101-000000-aaaaaa.jsonl" in (listing.output or "")
    assert " *" in (listing.output or "")

    resumed = await commands.dispatch(session, "/resume 20260101")
    assert resumed is not None
    assert "resumed" in (resumed.output or "")
    assert session.harness.messages == [UserMessage(content="first")]
    assert session.storage is not None
    assert session.storage.path == first_path

    missing = await commands.dispatch(session, "/resume nope")
    assert missing is not None
    assert "session not found" in (missing.output or "")

    usage = await commands.dispatch(session, "/resume")
    assert usage is not None
    assert "usage:" in (usage.output or "")


def _render(output: object) -> str:
    buffer = io.StringIO()
    Console(file=buffer, width=200).print(output)
    return buffer.getvalue()


async def test_tree_fork_and_label_commands(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])
    session = await _session(tmp_path, provider)
    commands = default_commands()
    _ = [event async for event in session.prompt("hi")]
    assert session.storage is not None
    entries = session.storage.entries
    assert len(entries) == 2
    user_entry = entries[0]

    labeled = await commands.dispatch(session, f"/label {user_entry.id} start")
    assert labeled is not None
    assert "labeled" in (labeled.output or "")
    assert session.storage.labels() == {user_entry.id: "start"}

    tree_result = await commands.dispatch(session, "/tree")
    assert tree_result is not None
    tree_text = _render(tree_result.output)
    assert "session" in tree_text
    assert "user: hi" in tree_text
    assert "assistant: reply" in tree_text
    assert "[start]" in tree_text
    assert "●" in tree_text

    forked = await commands.dispatch(session, f"/fork {user_entry.id}")
    assert forked is not None
    assert "forked" in (forked.output or "")
    assert session.harness.messages == [UserMessage(content="hi")]

    missing = await commands.dispatch(session, "/fork zzzz")
    assert missing is not None
    assert "not found" in (missing.output or "")

    usage = await commands.dispatch(session, "/fork")
    assert usage is not None
    assert "usage:" in (usage.output or "")

    bad_label = await commands.dispatch(session, "/label onlyid")
    assert bad_label is not None
    assert "usage:" in (bad_label.output or "")


async def test_exit_command_requests_shutdown(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/exit")

    assert result == CommandResult(should_exit=True)
