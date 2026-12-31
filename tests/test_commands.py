import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from mini_agent.messages import AssistantMessage, Message, ToolCall, UserMessage
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_coding.commands import CommandRegistry, CommandResult, default_commands
from mini_coding.config import Settings
from mini_coding.session import CodingSession
from mini_coding.trust import TrustStore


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
    assert "unknown command" in _text(result)


async def test_help_lists_commands(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/help")

    assert result is not None
    output = _text(result)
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
    assert "read" in _text(tools)
    assert "grep" in _text(tools)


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

    assert empty is not None and "no history yet" in _text(empty)
    assert invalid is not None and "usage" in _text(invalid)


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
    assert "compacted context" in _text(result)
    assert session.storage is not None
    stored = JsonlSessionStorage.load(session.storage.path)
    messages = stored.messages()
    assert isinstance(messages[0], UserMessage)
    assert "short summary" in messages[0].content

    tree_result = await commands.dispatch(session, "/tree")
    assert tree_result is not None
    assert "compaction:" in _render(tree_result.output)


async def test_compact_command_reports_nothing_to_compact(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/compact")

    assert result is not None
    assert "nothing to compact" in _text(result)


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
    assert "20260101-000000-aaaaaa.jsonl" in _text(listing)

    created = await commands.dispatch(session, "/new")
    assert created is not None
    assert "new session" in _text(created)
    assert session.storage is not None
    assert session.storage.path != first_path
    assert session.storage.path.parent == sessions
    assert session.harness.messages == []

    listing = await commands.dispatch(session, "/sessions")
    assert listing is not None
    assert "20260101-000000-aaaaaa.jsonl" in _text(listing)
    assert " *" in _text(listing)

    resumed = await commands.dispatch(session, "/resume 20260101")
    assert resumed is not None
    assert "resumed" in _text(resumed)
    assert session.harness.messages == [UserMessage(content="first")]
    assert session.storage is not None
    assert session.storage.path == first_path

    by_number = await commands.dispatch(session, "/resume 2")
    assert by_number is not None
    assert "resumed" in _text(by_number)
    assert session.storage.path == first_path

    missing = await commands.dispatch(session, "/resume nope")
    assert missing is not None
    assert "session not found" in _text(missing)

    usage = await commands.dispatch(session, "/resume")
    assert usage is not None
    assert "usage:" in _text(usage)


def _text(result: CommandResult | None) -> str:
    assert result is not None
    assert isinstance(result.output, str)
    return result.output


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
    assert "labeled" in _text(labeled)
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
    assert "forked" in _text(forked)
    assert session.harness.messages == [UserMessage(content="hi")]

    missing = await commands.dispatch(session, "/fork zzzz")
    assert missing is not None
    assert "not found" in _text(missing)

    usage = await commands.dispatch(session, "/fork")
    assert usage is not None
    assert "usage:" in _text(usage)

    bad_label = await commands.dispatch(session, "/label onlyid")
    assert bad_label is not None
    assert "usage:" in _text(bad_label)


async def test_exit_command_requests_shutdown(tmp_path: Path) -> None:
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/exit")

    assert result == CommandResult(should_exit=True)


async def test_history_command_truncates_long_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    long_prompt = "word " * 30
    (home / "history.jsonl").write_text(f'"{long_prompt.strip()}"\n', encoding="utf-8")
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/history")

    assert result is not None
    output = _text(result)
    assert "..." in output
    assert "word word" in output


async def test_compact_command_reports_provider_failure(tmp_path: Path) -> None:
    class FailingProvider:
        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: Any,
            cache_key: str | None = None,
        ) -> AsyncIterator[ProviderEvent]:
            raise ProviderError("boom")
            yield ProviderDone()

    session = await _session(
        tmp_path,
        FailingProvider(),
        [UserMessage(content="a" * 400), AssistantMessage(content="b" * 400)],
        compact_keep_tokens=1,
    )
    commands = default_commands()

    result = await commands.dispatch(session, "/compact")

    assert result is not None
    output = _text(result)
    assert "compaction failed" in output
    assert "boom" in output


async def test_session_commands_report_empty_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    sessions = await commands.dispatch(session, "/sessions")
    resume = await commands.dispatch(session, "/resume 1")
    skills = await commands.dispatch(session, "/skills")
    prompts = await commands.dispatch(session, "/prompt")
    missing_prompt = await commands.dispatch(session, "/prompt nope")
    mcp = await commands.dispatch(session, "/mcp")

    assert sessions is not None and "no sessions yet" in _text(sessions)
    assert resume is not None and "no sessions yet" in _text(resume)
    assert skills is not None and "no skills available" in _text(skills)
    assert prompts is not None and "prompts: (none)" in _text(prompts)
    assert missing_prompt is not None and "prompt template not found" in _text(missing_prompt)
    assert mcp is not None and "no MCP servers connected" in _text(mcp)


async def test_prompt_command_expands_template(tmp_path: Path) -> None:
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()
    (prompts_dir / "review.md").write_text("Review $1 with $ARGUMENTS", encoding="utf-8")
    TrustStore().trust(tmp_path)
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    listing = await commands.dispatch(session, "/prompt")
    expanded = await commands.dispatch(session, "/prompt review src/app.py strict")

    assert listing is not None and "review" in _text(listing)
    assert expanded == CommandResult(prompt="Review src/app.py with src/app.py strict")


async def test_resume_reports_broken_session_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("MINI_HOME", str(home))
    (sessions / "broken.jsonl").write_text("{not json\n", encoding="utf-8")
    session = await _session(tmp_path, FakeProvider())
    commands = default_commands()

    result = await commands.dispatch(session, "/resume broken")

    assert result is not None
    assert "error:" in _text(result)


async def test_session_commands_without_persistence(tmp_path: Path) -> None:
    session = await CodingSession.create(_settings(tmp_path), FakeProvider(), storage=None)
    commands = default_commands()

    tree = await commands.dispatch(session, "/tree")
    fork = await commands.dispatch(session, "/fork abc")
    label = await commands.dispatch(session, "/label abc text")

    assert tree is not None and "session persistence is disabled" in _text(tree)
    assert fork is not None and "session persistence is disabled" in _text(fork)
    assert label is not None and "session persistence is disabled" in _text(label)


async def test_tree_describes_tool_calls_compaction_and_model_change(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])
    session = await _session(tmp_path, provider)
    assert session.storage is not None
    session.storage.append_message(
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="write", arguments={"path": "a.txt"})],
        )
    )
    session.set_model("m2")
    session.fork(session.storage.entries[0].id)
    commands = default_commands()

    tree_result = await commands.dispatch(session, "/tree")

    assert tree_result is not None
    tree_text = _render(tree_result.output)
    assert "assistant: write" in tree_text
    assert "model: m2" in tree_text
    assert "leaf" in tree_text


async def test_fork_and_label_report_session_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])
    session = await _session(tmp_path, provider)
    commands = default_commands()
    _ = [event async for event in session.prompt("hi")]
    assert session.storage is not None
    entry_id = session.storage.entries[0].id

    def fail_fork(entry: str) -> None:
        raise SessionError("cannot fork")

    monkeypatch.setattr(session, "fork", fail_fork)
    forked = await commands.dispatch(session, f"/fork {entry_id}")
    assert forked is not None and "cannot fork" in _text(forked)

    def fail_label(entry: str, text: str) -> None:
        raise SessionError("cannot label")

    monkeypatch.setattr(session, "label", fail_label)
    labeled = await commands.dispatch(session, f"/label {entry_id} x")
    assert labeled is not None and "cannot label" in _text(labeled)

    missing = await commands.dispatch(session, "/label zzzz x")
    assert missing is not None and "not found" in _text(missing)


def test_resolve_entry_rejects_empty_token() -> None:
    from mini_coding.commands import _resolve_entry

    assert _resolve_entry([], "") is None
