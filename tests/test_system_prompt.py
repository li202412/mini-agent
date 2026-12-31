from pathlib import Path
from typing import Any

import pytest

from mini_agent.provider_events import ProviderDone, TextDelta
from mini_ai.fake import FakeProvider
from mini_coding.cli import main
from mini_coding.config import Settings
from mini_coding.session import CodingSession
from mini_coding.system_prompt import (
    TOOL_GUIDELINES,
    PromptResources,
    build_system_prompt,
    discover_agents_md,
)
from mini_coding.tools import resolve_shell
from mini_coding.trust import TrustStore


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(api_key="test", workspace=tmp_path, **overrides)


def test_build_system_prompt_is_deterministic_and_ordered(tmp_path: Path) -> None:
    settings = _settings(tmp_path, system_prompt="Base role prompt.")
    resources = PromptResources(
        agents_md="Follow repo rules.",
        skills=("demo: does things (skills/demo/SKILL.md)",),
        extra=("Extra note.",),
    )

    prompt = build_system_prompt(settings, resources)

    assert prompt == build_system_prompt(settings, resources)
    base = prompt.index("Base role prompt.")
    workspace = prompt.index(f"Workspace: {settings.workspace}")
    guidelines = prompt.index(TOOL_GUIDELINES)
    agents = prompt.index("Project instructions (AGENTS.md):\nFollow repo rules.")
    skills = prompt.index("Available skills:\n- demo: does things (skills/demo/SKILL.md)")
    extra = prompt.index("Extra note.")
    assert base < workspace < guidelines < agents < skills < extra


def test_build_system_prompt_skips_empty_sections(tmp_path: Path) -> None:
    prompt = build_system_prompt(_settings(tmp_path, system_prompt=""), PromptResources())

    assert prompt.startswith("Workspace: ")
    assert "AGENTS.md" not in prompt
    assert "Available skills" not in prompt
    assert "\n\n\n" not in prompt


def test_build_system_prompt_reports_resolved_shell(tmp_path: Path) -> None:
    prompt = build_system_prompt(_settings(tmp_path, system_prompt=""), PromptResources())

    assert f"Shell: {resolve_shell().description}" in prompt


def test_discover_agents_md_reads_user_and_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))

    assert discover_agents_md(workspace) == ""

    (home / "AGENTS.md").write_text("user rules\n", encoding="utf-8")
    (workspace / "AGENTS.md").write_text("project rules\n", encoding="utf-8")

    assert discover_agents_md(workspace) == "user rules\n\nproject rules"


async def test_coding_session_injects_agents_md_unless_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (workspace / "AGENTS.md").write_text("ALWAYS RUN TESTS", encoding="utf-8")
    TrustStore().trust(workspace)
    provider = FakeProvider()

    session = await CodingSession.create(_settings(workspace), provider)
    assert "ALWAYS RUN TESTS" in session.harness.config.system_prompt

    disabled = await CodingSession.create(_settings(workspace, agents_md_enabled=False), provider)
    assert "ALWAYS RUN TESTS" not in disabled.harness.config.system_prompt


async def test_untrusted_project_agents_md_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (workspace / "AGENTS.md").write_text("ALWAYS RUN TESTS", encoding="utf-8")

    session = await CodingSession.create(_settings(workspace), FakeProvider())

    assert "ALWAYS RUN TESTS" not in session.harness.config.system_prompt


def test_cli_no_agents_md_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    (workspace / "AGENTS.md").write_text("SECRET RULES", encoding="utf-8")
    TrustStore().trust(workspace)
    provider = FakeProvider(script=[[TextDelta("ok"), ProviderDone()]])

    def factory(_settings: Any) -> FakeProvider:
        return provider

    code = main(
        ["--no-session", "--no-agents-md", "--cwd", str(workspace), "hi"],
        provider_factory=factory,
    )
    capsys.readouterr()

    assert code == 0
    assert "SECRET RULES" not in provider.requests[0].system_prompt
