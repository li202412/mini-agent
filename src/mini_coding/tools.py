"""Coding tools: read, write, edit, and bash inside the workspace."""

from __future__ import annotations

import asyncio
import locale
import os
import platform
import re
import shutil
import signal
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from mini_agent.tools import AgentToolResult, ToolContext, ToolRegistry
from mini_coding.paths import atomic_write_text

MAX_READ_LINES = 400
MAX_READ_CHARS = 20_000
MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_TIMEOUT_SECONDS = 600.0
MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 50
MAX_GREP_FILE_BYTES = 1_000_000
GREP_SKIP_DIRS = {".git", ".venv", "__pycache__"}
POWERSHELL_PRELUDE = (
    "$global:LASTEXITCODE = 0; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8"
)
POWERSHELL_EPILOGUE = (
    "$ok = $?; if ($LASTEXITCODE) { exit $LASTEXITCODE } elseif (-not $ok) { exit 1 }"
)


@dataclass(frozen=True, slots=True)
class ShellSpec:
    """How to launch a shell command on the current platform."""

    executable: str
    args: tuple[str, ...]
    description: str
    powershell: bool = False


def resolve_shell(platform_name: str | None = None) -> ShellSpec:
    """Pick the shell used by the bash tool: PowerShell on Windows, /bin/sh elsewhere."""
    name = platform.system() if platform_name is None else platform_name
    if name == "Windows":
        for candidate, label in (
            ("pwsh", "PowerShell 7 (pwsh)"),
            ("powershell", "Windows PowerShell"),
        ):
            path = shutil.which(candidate)
            if path:
                return ShellSpec(
                    executable=path,
                    args=("-NoLogo", "-NoProfile", "-NonInteractive", "-Command"),
                    description=label,
                    powershell=True,
                )
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        return ShellSpec(executable=comspec, args=("/d", "/c"), description="cmd.exe")
    return ShellSpec(executable="/bin/sh", args=("-c",), description="/bin/sh")


def build_shell_command(command: str, shell: ShellSpec) -> str:
    """Prepare a command string for the resolved shell."""
    if not shell.powershell:
        return command
    normalized = command.strip()
    if normalized.startswith(('"', "'")):
        # PowerShell 把行首带引号的命令当成表达式，需要 & 调用运算符
        normalized = f"& {normalized}"
    return f"{POWERSHELL_PRELUDE}\n{normalized}\n{POWERSHELL_EPILOGUE}"


