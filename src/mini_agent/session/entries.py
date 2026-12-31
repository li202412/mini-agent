"""Session entry model for the append-only conversation tree."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

EntryKind = Literal["message", "compaction", "label", "leaf", "model_change"]
ENTRY_KINDS = frozenset({"message", "compaction", "label", "leaf", "model_change"})


@dataclass(frozen=True, slots=True)
class Entry:
    """One append-only node in a session tree."""

    id: str
    parent_id: str | None
    kind: EntryKind
    ts: str
    payload: dict[str, Any]
