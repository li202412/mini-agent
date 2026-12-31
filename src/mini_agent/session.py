"""Append-only JSONL session persistence."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from mini_agent.messages import Message, message_from_dict, message_to_dict

SESSION_VERSION = 1


class SessionError(RuntimeError):
    """Raised when a session file cannot be read."""


def sessions_dir() -> Path:
    return Path.home() / ".mini-agent" / "sessions"


def new_session_path(now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return sessions_dir() / f"{stamp}-{uuid4().hex[:6]}.jsonl"


def latest_session_path() -> Path | None:
    directory = sessions_dir()
    if not directory.is_dir():
        return None
    files = sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


@dataclass
class Session:
    """A JSONL file holding a header line followed by message records."""

    path: Path
    metadata: dict[str, Any]
    messages: list[Message] = field(default_factory=list)

    @classmethod
    def create(cls, path: Path, *, metadata: dict[str, Any]) -> Session:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta: dict[str, Any] = {
            "type": "meta",
            "version": SESSION_VERSION,
            "id": uuid4().hex,
            "created_at": datetime.now(UTC).isoformat(),
            **metadata,
        }
        path.write_text(json.dumps(meta, ensure_ascii=False) + "\n", encoding="utf-8")
        return cls(path=path, metadata=meta)

    @classmethod
    def load(cls, path: Path) -> Session:
        path = Path(path)
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise SessionError(f"empty session file: {path}")
        try:
            meta = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise SessionError(f"invalid session header: {path}") from exc
        if not isinstance(meta, dict) or meta.get("type") != "meta":
            raise SessionError(f"missing session header: {path}")

        messages: list[Message] = []
        for index, line in enumerate(lines[1:], start=1):
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or record.get("type") != "message":
                    raise ValueError("not a message record")
                messages.append(message_from_dict(record["message"]))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                # A crash can leave a truncated final line; ignore it and stop there.
                if index == len(lines) - 1:
                    break
                raise SessionError(f"corrupt session record at line {index + 1}") from None
        return cls(path=path, metadata=meta, messages=messages)

    def append(self, message: Message) -> None:
        self.messages.append(message)
        record = {"type": "message", "message": message_to_dict(message)}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def rewrite(self, messages: list[Message]) -> None:
        """Atomically replace the file with the header plus ``messages``."""
        self.messages = list(messages)
        lines = [json.dumps(self.metadata, ensure_ascii=False)]
        lines.extend(
            json.dumps({"type": "message", "message": message_to_dict(message)}, ensure_ascii=False)
            for message in messages
        )
        descriptor, temp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
        except BaseException:
            with suppress(OSError):
                os.unlink(temp_name)
            raise
