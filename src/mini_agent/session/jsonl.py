"""JSONL record encoding for session files (format v2 with v1 compatibility)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from mini_agent.messages import Message, message_from_dict, message_to_dict
from mini_agent.session.entries import ENTRY_KINDS, Entry, EntryKind

SESSION_VERSION = 2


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


def entry_record(entry: Entry) -> dict[str, Any]:
    """Build an ``entry`` record line."""
    return {
        "type": "entry",
        "id": entry.id,
        "parent_id": entry.parent_id,
        "kind": entry.kind,
        "ts": entry.ts,
        "payload": entry.payload,
    }


def message_record(message: Message) -> dict[str, Any]:
    """Build a legacy v1 ``message`` record line."""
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


def parse_entry_record(record: object) -> Entry:
    if not isinstance(record, dict) or record.get("type") != "entry":
        raise ValueError("not an entry record")
    entry_id = record.get("id")
    kind = record.get("kind")
    parent_id = record.get("parent_id")
    payload = record.get("payload", {})
    ts = record.get("ts", "")
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError("entry id must be a string")
    if not isinstance(kind, str) or kind not in ENTRY_KINDS:
        raise ValueError(f"unknown entry kind: {kind!r}")
    if parent_id is not None and not isinstance(parent_id, str):
        raise ValueError("parent_id must be a string or null")
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    if not isinstance(ts, str):
        raise ValueError("ts must be a string")
    return Entry(
        id=entry_id,
        parent_id=parent_id,
        kind=cast(EntryKind, kind),
        ts=ts,
        payload=payload,
    )


def parse_message_record(record: object) -> Message:
    if not isinstance(record, dict) or record.get("type") != "message":
        raise ValueError("not a message record")
    message = record["message"]
    if not isinstance(message, dict):
        raise ValueError("message must be a JSON object")
    return message_from_dict(message)
