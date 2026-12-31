"""Tool approval policy, diff previews, and the kernel before_tool_call hook."""

from __future__ import annotations

import asyncio
import difflib
import json
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich.console import Console

from mini_agent.loop import BeforeToolCall
from mini_agent.messages import ToolCall
from mini_coding.render import render_approval

ApprovalMode = Literal["ask", "auto", "readonly"]
APPROVAL_MODES = frozenset({"ask", "auto", "readonly"})
READ_ONLY_TOOLS = frozenset({"read", "glob", "grep"})
MAX_PREVIEW_LINES = 60


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """One tool call presented to an approver."""

    tool_name: str
    arguments: dict[str, Any]
    preview: str | None = None


Approver = Callable[[ApprovalRequest], Awaitable[bool]]


def classify(
    tool_name: str,
    mode: ApprovalMode,
    auto_allow: Collection[str] = READ_ONLY_TOOLS,
) -> Literal["allow", "ask", "deny"]:
    """Decide whether a tool call is allowed, needs confirmation, or is denied."""
    if mode == "auto":
        return "allow"
    if mode == "readonly":
        return "allow" if tool_name in auto_allow else "deny"
    return "allow" if tool_name in auto_allow else "ask"


def build_preview(tool_name: str, arguments: dict[str, Any], workspace: Path) -> str | None:
    """Build a human-readable preview of a tool call, or ``None`` when unnecessary."""
    if tool_name == "bash":
        command = arguments.get("command")
        return f"$ {command}" if isinstance(command, str) else None
    if tool_name == "write":
        return _write_preview(arguments, workspace)
    if tool_name == "edit":
        return _edit_preview(arguments, workspace)
    if tool_name.startswith("mcp__"):
        text = json.dumps(arguments, ensure_ascii=False, indent=2)
        return _truncate_lines(text, MAX_PREVIEW_LINES)
    return None


def make_approver(
    console: Console,
    mode: ApprovalMode,
    *,
    input_fn: Callable[[str], str] | None = None,
    interactive: bool = True,
) -> Approver | None:
    """Create an approver for ``mode``; ``auto`` mode needs no approver."""
    if mode == "auto":
        return None

    allowed_tools: set[str] = set()
    reader = input_fn or input

    async def approve(request: ApprovalRequest) -> bool:
        decision = classify(request.tool_name, mode)
        if decision == "allow":
            return True
        if decision == "deny":
            return False
        if request.tool_name in allowed_tools:
            return True
        if not interactive:
            console.print(
                f"[yellow]denied[/] {request.tool_name}: non-interactive mode; "
                "pass --yolo to allow tool calls"
            )
            return False
        render_approval(console, request)
        answer = await asyncio.to_thread(reader, "Allow? [y/N/a] ")
        choice = answer.strip().lower()
        if choice in {"a", "always"}:
            allowed_tools.add(request.tool_name)
            return True
        return choice in {"y", "yes"}

    return approve


def make_before_tool_call(
    approver: Approver | None,
    *,
    workspace: Path,
) -> BeforeToolCall | None:
    """Adapt an approver to the kernel's ``before_tool_call`` hook."""
    if approver is None:
        return None

    async def before_tool_call(call: ToolCall) -> str | None:
        preview = build_preview(call.name, call.arguments, workspace)
        request = ApprovalRequest(tool_name=call.name, arguments=call.arguments, preview=preview)
        if await approver(request):
            return None
        return f"Tool call rejected: {call.name}"

    return before_tool_call


def _write_preview(arguments: dict[str, Any], workspace: Path) -> str | None:
    raw_path = arguments.get("path")
    content = arguments.get("content")
    if not isinstance(raw_path, str) or not isinstance(content, str):
        return None
    before = _read_existing(workspace, raw_path)
    diff = difflib.unified_diff(
        before.splitlines(),
        content.splitlines(),
        fromfile=f"a/{raw_path}",
        tofile=f"b/{raw_path}",
        lineterm="",
    )
    return _truncate_lines("\n".join(diff), MAX_PREVIEW_LINES)


def _edit_preview(arguments: dict[str, Any], workspace: Path) -> str | None:
    raw_path = arguments.get("path")
    old = arguments.get("old_string")
    new = arguments.get("new_string")
    replace_all = bool(arguments.get("replace_all", False))
    if not isinstance(raw_path, str) or not isinstance(old, str) or not isinstance(new, str):
        return None
    before = _read_existing(workspace, raw_path)
    if not before or old == "" or old not in before:
        return None
    after = before.replace(old, new) if replace_all else before.replace(old, new, 1)
    diff = difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile=f"a/{raw_path}",
        tofile=f"b/{raw_path}",
        lineterm="",
    )
    return _truncate_lines("\n".join(diff), MAX_PREVIEW_LINES)


def _read_existing(workspace: Path, raw_path: str) -> str:
    root = workspace.resolve()
    candidate = (root / raw_path).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return ""
    try:
        return candidate.read_text(encoding="utf-8")
    except OSError:
        return ""


def _truncate_lines(text: str, limit: int) -> str:
    lines = text.splitlines()
    if len(lines) <= limit:
        return text
    remaining = len(lines) - limit
    return "\n".join([*lines[:limit], f"... [{remaining} more lines]"])
