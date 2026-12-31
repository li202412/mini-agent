import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from mini_agent.cancel import CancelToken
from mini_agent.events import SubagentFinished, SubagentStarted
from mini_agent.messages import Message, UserMessage
from mini_agent.provider import ProviderError
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.tools import ToolContext
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.render import Renderer
from mini_coding.session import CodingSession
from mini_coding.subagent import (
    MAX_SUBAGENT_DEPTH,
    SubagentTool,
)


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, approval_mode="auto", **overrides)


async def test_subagent_tool_validates_arguments(tmp_path: Path) -> None:
    tool = SubagentTool(provider=FakeProvider(), settings=_settings(tmp_path))
    ctx = ToolContext(workspace=tmp_path, cancel=CancelToken())

    missing = await tool.run({}, ctx)
    assert missing.is_error
    assert "task" in missing.content

    bad_agent = await tool.run({"task": "x", "agent": "nope"}, ctx)
    assert bad_agent.is_error
    assert "unknown agent" in bad_agent.content


async def test_subagent_tool_runs_isolated_child_and_persists_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("MINI_HOME", str(home))
    provider = FakeProvider(script=[[TextDelta("child answer"), ProviderDone()]])
    tool = SubagentTool(provider=provider, settings=_settings(tmp_path))
    emitted: list[Any] = []
    ctx = ToolContext(workspace=tmp_path, cancel=CancelToken(), emit=emitted.append)

    result = await tool.run({"task": "find things"}, ctx)

    assert not result.is_error
    assert result.content == "child answer"
    assert [type(event) for event in emitted] == [SubagentStarted, SubagentFinished]
    started = emitted[0]
    assert started.agent == "general"
    assert started.task == "find things"
    finished = emitted[1]
    assert finished.ok
    assert finished.summary == "child answer"
    assert finished.turns == 1

    request = provider.requests[0]
    assert request.messages == [UserMessage(content="find things")]
    assert "sub-agent" in request.system_prompt
    assert str(tmp_path) in request.system_prompt

    files = list((home / "sessions" / "subagents").glob("*.jsonl"))
    assert len(files) == 1
    stored = JsonlSessionStorage.load(files[0])
    assert [type(message).__name__ for message in stored.messages()] == [
        "UserMessage",
        "AssistantMessage",
    ]


async def test_explore_agent_uses_only_read_only_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "home"))
    provider = FakeProvider(script=[[TextDelta("found"), ProviderDone()]])
    tool = SubagentTool(provider=provider, settings=_settings(tmp_path))
    ctx = ToolContext(workspace=tmp_path, cancel=CancelToken())

    await tool.run({"task": "look around", "agent": "explore"}, ctx)
    explore_tools = [schema["function"]["name"] for schema in provider.requests[0].tools]
    assert explore_tools == ["read", "glob", "grep"]

    provider.script = [[TextDelta("did it"), ProviderDone()]]
    await tool.run({"task": "do it", "agent": "general"}, ctx)
    general_tools = [schema["function"]["name"] for schema in provider.requests[1].tools]
    assert general_tools == ["read", "write", "edit", "bash", "glob", "grep", "agent"]


async def test_general_subagent_respects_depth_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "home"))
    provider = FakeProvider(script=[[TextDelta("deep"), ProviderDone()]])
    tool = SubagentTool(
        provider=provider,
        settings=_settings(tmp_path),
        depth=MAX_SUBAGENT_DEPTH,
    )
    ctx = ToolContext(workspace=tmp_path, cancel=CancelToken())

    await tool.run({"task": "x"}, ctx)

    names = [schema["function"]["name"] for schema in provider.requests[0].tools]
    assert "agent" not in names


async def test_subagent_respects_parent_cancel(tmp_path: Path) -> None:
    tool = SubagentTool(provider=FakeProvider(), settings=_settings(tmp_path))
    cancel = CancelToken()
    cancel.cancel()

    result = await tool.run({"task": "x"}, ToolContext(workspace=tmp_path, cancel=cancel))

    assert result.is_error
    assert "Cancelled" in result.content


async def test_subagent_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "home"))

    class FailingProvider:
        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: CancelToken,
            cache_key: str | None = None,
        ) -> AsyncIterator[ProviderEvent]:
            raise ProviderError("boom")
            yield ProviderDone()  # pragma: no cover

    tool = SubagentTool(provider=FailingProvider(), settings=_settings(tmp_path))
    emitted: list[Any] = []

    result = await tool.run(
        {"task": "x"},
        ToolContext(workspace=tmp_path, cancel=CancelToken(), emit=emitted.append),
    )

    assert result.is_error
    assert "error" in result.content
    finished = emitted[-1]
    assert isinstance(finished, SubagentFinished)
    assert not finished.ok


async def test_coding_session_registers_agent_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "home"))
    session = await CodingSession.create(_settings(tmp_path), FakeProvider())

    assert "agent" in session.tools.names()


def test_renderer_shows_subagent_events() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))

    renderer.render(SubagentStarted(agent="explore", task="look around"))
    renderer.render(SubagentFinished(agent="explore", ok=True, summary="all good", turns=2))

    output = buffer.getvalue()
    assert "subagent" in output
    assert "explore" in output
    assert "look around" in output
    assert "2 turns" in output
    assert "all good" in output
