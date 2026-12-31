"""JSONL record encoding for session files (format v1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mini_agent.messages import Message, message_from_dict, message_to_dict

SESSION_VERSION = 1


class SessionError(RuntimeError):
    """Raised when a session file cannot be read."""


def header_record(
    *,
    metadata: dict[str, Any],
    session_id: str,
    created_at: str,
) -> dict[str, Any]:
    """Build the ``meta`` header line for a new session file."""
    return {
        "type": "meta",
        "version": SESSION_VERSION,
        "id": session_id,
        "created_at": created_at,
        **metadata,
    }


def message_record(message: Message) -> dict[str, Any]:
    """Build a ``message`` record line."""
    return {"type": "message", "message": message_to_dict(message)}


def dump_record(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False)


def parse_header(line: str, path: Path) -> dict[str, Any]:
    try:
        meta = json.loads(line)
    except json.JSONDecodeError as exc:
        raise SessionError(f"invalid session header: {path}") from exc
    if not isinstance(meta, dict) or meta.get("type") != "meta":
        raise SessionError(f"missing session header: {path}")
    return meta


def parse_message_record(record: object) -> Message:
    if not isinstance(record, dict) or record.get("type") != "message":
        raise ValueError("not a message record")
    message = record["message"]
    if not isinstance(message, dict):
        raise ValueError("message must be a JSON object")
    return message_from_dict(message)
