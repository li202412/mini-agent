"""Run evaluation tasks in isolated workspaces and report results."""

from __future__ import annotations

import asyncio
import json
import platform
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from mini_agent.events import AgentError, AgentFinished, CompactionFinished, TurnFinished
from mini_agent.provider import ModelProvider
from mini_agent.usage import Usage
from mini_ai.pricing import ModelPrice, cost_for_usage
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
from mini_coding.paths import atomic_write_text
from mini_coding.sandbox import terminate_process
from mini_coding.session import CodingSession
from mini_coding.tools import build_shell_command, resolve_shell

EVAL_MAX_OUTPUT_CHARS = 2000
DETAIL_PREVIEW_CHARS = 120


@dataclass(frozen=True, slots=True)
class EvalOptions:
    """Session settings applied to each eval run (used by ablation variants)."""

    compaction_enabled: bool | None = None
    parallel_tool_calls: bool = True
    wrap_up_final_turn: bool = True
    context_limit: int | None = None
    compact_threshold: float | None = None
    max_turns: int | None = None


async def run_task(
    task: EvalTask,
    provider: ModelProvider,
    *,
    timeout: float | None = None,
    prices: Mapping[str, ModelPrice] | None = None,
    options: EvalOptions | None = None,
) -> EvalResult:
    """Run one task in a fresh temporary workspace through CodinSession and check it.

    Using ``CodingSession`` (with user resources and MCP disabled) means evals
    exercise the same session assembly, approval policy, compaction and
    overflow recovery as the shipped CLI instead of a bare harness.
    """
    run_options = options or EvalOptions()
    with tempfile.TemporaryDirectory(prefix=f"mini-eval-{task.id}-") as temp_dir:
        workspace = Path(temp_dir).resolve()
        _write_seed_files(workspace, task.files)
        max_turns = run_options.max_turns if run_options.max_turns is not None else task.max_turns
        compaction_enabled = (
            run_options.compaction_enabled
            if run_options.compaction_enabled is not None
            else (task.compaction_enabled if task.compaction_enabled is not None else False)
        )
        context_limit = (
            run_options.context_limit
            if run_options.context_limit is not None
            else task.context_limit
        )
        compact_threshold = (
            run_options.compact_threshold
            if run_options.compact_threshold is not None
            else task.compact_threshold
        )
        settings_kwargs: dict[str, Any] = {
            "api_key": "eval",
            "workspace": workspace,
            "max_turns": max_turns,
            "approval_mode": "auto",
            "compaction_enabled": compaction_enabled,
            "parallel_tool_calls": run_options.parallel_tool_calls,
            "wrap_up_final_turn": run_options.wrap_up_final_turn,
            "audit_log": False,
        }
        if context_limit is not None:
            settings_kwargs["context_limit"] = context_limit
        if compact_threshold is not None:
            settings_kwargs["compact_threshold"] = compact_threshold
        settings = Settings(**settings_kwargs)
        session = await CodingSession.create(
            settings,
            provider,
            interactive=False,
            load_resources=False,
            enable_mcp=False,
        )
        started = time.perf_counter()
        stop_reason = "error"
        turns = 0
        usage = Usage()
        error: str | None = None
        compactions = 0
        stream = session.prompt(task.prompt)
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
                    elif isinstance(event, CompactionFinished):
                        compactions += 1
        except TimeoutError:
            error = f"timed out after {timeout} seconds"
        finally:
            await stream.aclose()
        duration = time.perf_counter() - started
        checks = await check_workspace(workspace, task.checks)
        passed = error is None and stop_reason == "completed" and all(c.passed for c in checks)
        model_name = getattr(provider, "model", None)
        cost = (
            cost_for_usage(model_name, usage, prices)
            if isinstance(model_name, str) and model_name
            else None
        )
        return EvalResult(
            task_id=task.id,
            passed=passed,
            checks=checks,
            stop_reason=stop_reason,
            turns=turns,
            usage=usage,
            duration_seconds=duration,
            error=error,
            cost_usd=round(cost, 6) if cost is not None else None,
            compactions=compactions,
        )


async def run_eval(
    tasks: Sequence[EvalTask],
    provider: ModelProvider,
    *,
    timeout: float | None = None,
    prices: Mapping[str, ModelPrice] | None = None,
    options: EvalOptions | None = None,
) -> list[EvalResult]:
    """Run tasks sequentially and return their results in order."""
    return [
        await run_task(task, provider, timeout=timeout, prices=prices, options=options)
        for task in tasks
    ]


