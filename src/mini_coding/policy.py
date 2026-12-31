"""Command policy matching and the JSONL audit trail for tool-call decisions."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mini_agent.messages import ToolCall
from mini_coding import paths

MAX_AUDIT_VALUE_CHARS = 200
MAX_AUDIT_BYTES = 5_000_000
_REDACTED_KEYS = frozenset({"content", "old_string", "new_string"})
_ASSIGNMENT_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*([=:])\s*([^\s'\"]+)")
_BEARER_SECRET = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+")
_SK_SECRET = re.compile(r"sk-[A-Za-z0-9_-]{8,}")


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    """Regex rules for ``bash`` commands: deny always wins, allow is a whitelist."""

    deny_commands: tuple[str, ...] = ()
    allow_commands: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not (self.deny_commands or self.allow_commands)

    def deny_match(self, tool_name: str, arguments: Mapping[str, Any]) -> str | None:
        return _first_match(self.deny_commands, tool_name, arguments)

    def allow_match(self, tool_name: str, arguments: Mapping[str, Any]) -> str | None:
        return _first_match(self.allow_commands, tool_name, arguments)


def _first_match(
    patterns: tuple[str, ...],
    tool_name: str,
    arguments: Mapping[str, Any],
) -> str | None:
    if tool_name != "bash":
        return None
    command = arguments.get("command")
    if not isinstance(command, str):
        return None
    for pattern in patterns:
        if re.search(pattern, command):
            return pattern
    return None


class AuditLog:
    """Append-only JSONL log of tool-call decisions under ``$MINI_HOME/audit.jsonl``."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or paths.audit_log_path()

    def record(
        self,
        call: ToolCall,
        *,
        decision: str,
        reason: str,
        workspace: Path | None = None,
        detail: str | None = None,
        session_id: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "tool": call.name,
            "call_id": call.id,
            "decision": decision,
            "reason": reason,
            "arguments": summarize_arguments(call.arguments),
        }
        if session_id:
            entry["session_id"] = session_id
        if workspace is not None:
            entry["workspace"] = str(workspace)
        if detail is not None:
            entry["detail"] = detail
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            with suppress(OSError):
                os.chmod(self.path, 0o600)
        except OSError:
            # 审计写入失败不应阻断工具调用
            pass

    def _rotate_if_needed(self) -> None:
        with suppress(OSError):
            if self.path.exists() and self.path.stat().st_size >= MAX_AUDIT_BYTES:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))


def redact_secrets(text: str) -> str:
    """Mask common credential shapes before persisting audit values."""
    text = _ASSIGNMENT_SECRET.sub(r"\1\2***", text)
    text = _BEARER_SECRET.sub("Bearer ***", text)
    return _SK_SECRET.sub("sk-***", text)


def summarize_arguments(arguments: Mapping[str, Any]) -> dict[str, str]:
    """Flatten tool arguments into bounded strings suitable for the audit log."""
    summary: dict[str, str] = {}
    for key, value in arguments.items():
        name = str(key)
        if isinstance(value, str):
            if name in _REDACTED_KEYS:
                summary[name] = f"<{len(value)} chars>"
                continue
            text = redact_secrets(value)
        else:
            text = redact_secrets(json.dumps(value, ensure_ascii=False, default=str))
        if len(text) > MAX_AUDIT_VALUE_CHARS:
            text = text[:MAX_AUDIT_VALUE_CHARS] + f"... [{len(text)} chars]"
        summary[name] = text
    return summary
