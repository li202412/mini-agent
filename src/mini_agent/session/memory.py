"""Replay session entries into the messages sent to the model."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from mini_agent.messages import Message, UserMessage, message_from_dict
from mini_agent.session.entries import Entry

SUMMARY_HEADER = "[Summary of earlier conversation]\n"


def summary_message(summary: str) -> UserMessage:
    return UserMessage(content=f"{SUMMARY_HEADER}{summary.strip()}")


@dataclass(slots=True)
class SessionState:
    """Conversation state replayed from one path of session entries."""

    messages: list[Message]

    @classmethod
    def from_entries(cls, entries: Sequence[Entry]) -> SessionState:
        """Apply replay rules for each entry kind.

        ``message`` appends its message, ``compaction`` replaces the history with
        the summary plus the last ``kept_count`` messages, and ``label`` /
        ``leaf`` / ``model_change`` entries do not produce messages.
        """
        messages: list[Message] = []
        for entry in entries:
            if entry.kind == "message":
                raw = entry.payload.get("message")
                if isinstance(raw, dict):
                    messages.append(message_from_dict(raw))
            elif entry.kind == "compaction":
                summary = entry.payload.get("summary")
                kept_count = entry.payload.get("kept_count", 0)
                if not isinstance(summary, str):
                    continue
                kept = kept_count if isinstance(kept_count, int) and kept_count > 0 else 0
                recent = messages[-kept:] if kept else []
                messages = [summary_message(summary), *recent]
        return cls(messages=messages)