def _decode_output(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def _resolve(workspace: Path, raw_path: object) -> Path:
    """Resolve a user-supplied path and reject escapes outside the workspace."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("path must be a non-empty string")
    root = workspace.resolve()
    candidate = (root / raw_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"path escapes the workspace: {raw_path}")
    return candidate


def _display(workspace: Path, path: Path) -> str:
    try:
        return path.relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return str(path)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _truncate_output(text: str) -> str:
    limit = MAX_OUTPUT_CHARS
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return f"{text[:head]}\n... [{omitted} chars truncated] ...\n{text[-tail:]}"


class ReadTool:
    name = "read"
    description = (
        "Read a UTF-8 text file inside the workspace. "
        "Optionally restrict the output to a 1-based line range."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "start_line": {"type": "integer", "minimum": 1, "description": "First line (1-based)."},
            "end_line": {"type": "integer", "minimum": 1, "description": "Last line (inclusive)."},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return AgentToolResult(str(exc), is_error=True)
        if not path.is_file():
            return AgentToolResult(f"File not found: {arguments.get('path')}", is_error=True)
        start = arguments.get("start_line", 1)
        end = arguments.get("end_line")
        if (
            not _is_int(start)
            or start < 1
            or (end is not None and (not _is_int(end) or end < start or end < 1))
        ):
            return AgentToolResult("Invalid line range.", is_error=True)

        try:
            with path.open("rb") as handle:
                probe = handle.read(8192)
        except OSError as exc:
            return AgentToolResult(str(exc), is_error=True)
        if b"\x00" in probe:
            return AgentToolResult(
                f"binary file not supported: {arguments.get('path')}", is_error=True
            )

        selected: list[str] = []
        truncated = False
        total_chars = 0
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_number, line in enumerate(handle, start=1):
                if "\x00" in line:
                    return AgentToolResult(
                        f"binary file not supported: {arguments.get('path')}", is_error=True
                    )
                if line_number < start:
                    continue
                if end is not None and line_number > end:
                    break
                if len(selected) >= MAX_READ_LINES:
                    truncated = True
                    break
                cleaned = line.rstrip("\r\n")
                separator = 1 if selected else 0
                candidate_total = total_chars + len(cleaned) + separator
                if candidate_total > MAX_READ_CHARS:
                    allowed = MAX_READ_CHARS - total_chars - separator
                    if allowed > 0:
                        selected.append(cleaned[:allowed])
                    truncated = True
                    break
                selected.append(cleaned)
                total_chars = candidate_total
        body = "\n".join(selected)
        if truncated:
            body += "\n... [output truncated]"
        return AgentToolResult(body or "(empty file)")


class WriteTool:
    name = "write"
    description = "Create or overwrite a UTF-8 text file inside the workspace."
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "content": {"type": "string", "description": "Full file content."},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return AgentToolResult(str(exc), is_error=True)
        content = arguments.get("content")
        if not isinstance(content, str):
            return AgentToolResult("content must be a string", is_error=True)
        atomic_write_text(path, content)
        return AgentToolResult(
            f"Wrote {len(content)} characters to {_display(ctx.workspace, path)}"
        )


class EditTool:
    name = "edit"
    description = (
        "Replace an exact text snippet in a workspace file. "
        "The snippet must match exactly once unless replace_all is true."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the workspace."},
            "old_string": {"type": "string", "description": "Exact text to replace."},
            "new_string": {"type": "string", "description": "Replacement text."},
            "replace_all": {"type": "boolean", "description": "Replace every match."},
        },
        "required": ["path", "old_string", "new_string"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        try:
            path = _resolve(ctx.workspace, arguments.get("path"))
        except ValueError as exc:
            return AgentToolResult(str(exc), is_error=True)
        old = arguments.get("old_string")
        new = arguments.get("new_string")
        replace_all = bool(arguments.get("replace_all", False))
        if not isinstance(old, str) or not isinstance(new, str):
            return AgentToolResult("old_string and new_string must be strings", is_error=True)
        if old == "":
            return AgentToolResult("old_string must not be empty", is_error=True)
        if not path.is_file():
            return AgentToolResult(f"File not found: {arguments.get('path')}", is_error=True)
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            return AgentToolResult("old_string not found in file", is_error=True)
        if count > 1 and not replace_all:
            return AgentToolResult(
                f"old_string matched {count} times; provide more context or set replace_all",
                is_error=True,
            )
        updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        atomic_write_text(path, updated)
        replacements = count if replace_all else 1
        return AgentToolResult(
            f"Edited {_display(ctx.workspace, path)} ({replacements} replacement(s))"
        )


class BashTool:
    name = "bash"
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to execute."},
            "timeout_seconds": {
                "type": "number",
                "minimum": 1,
                "maximum": MAX_TIMEOUT_SECONDS,
                "description": "Kill the command after this many seconds.",
            },
        },
        "required": ["command"],
        "additionalProperties": False,
    }

    def __init__(self) -> None:
        shell = resolve_shell()
        self.description = (
            f"Run a shell command in the workspace directory using {shell.description} "
            "and return its combined output and exit code. Use short, non-interactive commands."
        )

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return AgentToolResult("command must be a non-empty string", is_error=True)
        timeout = arguments.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        if not isinstance(timeout, (int, float)) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
            return AgentToolResult("timeout_seconds is out of range", is_error=True)
        if ctx.cancel.cancelled:
            return AgentToolResult("Cancelled before execution.", is_error=True)

        shell = resolve_shell()
        spawn_kwargs: dict[str, Any] = {}
        if platform.system() != "Windows":
            spawn_kwargs["start_new_session"] = True
        process = await asyncio.create_subprocess_exec(
            shell.executable,
            *shell.args,
            build_shell_command(command, shell),
            cwd=ctx.workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **spawn_kwargs,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=float(timeout))
        except TimeoutError:
            await _kill(process)
            return AgentToolResult(f"Command timed out after {timeout} seconds.", is_error=True)
        except asyncio.CancelledError:
            await _kill(process)
            raise

        output = _decode_output(stdout)
        error_output = _decode_output(stderr)
        combined = output + (("\n" + error_output) if error_output else "")
        combined = _truncate_output(combined)
        if process.returncode:
            combined = (combined + "\n" if combined else "") + f"[exit code {process.returncode}]"
            return AgentToolResult(combined or f"[exit code {process.returncode}]", is_error=True)
        return AgentToolResult(combined or "(no output)")


async def _kill(process: asyncio.subprocess.Process) -> None:
    if platform.system() == "Windows":
        with suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if killpg is not None and getpgid is not None and sigkill is not None:
            with suppress(ProcessLookupError, PermissionError):
                killpg(getpgid(process.pid), sigkill)
    with suppress(ProcessLookupError):
        process.kill()
    with suppress(Exception):
        await process.wait()


class GlobTool:
    name = "glob"
    description = "Find files in the workspace matching a glob pattern such as '**/*.py'."
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern relative to the workspace."},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return AgentToolResult("pattern must be a non-empty string", is_error=True)
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            return AgentToolResult(f"pattern escapes the workspace: {pattern}", is_error=True)
        root = ctx.workspace.resolve()
        try:
            matches = sorted(
                path.relative_to(root).as_posix()
                for path in root.glob(pattern)
                if path.is_file() and path.resolve().is_relative_to(root)
            )
        except (ValueError, NotImplementedError, OSError) as exc:
            return AgentToolResult(f"invalid glob pattern: {exc}", is_error=True)
        truncated = len(matches) > MAX_GLOB_RESULTS
        if truncated:
            matches = matches[:MAX_GLOB_RESULTS]
        body = "\n".join(matches)
        if truncated:
            body += f"\n... [truncated at {MAX_GLOB_RESULTS} results]"
        return AgentToolResult(body or "(no matches)")


class GrepTool:
    name = "grep"
    description = (
        "Search workspace files for a Python regular expression and return "
        "'path:line: text' matches."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Python regular expression."},
            "path": {
                "type": "string",
                "description": "Optional file or directory relative to the workspace.",
            },
            "glob": {
                "type": "string",
                "description": (
                    "Optional glob filter for workspace-relative paths, "
                    "e.g. '*.py' or 'src/**/*.py'."
                ),
            },
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        raw_pattern = arguments.get("pattern")
        if not isinstance(raw_pattern, str) or not raw_pattern:
            return AgentToolResult("pattern must be a non-empty string", is_error=True)
        try:
            regex = re.compile(raw_pattern)
        except re.error as exc:
            return AgentToolResult(f"invalid regular expression: {exc}", is_error=True)
        raw_glob = arguments.get("glob")
        if raw_glob is None:
            glob_pattern: str | None = None
        elif not isinstance(raw_glob, str) or not raw_glob.strip():
            return AgentToolResult("glob must be a non-empty string", is_error=True)
        else:
            glob_pattern = raw_glob.strip()
        raw_path = arguments.get("path")
        try:
            target = (
                _resolve(ctx.workspace, raw_path)
                if raw_path is not None
                else ctx.workspace.resolve()
            )
        except ValueError as exc:
            return AgentToolResult(str(exc), is_error=True)
        if not target.exists():
            return AgentToolResult(f"Path not found: {raw_path}", is_error=True)

        files = [target] if target.is_file() else list(_iter_files(target))
        matches: list[str] = []
        truncated = False
        for file in files:
            display = _display(ctx.workspace, file)
            if glob_pattern is not None and not _matches_glob(display, glob_pattern):
                continue
            try:
                if file.stat().st_size > MAX_GREP_FILE_BYTES:
                    continue
                text = file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "\x00" in text:
                continue
            for line_number, line in enumerate(text.splitlines(), start=1):
                if not regex.search(line):
                    continue
                matches.append(f"{display}:{line_number}: {line}")
                if len(matches) >= MAX_GREP_MATCHES:
                    truncated = True
                    break
            if truncated:
                break

        if not matches:
            return AgentToolResult("(no matches)")
        body = "\n".join(matches)
        if truncated:
            body += f"\n... [truncated at {MAX_GREP_MATCHES} matches]"
        return AgentToolResult(body)


def _matches_glob(relative: str, pattern: str) -> bool:
    path = PurePosixPath(relative)
    if path.match(pattern):
        return True
    if pattern.startswith("**/"):
        return path.match(pattern[3:])
    return False


def _iter_files(root: Path) -> Iterator[Path]:
    """Yield regular files under ``root`` that resolve inside ``root``.

    ``os.walk`` yields symlinked files (and hostile entries) verbatim, so every
    candidate is resolved and checked against the workspace root before use.
    """
    resolved_root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in GREP_SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if not path.resolve().is_relative_to(resolved_root):
                continue
            yield path


def create_coding_tools() -> ToolRegistry:
    """Build the built-in read / write / edit / bash / glob / grep toolset."""
    return ToolRegistry([ReadTool(), WriteTool(), EditTool(), BashTool(), GlobTool(), GrepTool()])
