"""Filesystem tools: read, write, and edit files inside the workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mini_agent.tools import ToolContext, ToolResult

MAX_READ_LINES = 400
MAX_READ_CHARS = 20_000


def _resolve(workspace: Path, raw_path: object) -> Path:
    """Resolve a user-supplied path and reject escapes outside the workspace."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("path must be a non-empty string")
    root = workspace.resolve()
    candidate = (root / raw_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"path escapes the workspace: {raw_path}")
    return candidate


def _display(workspace: Path, path: Path) -> str:
    try:
        return path.relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return str(path)


class ReadTool:
    name = "read"
    description = (
        "Read a UTF-8 text file inside the workspace. "
        "Optionally restrict the output to a 1-based line range."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "start_line": {"type": "integer", "minimum": 1, "description": "First line (1-based)."},
            "end_line": {"type": "integer", "minimum": 1, "description": "Last line (inclusive)."},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return ToolResult(str(exc), is_error=True)
        if not path.is_file():
            return ToolResult(f"File not found: {arguments.get('path')}", is_error=True)

        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        start = arguments.get("start_line", 1)
        end = arguments.get("end_line", len(lines))
        if not isinstance(start, int) or not isinstance(end, int) or start < 1 or end < start:
            return ToolResult("Invalid line range.", is_error=True)
        selected = lines[start - 1 : end]
        truncated = False
        if len(selected) > MAX_READ_LINES:
            selected = selected[:MAX_READ_LINES]
            truncated = True
        body = "\n".join(selected)
        if len(body) > MAX_READ_CHARS:
            body = body[:MAX_READ_CHARS]
            truncated = True
        if truncated:
            body += "\n... [output truncated]"
        return ToolResult(body or "(empty file)")


class WriteTool:
    name = "write"
    description = "Create or overwrite a UTF-8 text file inside the workspace."
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "content": {"type": "string", "description": "Full file content."},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return ToolResult(str(exc), is_error=True)
        content = arguments.get("content")
        if not isinstance(content, str):
            return ToolResult("content must be a string", is_error=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return ToolResult(f"Wrote {len(content)} characters to {_display(ctx.workspace, path)}")


class EditTool:
    name = "edit"
    description = (
        "Replace an exact text snippet in a workspace file. "
        "The snippet must match exactly once unless replace_all is true."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "old_string": {"type": "string", "description": "Exact text to replace."},
            "new_string": {"type": "string", "description": "Replacement text."},
            "replace_all": {"type": "boolean", "description": "Replace every match."},
        },
        "required": ["path", "old_string", "new_string"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return ToolResult(str(exc), is_error=True)
        old = arguments.get("old_string")
        new = arguments.get("new_string")
        replace_all = bool(arguments.get("replace_all", False))
        if not isinstance(old, str) or not isinstance(new, str):
            return ToolResult("old_string and new_string must be strings", is_error=True)
        if old == "":
            return ToolResult("old_string must not be empty", is_error=True)
        if not path.is_file():
            return ToolResult(f"File not found: {arguments.get('path')}", is_error=True)
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            return ToolResult("old_string not found in file", is_error=True)
        if count > 1 and not replace_all:
            return ToolResult(
                f"old_string matched {count} times; provide more context or set replace_all",
                is_error=True,
            )
        updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        path.write_text(updated, encoding="utf-8")
        replacements = count if replace_all else 1
        return ToolResult(f"Edited {_display(ctx.workspace, path)} ({replacements} replacement(s))")
