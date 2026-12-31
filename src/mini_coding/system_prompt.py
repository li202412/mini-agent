"""Deterministic system prompt assembly from settings and workspace resources."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from pathlib import Path

from mini_coding import paths
from mini_coding.config import Settings
from mini_coding.tools import resolve_shell

TOOL_GUIDELINES = """\
Tool conventions:
- Use read before editing a file you have not seen in this session.
- Prefer edit for small, targeted changes; use write for new files or full rewrites.
- Use glob to find files by pattern and grep to search file contents.
- Use bash for commands, tests, and builds; keep commands short and non-interactive.
- Paths are relative to the workspace; paths outside it are rejected."""


@dataclass(frozen=True, slots=True)
class PromptResources:
    """Optional prompt material injected into the system prompt."""

    agents_md: str = ""
    skills: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()


def discover_agents_md(workspace: Path, *, include_project: bool = True) -> str:
    """Collect AGENTS.md guidance; user-level is always read, project only when trusted."""
    candidates = [paths.mini_home() / "AGENTS.md"]
    if include_project:
        candidates.append(Path(workspace) / "AGENTS.md")
    sections: list[str] = []
    for candidate in candidates:
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            sections.append(text)
    return "\n\n".join(sections)


def _environment_section(settings: Settings) -> str:
    shell = resolve_shell()
    lines = [
        f"Workspace: {settings.workspace}",
        f"Platform: {platform.system()}",
        f"Shell: {shell.description}",
    ]
    if shell.powershell:
        lines.append("Shell notes: use PowerShell syntax; chain commands with ';' instead of '&&'.")
    elif shell.description == "cmd.exe":
        lines.append("Shell notes: use cmd.exe syntax; chain commands with '&&'.")
    return "\n".join(lines)


def build_system_prompt(settings: Settings, resources: PromptResources | None = None) -> str:
    """Assemble the system prompt deterministically; empty sections are skipped."""
    res = resources or PromptResources()
    sections: list[str] = []

    base = settings.system_prompt.strip()
    if base:
        sections.append(base)
    sections.append(_environment_section(settings))
    sections.append(TOOL_GUIDELINES)

    agents = res.agents_md.strip()
    if agents:
        sections.append(f"Project instructions (AGENTS.md):\n{agents}")
    if res.skills:
        lines = "\n".join(f"- {skill}" for skill in res.skills)
        sections.append(f"Available skills:\n{lines}")
    for extra in res.extra:
        text = extra.strip()
        if text:
            sections.append(text)
    return "\n\n".join(sections)
