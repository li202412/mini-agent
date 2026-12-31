"""Load evaluation tasks from TOML files."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from mini_coding.evals.models import (
    CommandSucceeds,
    EvalCheck,
    EvalTask,
    FileContains,
    FileExists,
    FileNotContains,
)

DEFAULT_MAX_TURNS = 8
DEFAULT_COMMAND_TIMEOUT = 60


def default_tasks_dir() -> Path:
    """Directory holding the tasks bundled with the package."""
    return Path(__file__).resolve().parent / "tasks"


def load_tasks(directory: Path) -> list[EvalTask]:
    """Load every ``*.toml`` task file in ``directory`` sorted by filename."""
    if not directory.is_dir():
        raise ValueError(f"eval tasks directory not found: {directory}")
    tasks: list[EvalTask] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.toml")):
        task = load_task_file(path)
        if task.id in seen:
            raise ValueError(f"duplicate eval task id: {task.id}")
        seen.add(task.id)
        tasks.append(task)
    return tasks


def load_task_file(path: Path) -> EvalTask:
    """Parse one task file; raise ``ValueError`` on malformed content."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"failed to load eval task {path}: {exc}") from exc

    task_data = data.get("task")
    if not isinstance(task_data, dict):
        raise ValueError(f"{path}: missing [task] table")
    task_id = task_data.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError(f"{path}: [task].id must be a non-empty string")
    prompt = task_data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(f"{path}: [task].prompt must be a non-empty string")
    max_turns = task_data.get("max_turns", DEFAULT_MAX_TURNS)
    if not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns < 1:
        raise ValueError(f"{path}: [task].max_turns must be a positive integer")
    compaction_enabled = task_data.get("compaction_enabled")
    if compaction_enabled is not None and not isinstance(compaction_enabled, bool):
        raise ValueError(f"{path}: [task].compaction_enabled must be true or false")
    context_limit = task_data.get("context_limit")
    if context_limit is not None and (
        not isinstance(context_limit, int) or isinstance(context_limit, bool) or context_limit < 1
    ):
        raise ValueError(f"{path}: [task].context_limit must be a positive integer")
    compact_threshold = task_data.get("compact_threshold")
    if compact_threshold is not None and (
        isinstance(compact_threshold, bool)
        or not isinstance(compact_threshold, (int, float))
        or not 0 < compact_threshold <= 1
    ):
        raise ValueError(f"{path}: [task].compact_threshold must be in (0, 1]")

    raw_files = data.get("files", {})
    if not isinstance(raw_files, dict):
        raise ValueError(f"{path}: [files] must be a table")
    files: dict[str, str] = {}
    for name, content in raw_files.items():
        if not isinstance(content, str):
            raise ValueError(f"{path}: [files].{name} must be a string")
        file_name = str(name)
        if not file_name.strip() or Path(file_name).is_absolute() or ".." in Path(file_name).parts:
            raise ValueError(f"{path}: [files].{name} escapes the workspace")
        files[file_name] = content

    raw_checks = data.get("checks", [])
    if not isinstance(raw_checks, list):
        raise ValueError(f"{path}: [[checks]] must be an array of tables")
    checks = tuple(_parse_check(path, raw) for raw in raw_checks)
    if not checks:
        raise ValueError(f"{path}: [[checks]] must not be empty")
    return EvalTask(
        id=task_id,
        prompt=prompt,
        files=files,
        checks=checks,
        max_turns=max_turns,
        compaction_enabled=compaction_enabled,
        context_limit=context_limit,
        compact_threshold=(float(compact_threshold) if compact_threshold is not None else None),
    )


def _parse_check(source: Path, raw: object) -> EvalCheck:
    if not isinstance(raw, dict):
        raise ValueError(f"{source}: each check must be a table")
    kind = raw.get("type")
    if kind == "file_exists":
        return FileExists(path=_require_str(source, raw, "path", kind))
    if kind == "file_contains":
        return FileContains(
            path=_require_str(source, raw, "path", kind),
            text=_require_str(source, raw, "text", kind),
        )
    if kind == "file_not_contains":
        return FileNotContains(
            path=_require_str(source, raw, "path", kind),
            text=_require_str(source, raw, "text", kind),
        )
    if kind == "command_succeeds":
        timeout = raw.get("timeout_seconds", DEFAULT_COMMAND_TIMEOUT)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            raise ValueError(f"{source}: command_succeeds timeout_seconds must be positive")
        return CommandSucceeds(
            command=_require_str(source, raw, "command", kind),
            timeout_seconds=timeout,
        )
    raise ValueError(f"{source}: unknown check type: {kind!r}")


def _require_str(source: Path, raw: dict[str, Any], key: str, kind: object) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{source}: check {kind!r} requires a non-empty string {key!r}")
    return value