def render_report(results: Sequence[EvalResult], console: Console | None = None) -> None:
    """Print a rich table of task results followed by an aggregate summary."""
    target = console or Console()
    table = Table(title="minicoding evals")
    table.add_column("task")
    table.add_column("status")
    table.add_column("turns", justify="right")
    table.add_column("tokens", justify="right")
    table.add_column("time", justify="right")
    table.add_column("cost", justify="right")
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
            f"${result.cost_usd:.4f}" if result.cost_usd is not None else "-",
            escape(details[:DETAIL_PREVIEW_CHARS]) if details else "-",
        )
    target.print(table)
    passed = sum(1 for result in results if result.passed)
    total_tokens = sum(result.usage.total for result in results)
    total_time = sum(result.duration_seconds for result in results)
    summary = (
        f"[bold]{passed}/{len(results)} passed[/]  tokens={total_tokens}  time={total_time:.2f}s"
    )
    costs = [result.cost_usd for result in results if result.cost_usd is not None]
    if costs:
        summary += f"  cost=${sum(costs):.4f}"
    target.print(summary)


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
            "cost_usd": result.cost_usd,
            "compactions": result.compactions,
            "error": result.error,
            "checks": [
                {"description": check.description, "passed": check.passed, "detail": check.detail}
                for check in result.checks
            ],
        }
        for result in results
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def load_results(path: Path) -> list[EvalResult]:
    """Load a results JSON array produced by :func:`results_to_json`."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"failed to load eval results {path}: {exc}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"{path}: expected a JSON array of results")
    results: list[EvalResult] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: result #{index} must be an object")
        results.append(_parse_result(f"{path}: result #{index}", item))
    return results


def _parse_result(where: str, item: dict[str, Any]) -> EvalResult:
    error = item.get("error")
    if error is not None and not isinstance(error, str):
        raise ValueError(f"{where}: error must be a string or null")
    raw_cost = item.get("cost_usd")
    if raw_cost is not None and (
        isinstance(raw_cost, bool) or not isinstance(raw_cost, (int, float))
    ):
        raise ValueError(f"{where}: cost_usd must be a number or null")
    raw_compactions = item.get("compactions", 0)
    if (
        isinstance(raw_compactions, bool)
        or not isinstance(raw_compactions, int)
        or raw_compactions < 0
    ):
        raise ValueError(f"{where}: compactions must be a non-negative integer")
    raw_usage = item.get("usage")
    if not isinstance(raw_usage, dict):
        raise ValueError(f"{where}: usage must be an object")
    raw_checks = item.get("checks")
    if not isinstance(raw_checks, list):
        raise ValueError(f"{where}: checks must be an array")
    checks: list[CheckResult] = []
    for raw_check in raw_checks:
        if not isinstance(raw_check, dict):
            raise ValueError(f"{where}: each check must be an object")
        checks.append(
            CheckResult(
                description=_require_str(raw_check, "description", where),
                passed=_require_bool(raw_check, "passed", where),
                detail=_require_str(raw_check, "detail", where),
            )
        )
    return EvalResult(
        task_id=_require_str(item, "task_id", where),
        passed=_require_bool(item, "passed", where),
        checks=tuple(checks),
        stop_reason=_require_str(item, "stop_reason", where),
        turns=_require_int(item, "turns", where),
        usage=Usage(
            input_tokens=_require_int(raw_usage, "input_tokens", where),
            output_tokens=_require_int(raw_usage, "output_tokens", where),
        ),
        duration_seconds=_require_number(item, "duration_seconds", where),
        error=error,
        cost_usd=float(raw_cost) if raw_cost is not None else None,
        compactions=raw_compactions,
    )


def _require_str(data: dict[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{where}: {key} must be a string")
    return value


def _require_bool(data: dict[str, Any], key: str, where: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{where}: {key} must be a boolean")
    return value


def _require_int(data: dict[str, Any], key: str, where: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where}: {key} must be an integer")
    return value


def _require_number(data: dict[str, Any], key: str, where: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where}: {key} must be a number")
    return float(value)


def _summary(result: EvalResult) -> dict[str, Any]:
    return {
        "passed": result.passed,
        "turns": result.turns,
        "tokens": result.usage.total,
        "seconds": round(result.duration_seconds, 3),
    }


def _change(baseline: EvalResult | None, current: EvalResult | None) -> str:
    if baseline is None:
        return "new"
    if current is None:
        return "missing"
    if baseline.passed == current.passed:
        return "same"
    return "improved" if current.passed else "regressed"


def _comparison_rows(
    baseline: Sequence[EvalResult],
    current: Sequence[EvalResult],
) -> list[tuple[str, str, EvalResult | None, EvalResult | None]]:
    baseline_by_id = {result.task_id: result for result in baseline}
    current_by_id = {result.task_id: result for result in current}
    rows: list[tuple[str, str, EvalResult | None, EvalResult | None]] = []
    for result in current:
        previous = baseline_by_id.get(result.task_id)
        rows.append((result.task_id, _change(previous, result), previous, result))
    for result in baseline:
        if result.task_id not in current_by_id:
            rows.append((result.task_id, "missing", result, None))
    return rows


def comparison_to_json(baseline: Sequence[EvalResult], current: Sequence[EvalResult]) -> str:
    """Serialize a baseline/current comparison as a JSON array."""
    payload = [
        {
            "task_id": task_id,
            "change": change,
            "baseline": _summary(previous) if previous is not None else None,
            "current": _summary(result) if result is not None else None,
        }
        for task_id, change, previous, result in _comparison_rows(baseline, current)
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


_CHANGE_COLORS = {
    "improved": "green",
    "regressed": "red",
    "new": "cyan",
    "missing": "yellow",
    "same": "dim",
}


def render_comparison(
    baseline: Sequence[EvalResult],
    current: Sequence[EvalResult],
    console: Console | None = None,
) -> None:
    """Print a rich table comparing current results against a saved baseline."""
    target = console or Console()
    table = Table(title="minicoding eval comparison")
    table.add_column("task")
    table.add_column("baseline")
    table.add_column("current")
    table.add_column("Δturns", justify="right")
    table.add_column("Δtokens", justify="right")
    table.add_column("Δtime", justify="right")
    table.add_column("change")
    for task_id, change, previous, result in _comparison_rows(baseline, current):
        if previous is not None and result is not None:
            turns_delta = f"{result.turns - previous.turns:+d}"
            tokens_delta = f"{result.usage.total - previous.usage.total:+d}"
            time_delta = f"{result.duration_seconds - previous.duration_seconds:+.2f}s"
        else:
            turns_delta = "-"
            tokens_delta = "-"
            time_delta = "-"
        color = _CHANGE_COLORS[change]
        table.add_row(
            escape(task_id),
            _status(previous),
            _status(result),
            turns_delta,
            tokens_delta,
            time_delta,
            f"[{color}]{change}[/]",
        )
    target.print(table)
    current_passed = sum(1 for result in current if result.passed)
    baseline_passed = sum(1 for result in baseline if result.passed)
    tokens_delta_total = sum(result.usage.total for result in current) - sum(
        result.usage.total for result in baseline
    )
    time_delta_total = sum(result.duration_seconds for result in current) - sum(
        result.duration_seconds for result in baseline
    )
    target.print(
        f"[bold]current {current_passed}/{len(current)} passed "
        f"(baseline {baseline_passed}/{len(baseline)})[/]  "
        f"Δtokens={tokens_delta_total:+d}  Δtime={time_delta_total:+.2f}s"
    )


def _status(result: EvalResult | None) -> str:
    if result is None:
        return "-"
    return "[green]passed[/]" if result.passed else "[red]failed[/]"


def _write_seed_files(workspace: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        target = (workspace / name).resolve()
        if not target.is_relative_to(workspace):
            raise ValueError(f"seed file escapes workspace: {name}")
        atomic_write_text(target, content)


async def check_workspace(workspace: Path, checks: Sequence[EvalCheck]) -> tuple[CheckResult, ...]:
    """Evaluate ``checks`` against ``workspace`` without running the model.

    Exposed so callers and the test suite can verify task seeds and solutions
    directly instead of only through a full agent run.
    """
    return tuple([await _run_check(workspace, check) for check in checks])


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
    shell = resolve_shell()
    script = build_shell_command(command, shell)
    spawn_kwargs: dict[str, Any] = {}
    if platform.system() != "Windows":
        spawn_kwargs["start_new_session"] = True
    process = await asyncio.create_subprocess_exec(
        shell.executable,
        *shell.args,
        script,
        cwd=workspace,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **spawn_kwargs,
    )
    try:
        output_bytes, _ = await asyncio.wait_for(
            process.communicate(), timeout=check.timeout_seconds
        )
    except TimeoutError:
        await terminate_process(process)
        return CheckResult(description, False, f"timed out after {check.timeout_seconds}s")
    except asyncio.CancelledError:
        await terminate_process(process)
        raise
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
    """Run ``python`` checks with the interpreter hosting minicoding."""
    if command == "python":
        return f'"{sys.executable}"'
    if command.startswith("python "):
        return f'"{sys.executable}" {command[len("python") :].lstrip()}'
    return command


def _tail(output: str) -> str:
    return output[-EVAL_MAX_OUTPUT_CHARS:]
