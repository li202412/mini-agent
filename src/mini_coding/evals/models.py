"""Data models for the built-in evaluation suite."""

from __future__ import annotations

from dataclasses import dataclass, field

from mini_agent.usage import Usage


@dataclass(frozen=True, slots=True)
class FileExists:
    path: str


@dataclass(frozen=True, slots=True)
class FileContains:
    path: str
    text: str


@dataclass(frozen=True, slots=True)
class FileNotContains:
    path: str
    text: str


@dataclass(frozen=True, slots=True)
class CommandSucceeds:
    command: str
    timeout_seconds: int = 60


EvalCheck = FileExists | FileContains | FileNotContains | CommandSucceeds


@dataclass(frozen=True, slots=True)
class CheckResult:
    description: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class EvalTask:
    id: str
    prompt: str
    files: dict[str, str] = field(default_factory=dict)
    checks: tuple[EvalCheck, ...] = ()
    max_turns: int = 8
    compaction_enabled: bool | None = None
    context_limit: int | None = None
    compact_threshold: float | None = None


@dataclass(frozen=True, slots=True)
class EvalResult:
    task_id: str
    passed: bool
    checks: tuple[CheckResult, ...]
    stop_reason: str
    turns: int
    usage: Usage
    duration_seconds: float
    error: str | None = None
    cost_usd: float | None = None
    compactions: int = 0
