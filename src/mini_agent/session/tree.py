"""Helpers for navigating the session entry tree."""

from __future__ import annotations

from collections.abc import Sequence

from mini_agent.session.entries import Entry


def path_to_entry(entries: Sequence[Entry], entry_id: str) -> list[Entry]:
    """Return the chain of entries from the root down to ``entry_id`` inclusive."""
    by_id = {entry.id: entry for entry in entries}
    if entry_id not in by_id:
        raise KeyError(entry_id)
    chain: list[Entry] = []
    seen: set[str] = set()
    current: str | None = entry_id
    while current is not None:
        if current in seen:
            raise ValueError(f"cycle detected in session entries at {current}")
        seen.add(current)
        entry = by_id.get(current)
        if entry is None:
            break
        chain.append(entry)
        current = entry.parent_id
    chain.reverse()
    return chain


def active_path(entries: Sequence[Entry]) -> list[Entry]:
    """Return the path to the current leaf, which is always the last entry."""
    if not entries:
        return []
    return path_to_entry(entries, entries[-1].id)


def children(entries: Sequence[Entry]) -> dict[str | None, list[Entry]]:
    """Group entries by parent id; the ``None`` key holds root entries."""
    grouped: dict[str | None, list[Entry]] = {}
    for entry in entries:
        grouped.setdefault(entry.parent_id, []).append(entry)
    return grouped
