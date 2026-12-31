"""Filesystem locations for mini-agent's user-level state."""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from uuid import uuid4

MINI_HOME_ENV = "MINI_HOME"
DEFAULT_HOME_NAME = ".mini-agent"


def mini_home() -> Path:
    """Return the user-level state directory (``MINI_HOME`` overrides the default)."""
    override = os.environ.get(MINI_HOME_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / DEFAULT_HOME_NAME


def sessions_dir() -> Path:
    return mini_home() / "sessions"


def audit_log_path() -> Path:
    return mini_home() / "audit.jsonl"


def history_path() -> Path:
    return mini_home() / "history.jsonl"


def subagents_dir() -> Path:
    return sessions_dir() / "subagents"


def new_subagent_session_path() -> Path:
    return subagents_dir() / f"{uuid4().hex[:8]}.jsonl"


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically via a temp file and ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
        os.replace(temp_name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temp_name)
        raise


def session_paths() -> list[Path]:
    """List saved session files, most recently modified first."""
    directory = sessions_dir()
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)


def subagent_session_paths() -> list[Path]:
    """List saved sub-agent session files, most recently modified first."""
    directory = subagents_dir()
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)


def new_session_path(now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return sessions_dir() / f"{stamp}-{uuid4().hex[:6]}.jsonl"


def latest_session_path() -> Path | None:
    files = session_paths()
    return files[0] if files else None


def prune_sessions(keep: int = 20) -> list[Path]:
    """Delete old session files, keeping the newest ``keep`` in each session directory."""
    removed: list[Path] = []
    stale = session_paths()[keep:] + subagent_session_paths()[keep:]
    for path in stale:
        with suppress(OSError):
            path.unlink()
            removed.append(path)
    return removed
