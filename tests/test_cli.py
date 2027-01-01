import asyncio
from pathlib import Path
from typing import Any

import pytest

from mini_agent.messages import ToolCall, UserMessage
from mini_agent.provider_events import ProviderDone, TextDelta, ToolCallReady
from mini_agent.session import JsonlSessionStorage
from mini_agent.tools import AgentToolResult, ToolContext, ToolRegistry
from mini_agent.usage import Usage
from mini_ai.fake import FakeProvider
from mini_coding.cli import main
from mini_coding.trust import TrustStore


def _slow_tools(delay: float | None, marker: Path | None = None) -> ToolRegistry:
    """Build a registry with one tool that sleeps (or waits forever when delay is None)."""

    class SlowTool:
        name = "slow"
        description = "sleep before finishing"
        parameters: dict[str, Any] = {"type": "object", "properties": {}}

        async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
            if delay is None:
                await asyncio.Event().wait()
            else:
                await asyncio.sleep(delay)
            if marker is not None:
                marker.write_text("done", encoding="utf-8")
            return AgentToolResult("done")

    return ToolRegistry([SlowTool()])


def _factory(provider: FakeProvider) -> Any:
    def create(_settings: Any) -> FakeProvider:
        return provider

    return create


def test_one_shot_prints_reply(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    provider = FakeProvider(script=[[TextDelta("Hello "), TextDelta("world"), ProviderDone()]])
    code = main(
        ["--no-session", "--cwd", str(tmp_path), "say hi"],
        provider_factory=_factory(provider),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "Hello world" in out
    assert provider.requests[0].messages[0].content == "say hi"


def test_one_shot_warns_on_length_truncation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = FakeProvider(script=[[TextDelta("cut"), ProviderDone(finish_reason="length")]])
    code = main(
        ["--no-session", "--cwd", str(tmp_path), "say hi"],
        provider_factory=_factory(provider),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "truncated" in out


def test_one_shot_persists_and_resumes_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_path = tmp_path / "chat.jsonl"
    first = FakeProvider(script=[[TextDelta("first answer"), ProviderDone()]])
    assert (
        main(
            ["--cwd", str(tmp_path), "--session", str(session_path), "first question"],
            provider_factory=_factory(first),
        )
        == 0
    )
    capsys.readouterr()

    stored = JsonlSessionStorage.load(session_path)
    assert [type(message).__name__ for message in stored.messages()] == [
        "UserMessage",
        "AssistantMessage",
    ]

    second = FakeProvider(script=[[TextDelta("second answer"), ProviderDone()]])
    assert (
        main(
            ["--cwd", str(tmp_path), "--session", str(session_path), "second question"],
            provider_factory=_factory(second),
        )
        == 0
    )
    capsys.readouterr()

    sent = second.requests[0].messages
    assert [message.content for message in sent[:2]] == ["first question", "first answer"]


def test_missing_api_key_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("MINI_API_KEY", raising=False)
    monkeypatch.delenv("MINI_BASE_URL", raising=False)

    code = main(["--no-session", "--cwd", str(tmp_path), "hello"])

    assert code == 2
    assert "missing API key" in capsys.readouterr().out


def test_invalid_api_key_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MINI_API_KEY", "你的key")

    code = main(["--no-session", "--cwd", str(tmp_path), "hello"])

    assert code == 2
    assert "invalid API key" in capsys.readouterr().out


def test_interactive_chat_exits_on_quit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["hi there", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(provider))

    assert code == 0
    assert "reply" in capsys.readouterr().out
    assert len(provider.requests) == 1


def test_interactive_usage_command_reports_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["hi", "/usage", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(
        script=[[TextDelta("reply"), ProviderDone(usage=Usage(input_tokens=10, output_tokens=5))]]
    )

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(provider))

    out = capsys.readouterr().out
    assert code == 0
    assert "tokens: in=10 out=5" in out
    assert "usage: in=10 out=5 total=15 turns=1" in out


def test_interactive_help_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["/help", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(FakeProvider()))

    out = capsys.readouterr().out
    assert code == 0
    assert "/usage" in out
    assert "/tools" in out
    assert "/compact" in out


def test_yolo_allows_tool_calls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(
                        id="c1",
                        name="write",
                        arguments={"path": "note.txt", "content": "hi"},
                    )
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    code = main(
        ["--no-session", "--yolo", "--cwd", str(tmp_path), "write a note"],
        provider_factory=_factory(provider),
    )
    capsys.readouterr()

    assert code == 0
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hi"


def test_non_interactive_denies_unapproved_tool_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("MINI_APPROVAL", raising=False)
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(
                    ToolCall(
                        id="c1",
                        name="write",
                        arguments={"path": "note.txt", "content": "hi"},
                    )
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "write a note"],
        provider_factory=_factory(provider),
    )
    out = capsys.readouterr().out

    assert code == 0
    assert not (tmp_path / "note.txt").exists()
    assert "denied" in out
    assert "--yolo" in out


def test_interactive_trust_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (workspace / "AGENTS.md").write_text("PROJECT RULES", encoding="utf-8")
    answers = iter(["y", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(
        ["--no-session", "--cwd", str(workspace)],
        provider_factory=_factory(FakeProvider()),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "trusted" in out
    assert TrustStore().is_trusted(workspace)


def test_interactive_trust_prompt_for_mcp_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (workspace / ".mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    answers = iter(["y", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(
        ["--no-session", "--cwd", str(workspace)],
        provider_factory=_factory(FakeProvider()),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "trusted" in out
    assert TrustStore().is_trusted(workspace)


def test_interactive_skills_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    skill_dir = workspace / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: does things\n---\nBody\n", encoding="utf-8"
    )
    monkeypatch.setenv("MINI_HOME", str(home))
    TrustStore().trust(workspace)
    answers = iter(["/skills", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(
        ["--no-session", "--cwd", str(workspace)],
        provider_factory=_factory(FakeProvider()),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "demo: does things" in out


def test_prompt_template_command_sends_expanded_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    prompts_dir = workspace / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "review.md").write_text("Review $1 with $ARGUMENTS", encoding="utf-8")
    monkeypatch.setenv("MINI_HOME", str(home))
    TrustStore().trust(workspace)
    provider = FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])
    answers = iter(["/prompt review src/app.py strict", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(
        ["--no-session", "--cwd", str(workspace)],
        provider_factory=_factory(provider),
    )

    capsys.readouterr()
    assert code == 0
    assert provider.requests[0].messages[0] == UserMessage(
        content="Review src/app.py with src/app.py strict"
    )


def test_no_parallel_tools_flag_disables_parallelism(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: list[Any] = []

    def factory(settings: Any) -> FakeProvider:
        captured.append(settings)
        return FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    code = main(
        ["--no-session", "--no-parallel-tools", "--cwd", str(tmp_path), "hi"],
        provider_factory=factory,
    )
    capsys.readouterr()

    assert code == 0
    assert captured[0].parallel_tool_calls is False


def test_parallel_tools_enabled_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MINI_PARALLEL_TOOLS", raising=False)
    captured: list[Any] = []

    def factory(settings: Any) -> FakeProvider:
        captured.append(settings)
        return FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "hi"],
        provider_factory=factory,
    )
    capsys.readouterr()

    assert code == 0
    assert captured[0].parallel_tool_calls is True


def test_repl_steers_running_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("mini_coding.cli._stdin_is_interactive", lambda: True)
    monkeypatch.setattr(
        "mini_coding.session.create_coding_tools",
        lambda **_kwargs: _slow_tools(0.2, tmp_path / "done.txt"),
    )
    answers = iter(["go", "please focus", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="slow", arguments={})),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    code = main(
        ["--no-session", "--yolo", "--cwd", str(tmp_path)],
        provider_factory=_factory(provider),
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "steer queued" in out
    assert UserMessage(content="please focus") in provider.requests[1].messages


def test_repl_cancel_command_stops_running_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("mini_coding.cli._stdin_is_interactive", lambda: True)
    monkeypatch.setattr(
        "mini_coding.session.create_coding_tools",
        lambda **_kwargs: _slow_tools(None),
    )
    answers = iter(["go", "/cancel", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="slow", arguments={})),
                ProviderDone("tool_calls"),
            ]
        ]
    )

    code = main(
        ["--no-session", "--yolo", "--cwd", str(tmp_path)],
        provider_factory=_factory(provider),
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "cancelling" in out
    assert "cancelled" in out


def test_repl_eof_during_run_finishes_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("mini_coding.cli._stdin_is_interactive", lambda: True)
    monkeypatch.setattr(
        "mini_coding.session.create_coding_tools",
        lambda **_kwargs: _slow_tools(0.05, tmp_path / "done.txt"),
    )
    answers = iter(["go"])

    def fake_input(_prompt: str = "") -> str:
        try:
            return next(answers)
        except StopIteration as exc:
            raise EOFError from exc

    monkeypatch.setattr("builtins.input", fake_input)
    provider = FakeProvider(
        script=[
            [
                ToolCallReady(ToolCall(id="c1", name="slow", arguments={})),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("finished"), ProviderDone()],
        ]
    )

    code = main(
        ["--no-session", "--yolo", "--cwd", str(tmp_path)],
        provider_factory=_factory(provider),
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "finished" in out
    assert (tmp_path / "done.txt").read_text(encoding="utf-8") == "done"


def test_invalid_config_file_reports_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "mini-home"
    home.mkdir()
    (home / "config.toml").write_text("unknown_key = 1\n", encoding="utf-8")

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "hi"],
        provider_factory=_factory(FakeProvider()),
    )
    out = capsys.readouterr().out

    assert code == 2
    assert "error:" in out


def test_repl_joins_multiline_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["first line \\", "second line", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(provider))

    out = capsys.readouterr().out
    assert code == 0
    assert provider.requests[0].messages[0].content == "first line\nsecond line"
    assert "ok" in out


def test_repl_persists_prompt_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("MINI_HOME", str(home))
    answers = iter(["hello there", "/history", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(provider))

    out = capsys.readouterr().out
    assert code == 0
    assert "1. hello there" in out
    assert "hello there" in (home / "history.jsonl").read_text(encoding="utf-8")


def test_repl_continuation_eof_cancels_partial_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["partial \\"])

    def fake_input(_prompt: str = "") -> str:
        try:
            return next(answers)
        except StopIteration as exc:
            raise EOFError from exc

    monkeypatch.setattr("builtins.input", fake_input)
    provider = FakeProvider(script=[[TextDelta("reply"), ProviderDone()]])

    code = main(["--no-session", "--cwd", str(tmp_path)], provider_factory=_factory(provider))

    capsys.readouterr()
    assert code == 0
    assert not provider.requests


def test_repl_exit_command_is_not_added_to_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("MINI_HOME", str(home))
    answers = iter(["/exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    code = main(
        ["--no-session", "--cwd", str(tmp_path)],
        provider_factory=_factory(FakeProvider()),
    )

    capsys.readouterr()
    assert code == 0
    history_file = home / "history.jsonl"
    assert not history_file.exists() or "/exit" not in history_file.read_text(encoding="utf-8")


def test_sessions_prune_keeps_newest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os

    home = tmp_path / "home"
    sessions = home / "sessions"
    subagents = sessions / "subagents"
    subagents.mkdir(parents=True)
    monkeypatch.setenv("MINI_HOME", str(home))
    files = []
    for index in range(4):
        path = sessions / f"2026010{index}-000000-aaaaaa.jsonl"
        path.write_text("", encoding="utf-8")
        os.utime(path, (1_700_000_000 + index * 100, 1_700_000_000 + index * 100))
        files.append(path)
    subagent_files = []
    for index in range(3):
        path = subagents / f"sub{index}.jsonl"
        path.write_text("", encoding="utf-8")
        os.utime(path, (1_700_000_000 + index * 100, 1_700_000_000 + index * 100))
        subagent_files.append(path)

    code = main(["sessions", "--prune", "--keep", "2"])

    out = capsys.readouterr().out
    assert code == 0
    assert "deleted 3" in out
    assert not files[0].exists()
    assert not files[1].exists()
    assert files[2].exists()
    assert files[3].exists()
    assert files[3].name in out.replace("\n", "")
    assert not subagent_files[0].exists()
    assert subagent_files[1].exists()
    assert subagent_files[2].exists()


def test_sessions_prune_rejects_invalid_keep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))

    assert main(["sessions", "--prune", "--keep", "0"]) == 2
    assert "--keep must be at least 1" in capsys.readouterr().out
    assert main(["sessions", "--keep", "2"]) == 2
    assert "--keep requires --prune" in capsys.readouterr().out


def test_config_flag_loads_custom_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "custom.toml"
    config.write_text('api_key = "test-key"\nmodel = "from-config"\n', encoding="utf-8")
    captured: list[Any] = []

    def factory(settings: Any) -> FakeProvider:
        captured.append(settings)
        return FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "--config", str(config), "hi"],
        provider_factory=factory,
    )
    capsys.readouterr()

    assert code == 0
    assert captured[0].model == "from-config"


def test_config_flag_invalid_toml_returns_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "broken.toml"
    config.write_text("model = [unterminated\n", encoding="utf-8")

    code = main(
        ["--no-session", "--cwd", str(tmp_path), "--config", str(config), "hi"],
        provider_factory=_factory(FakeProvider()),
    )

    assert code == 2
    assert "error:" in capsys.readouterr().out


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "minicoding" in capsys.readouterr().out
