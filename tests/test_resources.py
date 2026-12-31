from pathlib import Path

import pytest

from mini_coding.resources import (
    discover_prompts,
    discover_skills,
    expand_prompt_template,
    has_project_resources,
    parse_frontmatter,
    skill_index_entries,
)
from mini_coding.trust import TrustStore


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_parse_frontmatter_handles_meta_and_plain_text() -> None:
    meta, body = parse_frontmatter('---\nname: demo\ndescription: "Does things"\n---\nBody here\n')
    assert meta == {"name": "demo", "description": "Does things"}
    assert body == "Body here"

    meta, body = parse_frontmatter("plain body\n")
    assert meta == {}
    assert body == "plain body"

    meta, body = parse_frontmatter("---\nname: broken\nBody")
    assert meta == {}
    assert body == "---\nname: broken\nBody"


def test_discover_skills_parses_sources_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    monkeypatch.setenv("MINI_HOME", str(home))
    _write(
        home / "skills" / "user-skill" / "SKILL.md",
        "---\nname: alpha\ndescription: from user\n---\nUser body\n",
    )
    _write(
        home / "skills" / "shared" / "SKILL.md",
        "---\nname: shared\ndescription: user version\n---\n",
    )
    _write(
        workspace / "skills" / "demo" / "SKILL.md",
        "---\nname: demo\ndescription: does things\n---\nDemo body\n",
    )
    _write(
        workspace / "skills" / "shared" / "SKILL.md",
        "---\nname: shared\ndescription: project version\n---\n",
    )
    _write(workspace / "skills" / "plain" / "SKILL.md", "No frontmatter body\n")

    skills = discover_skills(workspace)

    assert [skill.name for skill in skills] == ["alpha", "demo", "plain", "shared"]
    by_name = {skill.name: skill for skill in skills}
    assert by_name["alpha"].source == "user"
    assert by_name["alpha"].body == "User body"
    assert by_name["demo"].source == "project"
    assert by_name["demo"].description == "does things"
    assert by_name["plain"].description == ""
    assert by_name["shared"].description == "project version"

    entries = skill_index_entries(skills, workspace)
    assert "demo: does things (skills/demo/SKILL.md)" in entries
    assert "plain (skills/plain/SKILL.md)" in entries
    assert any(entry.startswith("alpha: from user (") for entry in entries)

    user_only = discover_skills(workspace, include_project=False)
    assert [skill.name for skill in user_only] == ["alpha", "shared"]
    assert user_only[1].description == "user version"


def test_discover_prompts_and_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    monkeypatch.setenv("MINI_HOME", str(home))
    _write(home / "prompts" / "review.md", "Review $1 carefully")
    _write(workspace / "prompts" / "review.md", "Project review of $1")
    _write(workspace / "prompts" / "summarize.md", "Summarize $ARGUMENTS")

    prompts = discover_prompts(workspace)
    assert [template.name for template in prompts] == ["review", "summarize"]
    by_name = {template.name: template for template in prompts}
    assert by_name["review"].source == "project"
    assert by_name["review"].body == "Project review of $1"

    user_only = discover_prompts(workspace, include_project=False)
    assert [template.name for template in user_only] == ["review"]
    assert user_only[0].body == "Review $1 carefully"


def test_expand_prompt_template_arguments() -> None:
    template = "Check $1 and $2 with $ARGUMENTS; list $@; cost $$5; missing $4"

    expanded = expand_prompt_template(template, "src/a.py strict mode")

    assert expanded == (
        "Check src/a.py and strict with src/a.py strict mode; "
        "list src/a.py strict mode; cost $5; missing "
    )
    assert expand_prompt_template(template, "") == template
    assert expand_prompt_template(template, "   ") == template


def test_has_project_resources(tmp_path: Path) -> None:
    assert not has_project_resources(tmp_path)

    workspace = tmp_path / "ws"
    (workspace / "prompts").mkdir(parents=True)
    assert not has_project_resources(workspace)

    (workspace / "prompts" / "p.md").write_text("hi", encoding="utf-8")
    assert has_project_resources(workspace)

    agents = tmp_path / "ws2"
    agents.mkdir()
    (agents / "AGENTS.md").write_text("rules", encoding="utf-8")
    assert has_project_resources(agents)

    mcp = tmp_path / "ws3"
    mcp.mkdir()
    (mcp / ".mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    assert has_project_resources(mcp)


def test_trust_store_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("MINI_HOME", str(home))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = TrustStore()

    assert not store.is_trusted(workspace)
    assert store.trusted() == set()

    store.trust(workspace)

    assert store.is_trusted(workspace)
    assert TrustStore().is_trusted(workspace)
    assert store.path == home / "trust.json"
    assert store.path.exists()

    store.path.write_text("not json", encoding="utf-8")
    assert TrustStore().trusted() == set()
    assert not TrustStore().is_trusted(workspace)

    TrustStore().trust(workspace)
    assert TrustStore().is_trusted(workspace)
