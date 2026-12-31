"""Shell tool: run commands inside the workspace with timeout and cancellation."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from mini_agent.tools import ToolContext, ToolResult

MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_TIMEOUT_SECONDS = 600.0


class BashTool:
    name = "bash"
    description = (
        "Run a shell command in the workspace directory and return its combined output "
        "and exit code. Use short, non-interactive commands."
    )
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

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return ToolResult("command must be a non-empty string", is_error=True)
        timeout = arguments.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        if not isinstance(timeout, (int, float)) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
            return ToolResult("timeout_seconds is out of range", is_error=True)
        if ctx.cancel.cancelled:
            return ToolResult("Cancelled before execution.", is_error=True)

        process = await asyncio.create_subprocess_shell(
            command,
            cwd=ctx.workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=float(timeout))
        except TimeoutError:
            await _kill(process)
            return ToolResult(f"Command timed out after {timeout} seconds.", is_error=True)
        except asyncio.CancelledError:
            await _kill(process)
            raise

        output = stdout.decode("utf-8", errors="replace")
        error_output = stderr.decode("utf-8", errors="replace")
        combined = output + (("\n" + error_output) if error_output else "")
        if len(combined) > MAX_OUTPUT_CHARS:
            combined = combined[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
        if process.returncode:
            combined = (combined + "\n" if combined else "") + f"[exit code {process.returncode}]"
            return ToolResult(combined or f"[exit code {process.returncode}]", is_error=True)
        return ToolResult(combined or "(no output)")


async def _kill(process: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        process.kill()
    with suppress(Exception):
        await process.wait()
