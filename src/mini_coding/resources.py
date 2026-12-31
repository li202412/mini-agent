"""Discover skills and prompt templates, and expand prompt templates."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mini_coding import paths

SKILL_FILENAME = "SKILL.md"
_TEMPLATE_TOKEN = re.compile(r"\$\$|\$ARGUMENTS|\$@|\$([1-9])")


@dataclass(frozen=True, slots=True)
class Skill:
    """One reusable instruction bundle loaded from a ``SKILL.md`` file."""

    name: str
    description: str
    path: Path
    body: str
    source: str


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    """One reusable prompt stored as a Markdown file."""

    name: str
    path: Path
    body: str
    source: str


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split optional ``---`` frontmatter key/value pairs from a document body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    meta: dict[str, str] = {}
    for index, line in enumerate(lines[1:], start=1):
        stripped = line.strip()
        if stripped == "---":
            body = "\n".join(lines[index + 1 :]).strip()
            return meta, body
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        meta[key.strip()] = value.strip().strip("\"'")
    # Unterminated frontmatter: treat the whole document as the body.
    return {}, text.strip()


def discover_skills(workspace: Path, *, include_project: bool = True) -> list[Skill]:
    """Load skills from the user config dir and, when trusted, the workspace."""
    roots: list[tuple[str, Path]] = [("user", paths.mini_home() / "skills")]
    if include_project:
        roots.append(("project", Path(workspace) / "skills"))
    by_name: dict[str, Skill] = {}
    for source, root in roots:
        if not root.is_dir():
            continue
        for skill_file in sorted(root.glob(f"*/{SKILL_FILENAME}")):
            skill = _load_skill(skill_file, source)
            if skill is not None:
                by_name[skill.name] = skill
    return [by_name[name] for name in sorted(by_name)]


def discover_prompts(workspace: Path, *, include_project: bool = True) -> list[PromptTemplate]:
    """Load prompt templates from the user config dir and, when trusted, the workspace."""
    roots: list[tuple[str, Path]] = [("user", paths.mini_home() / "prompts")]
    if include_project:
        roots.append(("project", Path(workspace) / "prompts"))
    by_name: dict[str, PromptTemplate] = {}
    for source, root in roots:
        if not root.is_dir():
            continue
        for template_file in sorted(root.glob("*.md")):
            try:
                body = template_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            by_name[template_file.stem] = PromptTemplate(
                name=template_file.stem,
                path=template_file,
                body=body,
                source=source,
            )
    return [by_name[name] for name in sorted(by_name)]


def skill_index_entries(skills: Sequence[Skill], workspace: Path) -> tuple[str, ...]:
    """Format skills as ``name: description (location)`` index lines."""
    root = Path(workspace).resolve()
    entries: list[str] = []
    for skill in skills:
        try:
            location = skill.path.resolve().relative_to(root).as_posix()
        except ValueError:
            location = str(skill.path)
        if skill.description:
            entries.append(f"{skill.name}: {skill.description} ({location})")
        else:
            entries.append(f"{skill.name} ({location})")
    return tuple(entries)


def has_project_resources(workspace: Path) -> bool:
    """Whether the workspace ships resources that require trust."""
    root = Path(workspace)
    if (root / "AGENTS.md").is_file():
        return True
    if (root / ".mcp.json").is_file():
        return True
    for folder in ("skills", "prompts"):
        directory = root / folder
        if directory.is_dir() and any(directory.iterdir()):
            return True
    return False


def expand_prompt_template(text: str, args: str) -> str:
    """Expand ``$ARGUMENTS``, ``$@``, ``$1``..``$9``, and ``$$`` in a template.

    When no arguments are supplied the template is returned unchanged.
    """
    if not args.strip():
        return text
    tokens = args.split()

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if token == "$$":  # nosec B105 - prompt template token, not a password
            return "$"
        if token == "$ARGUMENTS":  # nosec B105 - prompt template token, not a password
            return args
        if token == "$@":  # nosec B105 - prompt template token, not a password
            return " ".join(tokens)
        index = int(match.group(1)) - 1
        return tokens[index] if index < len(tokens) else ""

    return _TEMPLATE_TOKEN.sub(replace, text)


def _load_skill(path: Path, source: str) -> Skill | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, body = parse_frontmatter(text)
    name = meta.get("name", "").strip() or path.parent.name
    if not name:
        return None
    return Skill(
        name=name,
        description=meta.get("description", "").strip(),
        path=path,
        body=body,
        source=source,
    )
