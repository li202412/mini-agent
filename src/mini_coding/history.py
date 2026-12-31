"""Persistent REPL prompt history with optional readline integration."""

from __future__ import annotations

import json
from contextlib import suppress
from pathlib import Path
from typing import Any

from mini_coding import paths

MAX_HISTORY_ENTRIES = 500
MAX_HISTORY_BYTES = 256_000


def _load_readline() -> Any:
    try:
        import readline as module
    except ImportError:  # pragma: no cover - readline is not available on every platform
        return None
    return module


readline: Any = _load_readline()


def load_history(path: Path | None = None, *, limit: int = MAX_HISTORY_ENTRIES) -> list[str]:
    """Read recent history entries from the JSONL file; malformed lines are skipped."""
    history_path = path or paths.history_path()
    try:
        lines = history_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries: list[str] = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, str) and value.strip():
            entries.append(value.strip())
    return entries[-limit:]


class ReplHistory:
    """In-memory prompt history persisted as JSONL, synced into readline when available."""

    def __init__(self, path: Path | None = None, *, limit: int = MAX_HISTORY_ENTRIES) -> None:
        self.path = path or paths.history_path()
        self.limit = limit
        self.entries = load_history(self.path, limit=limit)

    def add(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or (self.entries and self.entries[-1] == cleaned):
            return
        self.entries.append(cleaned)
        if len(self.entries) > self.limit:
            self.entries = self.entries[-self.limit :]
        self._trim_to_byte_limit()
        self._save()

    def _trim_to_byte_limit(self) -> None:
        while len(self.entries) > 1 and _serialized_size(self.entries) > MAX_HISTORY_BYTES:
            self.entries.pop(0)

    def sync_readline(self) -> None:
        """Replace readline's in-memory history with the persisted entries."""
        if readline is None:
            return
        with suppress(Exception):
            readline.clear_history()
            readline.set_history_length(self.limit)
            for entry in self.entries:
                readline.add_history(entry)

    def _save(self) -> None:
        body = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in self.entries)
        with suppress(OSError):
            paths.atomic_write_text(self.path, body + ("\n" if body else ""))


def _serialized_size(entries: list[str]) -> int:
    body = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries)
    return len((body + "\n").encode("utf-8"))
