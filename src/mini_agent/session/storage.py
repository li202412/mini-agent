"""Append-only JSONL session storage backed by a parent_id entry tree."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from mini_agent.messages import Message, message_to_dict
from mini_agent.session import tree
from mini_agent.session.entries import Entry, EntryKind
from mini_agent.session.jsonl import (
    SESSION_VERSION,
    SessionError,
    dump_record,
    entry_record,
    header_record,
    parse_entry_record,
    parse_header,
    parse_message_record,
)
from mini_agent.session.memory import SessionState


class CompactionPayload(Protocol):
    """Fields a compaction result must expose to be recorded as an entry."""

    @property
    def summary(self) -> str: ...

    @property
    def kept_count(self) -> int: ...

    @property
    def removed(self) -> int: ...

    @property
    def tokens_before(self) -> int: ...

    @property
    def tokens_after(self) -> int: ...

    @property
    def preserved_request(self) -> str | None: ...


@dataclass
class JsonlSessionStorage:
    """A JSONL file holding a header line followed by entry records."""

    path: Path
    metadata: dict[str, Any]
    entries: list[Entry] = field(default_factory=list)

    @classmethod
    def create(cls, path: Path, *, metadata: dict[str, Any]) -> JsonlSessionStorage:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = header_record(
            metadata=metadata,
            session_id=uuid4().hex,
            created_at=_timestamp(),
        )
        _atomic_write_text(path, dump_record(meta) + "\n")
        return cls(path=path, metadata=meta)

    @classmethod
    def load(cls, path: Path) -> JsonlSessionStorage:
        path = Path(path)
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise SessionError(f"empty session file: {path}")
        meta = parse_header(lines[0], path)
        version = meta.get("version", 1)
        if version == 1:
            messages = _load_v1_messages(lines, path)
            entries = _entries_from_messages(messages, created_at=str(meta.get("created_at", "")))
            storage = cls(
                path=path,
                metadata={**meta, "version": SESSION_VERSION},
                entries=entries,
            )
            storage._write_entries()
            return storage
        if version != SESSION_VERSION:
            raise SessionError(f"unsupported session version {version!r}: {path}")
        return cls(path=path, metadata=meta, entries=_load_entries(lines, path))

    def append_entry(self, kind: EntryKind, **payload: Any) -> Entry:
        """Append an entry whose parent is the current last entry."""
        parent_id = self.entries[-1].id if self.entries else None
        entry = Entry(
            id=_new_entry_id(),
            parent_id=parent_id,
            kind=kind,
            ts=_timestamp(),
            payload=payload,
        )
        self.entries.append(entry)
        self._append_record(entry)
        return entry

    def append_message(self, message: Message) -> None:
        self.append_entry("message", message=message_to_dict(message))

    def append_compaction(self, result: CompactionPayload) -> Entry:
        payload: dict[str, Any] = {
            "summary": result.summary,
            "kept_count": result.kept_count,
            "removed": result.removed,
            "tokens_before": result.tokens_before,
            "tokens_after": result.tokens_after,
        }
        if result.preserved_request:
            payload["preserved_request"] = result.preserved_request
        return self.append_entry("compaction", **payload)

    def fork(self, entry_id: str) -> Entry:
        """Move the active leaf to ``entry_id`` by appending a leaf entry parented to it."""
        if self._find(entry_id) is None:
            raise KeyError(entry_id)
        entry = Entry(
            id=_new_entry_id(),
            parent_id=entry_id,
            kind="leaf",
            ts=_timestamp(),
            payload={},
        )
        self.entries.append(entry)
        self._append_record(entry)
        return entry

    def label(self, entry_id: str, text: str) -> Entry:
        """Attach a label to ``entry_id`` without changing the active path."""
        if self._find(entry_id) is None:
            raise KeyError(entry_id)
        return self.append_entry("label", target_id=entry_id, text=text)

    def messages(self) -> list[Message]:
        """Replay the active path into the messages sent to the model."""
        return SessionState.from_entries(tree.active_path(self.entries)).messages

    def labels(self) -> dict[str, str]:
        """Return the latest label per target entry id."""
        result: dict[str, str] = {}
        for entry in self.entries:
            if entry.kind != "label":
                continue
            target = entry.payload.get("target_id")
            text = entry.payload.get("text")
            if isinstance(target, str) and isinstance(text, str):
                result[target] = text
        return result

    def rewrite(self, messages: Sequence[Message]) -> None:
        """Atomically replace the file with a linear chain of message entries."""
        self.entries = _entries_from_messages(messages, created_at=_timestamp())
        self._write_entries()

    def _find(self, entry_id: str) -> Entry | None:
        for entry in self.entries:
            if entry.id == entry_id:
                return entry
        return None

    def _append_record(self, entry: Entry) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(dump_record(entry_record(entry)) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _write_entries(self) -> None:
        lines = [dump_record(self.metadata)]
        lines.extend(dump_record(entry_record(entry)) for entry in self.entries)
        _atomic_write_text(self.path, "\n".join(lines) + "\n")


def _atomic_write_text(path: Path, text: str) -> None:
    descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temp_name)
        raise


def _new_entry_id() -> str:
    return uuid4().hex[:8]


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


def _entries_from_messages(messages: Sequence[Message], *, created_at: str) -> list[Entry]:
    entries: list[Entry] = []
    parent_id: str | None = None
    for message in messages:
        entry = Entry(
            id=_new_entry_id(),
            parent_id=parent_id,
            kind="message",
            ts=created_at,
            payload={"message": message_to_dict(message)},
        )
        entries.append(entry)
        parent_id = entry.id
    return entries


def _load_v1_messages(lines: list[str], path: Path) -> list[Message]:
    messages: list[Message] = []
    for index, line in enumerate(lines[1:], start=1):
        try:
            record = json.loads(line)
            messages.append(parse_message_record(record))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            # A crash can leave a truncated final line; ignore it and stop there.
            if index == len(lines) - 1:
                break
            raise SessionError(f"corrupt session record at line {index + 1}") from None
    return messages


def _load_entries(lines: list[str], path: Path) -> list[Entry]:
    entries: list[Entry] = []
    for index, line in enumerate(lines[1:], start=1):
        try:
            record = json.loads(line)
            entries.append(parse_entry_record(record))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            if index == len(lines) - 1:
                break
            raise SessionError(f"corrupt session record at line {index + 1}") from None
    return entries
