"""Run evaluation tasks in isolated workspaces and report results."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from mini_agent.events import AgentError, AgentFinished, TurnFinished
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.provider import ModelProvider
from mini_agent.usage import Usage
from mini_coding.config import Settings
from mini_coding.evals.models import (
    CheckResult,
    CommandSucceeds,
    EvalCheck,
    EvalResult,
    EvalTask,
    FileContains,
    FileExists,
    FileNotContains,
)
from mini_coding.system_prompt import PromptResources, build_system_prompt
from mini_coding.tools import create_coding_tools

EVAL_MAX_OUTPUT_CHARS = 2000
DETAIL_PREVIEW_CHARS = 120


async def run_task(
    task: EvalTask,
    provider: ModelProvider,
    *,
    timeout: float | None = None,
) -> EvalResult:
    """Run one task in a fresh temporary workspace and check its outcome."""
    with tempfile.TemporaryDirectory(prefix=f"mini-eval-{task.id}-") as temp_dir:
        workspace = Path(temp_dir).resolve()
        _write_seed_files(workspace, task.files)
        settings = Settings(
            api_key="eval",
            workspace=workspace,
            max_turns=task.max_turns,
            approval_mode="auto",
            compaction_enabled=False,
        )
        harness = AgentHarness(
            AgentHarnessConfig(
                provider=provider,
                system_prompt=build_system_prompt(settings, PromptResources()),
                tools=create_coding_tools(),
                workspace=workspace,
                max_turns=task.max_turns,
            )
        )
        started = time.perf_counter()
        stop_reason = "error"
        turns = 0
        usage = Usage()
        error: str | None = None
        stream = harness.prompt(task.prompt)
        try:
            async with asyncio.timeout(timeout):
                async for event in stream:
                    if isinstance(event, TurnFinished):
                        turns = max(turns, event.turn)
                        if event.usage is not None:
                            usage = usage + event.usage
                    elif isinstance(event, AgentFinished):
                        stop_reason = event.stop_reason
                    elif isinstance(event, AgentError):
                        error = event.message
        except TimeoutError:
            error = f"timed out after {timeout} seconds"
        finally:
            await stream.aclose()
        duration = time.perf_counter() - started
        checks = tuple([await _run_check(workspace, check) for check in task.checks])
        passed = error is None and stop_reason == "completed" and all(c.passed for c in checks)
        return EvalResult(
            task_id=task.id,
            passed=passed,
            checks=checks,
            stop_reason=stop_reason,
            turns=turns,
            usage=usage,
            duration_seconds=duration,
            error=error,
        )


async def run_eval(
    tasks: Sequence[EvalTask],
    provider: ModelProvider,
    *,
    timeout: float | None = None,
) -> list[EvalResult]:
    """Run tasks sequentially and return their results in order."""
    return [await run_task(task, provider, timeout=timeout) for task in tasks]


def render_report(results: Sequence[EvalResult], console: Console | None = None) -> None:
    """Print a rich table of task results followed by an aggregate summary."""
    target = console or Console()
    table = Table(title="mini-agent evals")
    table.add_column("task")
    table.add_column("status")
    table.add_column("turns", justify="right")
    table.add_column("tokens", justify="right")
    table.add_column("time", justify="right")
    table.add_column("details")
    for result in results:
        status = "[green]passed[/]" if result.passed else "[red]failed[/]"
        details = result.error or "; ".join(
            f"{check.description}: {check.detail}" if check.detail else check.description
            for check in result.checks
            if not check.passed
        )
        table.add_row(
            escape(result.task_id),
            status,
            str(result.turns),
            str(result.usage.total),
            f"{result.duration_seconds:.2f}s",
            escape(details[:DETAIL_PREVIEW_CHARS]) if details else "-",
        )
    target.print(table)
    passed = sum(1 for result in results if result.passed)
    total_tokens = sum(result.usage.total for result in results)
    total_time = sum(result.duration_seconds for result in results)
    target.print(
        f"[bold]{passed}/{len(results)} passed[/]  tokens={total_tokens}  time={total_time:.2f}s"
    )


def results_to_json(results: Sequence[EvalResult]) -> str:
    """Serialize eval results as a JSON array."""
    payload = [
        {
            "task_id": result.task_id,
            "passed": result.passed,
            "stop_reason": result.stop_reason,
            "turns": result.turns,
            "usage": {
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "total": result.usage.total,
            },
            "duration_seconds": round(result.duration_seconds, 3),
            "error": result.error,
            "checks": [
                {"description": check.description, "passed": check.passed, "detail": check.detail}
                for check in result.checks
            ],
        }
        for result in results
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _write_seed_files(workspace: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        target = (workspace / name).resolve()
        if not target.is_relative_to(workspace):
            raise ValueError(f"seed file escapes workspace: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


async def _run_check(workspace: Path, check: EvalCheck) -> CheckResult:
    description = _describe_check(check)
    if isinstance(check, FileExists):
        passed = (workspace / check.path).exists()
        return CheckResult(description, passed, "" if passed else "missing")
    if isinstance(check, (FileContains, FileNotContains)):
        try:
            content = (workspace / check.path).read_text(encoding="utf-8")
        except OSError as exc:
            return CheckResult(description, False, str(exc))
        if isinstance(check, FileContains):
            passed = check.text in content
            detail = "" if passed else f"missing text: {check.text!r}"
        else:
            passed = check.text not in content
            detail = "" if passed else f"unexpected text: {check.text!r}"
        return CheckResult(description, passed, detail)
    return await _run_command_check(workspace, check, description)


async def _run_command_check(
    workspace: Path,
    check: CommandSucceeds,
    description: str,
) -> CheckResult:
    command = _resolve_python_command(check.command)
    process = await asyncio.create_subprocess_shell(
        command,
        cwd=workspace,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output_bytes, _ = await asyncio.wait_for(
            process.communicate(), timeout=check.timeout_seconds
        )
    except TimeoutError:
        process.kill()
        await process.wait()
        return CheckResult(description, False, f"timed out after {check.timeout_seconds}s")
    output = output_bytes.decode("utf-8", errors="replace").strip()
    passed = process.returncode == 0
    detail = "" if passed else _tail(output) or f"exit code {process.returncode}"
    return CheckResult(description, passed, detail)


def _describe_check(check: EvalCheck) -> str:
    if isinstance(check, FileExists):
        return f"{check.path} exists"
    if isinstance(check, FileContains):
        return f"{check.path} contains {check.text!r}"
    if isinstance(check, FileNotContains):
        return f"{check.path} does not contain {check.text!r}"
    return f"command succeeds: {check.command}"


def _resolve_python_command(command: str) -> str:
    """Run ``python`` checks with the interpreter hosting mini-agent."""
    if command == "python":
        return f'"{sys.executable}"'
    if command.startswith("python "):
        return f'"{sys.executable}" {command[len("python") :].lstrip()}'
    return command


def _tail(output: str) -> str:
    return output[-EVAL_MAX_OUTPUT_CHARS:]
