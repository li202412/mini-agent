"""Append-only JSONL session storage with atomic rewrites."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from mini_agent.messages import Message
from mini_agent.session.jsonl import (
    SessionError,
    dump_record,
    header_record,
    message_record,
    parse_header,
    parse_message_record,
)


@dataclass
class JsonlSessionStorage:
    """A JSONL file holding a header line followed by message records."""

    path: Path
    metadata: dict[str, Any]
    messages: list[Message] = field(default_factory=list)

    @classmethod
    def create(cls, path: Path, *, metadata: dict[str, Any]) -> JsonlSessionStorage:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = header_record(
            metadata=metadata,
            session_id=uuid4().hex,
            created_at=datetime.now(UTC).isoformat(),
        )
        path.write_text(dump_record(meta) + "\n", encoding="utf-8")
        return cls(path=path, metadata=meta)

    @classmethod
    def load(cls, path: Path) -> JsonlSessionStorage:
        path = Path(path)
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise SessionError(f"empty session file: {path}")
        meta = parse_header(lines[0], path)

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
        return cls(path=path, metadata=meta, messages=messages)

    def append(self, message: Message) -> None:
        self.messages.append(message)
        record = message_record(message)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(dump_record(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def rewrite(self, messages: Sequence[Message]) -> None:
        """Atomically replace the file with the header plus ``messages``."""
        self.messages = list(messages)
        lines = [dump_record(self.metadata)]
        lines.extend(dump_record(message_record(message)) for message in messages)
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
