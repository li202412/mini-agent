"""Replay session entries into the messages sent to the model."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from mini_agent.messages import Message, UserMessage, message_from_dict
from mini_agent.session.entries import Entry

SUMMARY_HEADER = "[Summary of earlier conversation]\n"
PRESERVED_REQUEST_HEADER = "[Current user request — preserved verbatim]\n"
CONTINUATION_NOTICE = (
    "Continue the current user request from where you left off. Keep calling tools until "
    "every requirement in the request is complete; do not stop to report progress while "
    "work remains."
)
_PRESERVED_REQUEST_MARKER = f"\n\n{PRESERVED_REQUEST_HEADER}"
_CONTINUATION_SEPARATOR = f"\n\n{CONTINUATION_NOTICE}"


def summary_message(summary: str, preserved_request: str | None = None) -> UserMessage:
    """Build the compaction message: summary, pinned user request, continuation notice."""
    content = f"{SUMMARY_HEADER}{summary.strip()}"
    request = preserved_request.strip() if preserved_request else ""
    if request:
        content = f"{content}{_PRESERVED_REQUEST_MARKER}{request}"
    content = f"{content}{_CONTINUATION_SEPARATOR}"
    return UserMessage(content=content)


def is_summary_message(message: Message) -> bool:
    """Whether ``message`` is a compaction summary message."""
    return isinstance(message, UserMessage) and message.content.startswith(SUMMARY_HEADER)


def summary_body(message: Message) -> str | None:
    """Summary text of a compaction message, without pinned request or notice."""
    if not isinstance(message, UserMessage) or not message.content.startswith(SUMMARY_HEADER):
        return None
    body = message.content[len(SUMMARY_HEADER) :]
    marker = body.find(_PRESERVED_REQUEST_MARKER)
    if marker != -1:
        body = body[:marker]
    else:
        notice = body.find(_CONTINUATION_SEPARATOR)
        if notice != -1:
            body = body[:notice]
    return body.strip()


def preserved_request_from(message: Message) -> str | None:
    """Return the verbatim request pinned in a summary message, if any."""
    if not isinstance(message, UserMessage) or not message.content.startswith(SUMMARY_HEADER):
        return None
    index = message.content.find(_PRESERVED_REQUEST_MARKER)
    if index == -1:
        return None
    request = message.content[index + len(_PRESERVED_REQUEST_MARKER) :]
    separator = request.find(_CONTINUATION_SEPARATOR)
    if separator != -1:
        request = request[:separator]
    return request.strip() or None


@dataclass(slots=True)
class SessionState:
    """Conversation state replayed from one path of session entries."""

    messages: list[Message]

    @classmethod
    def from_entries(cls, entries: Sequence[Entry]) -> SessionState:
        """Apply replay rules for each entry kind.

        ``message`` appends its message, ``compaction`` replaces the history with
        the summary (plus any pinned user request) and the last ``kept_count``
        messages, and ``label`` / ``leaf`` / ``model_change`` entries do not
        produce messages.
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
                raw_request = entry.payload.get("preserved_request")
                preserved = (
                    raw_request if isinstance(raw_request, str) and raw_request.strip() else None
                )
                kept = kept_count if isinstance(kept_count, int) and kept_count > 0 else 0
                recent = messages[-kept:] if kept else []
                messages = [summary_message(summary, preserved), *recent]
        return cls(messages=messages)
