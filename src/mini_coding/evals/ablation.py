"""Ablation and repeatability runner for the evaluation suite.

An ablation runs the same task set under several configuration variants (and
optionally several repeats per variant) and summarizes pass rate, variance,
cost, tokens, and latency so configuration choices can be made from numbers
instead of intuition.
"""

from __future__ import annotations

import asyncio
import json
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from mini_agent.provider import ModelProvider
from mini_ai.pricing import ModelPrice
from mini_coding.evals.models import EvalResult, EvalTask
from mini_coding.evals.runner import EvalOptions, run_task

ProviderFactory = Callable[["Variant"], ModelProvider]
ProgressCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class Variant:
    """One configuration to evaluate across the task set."""

    name: str
    description: str = ""
    compaction_enabled: bool = True
    parallel_tool_calls: bool = True
    wrap_up_final_turn: bool = True
    context_limit: int | None = None
    compact_threshold: float | None = None
    max_turns: int | None = None
    model: str | None = None
    repeats: int = 1

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("variant name must not be empty")
        if self.repeats < 1:
            raise ValueError("variant repeats must be at least 1")

    def options(self) -> EvalOptions:
        return EvalOptions(
            compaction_enabled=self.compaction_enabled,
            parallel_tool_calls=self.parallel_tool_calls,
            wrap_up_final_turn=self.wrap_up_final_turn,
            context_limit=self.context_limit,
            compact_threshold=self.compact_threshold,
            max_turns=self.max_turns,
        )


@dataclass(frozen=True, slots=True)
class FailureRecord:
    task_id: str
    repeat: int
    reason: str


@dataclass(frozen=True, slots=True)
class VariantSummary:
    variant: str
    description: str
    task_count: int
    repeats: int
    runs: int
    passed: int
    pass_rate: float
    repeat_pass_rates: tuple[float, ...]
    pass_rate_std: float
    mean_turns: float
    mean_tokens: float
    mean_duration_seconds: float
    mean_compactions: float
    total_cost_usd: float | None
    failures: tuple[FailureRecord, ...]


def _failure_reason(result: EvalResult) -> str:
    if result.error:
        return result.error
    failed_checks = [
        f"{check.description}: {check.detail}" if check.detail else check.description
        for check in result.checks
        if not check.passed
    ]
    if failed_checks:
        return "; ".join(failed_checks)
    return f"stop_reason={result.stop_reason}"


def summarize_variant(variant: Variant, results: Sequence[EvalResult]) -> VariantSummary:
    """Aggregate results for one variant (ordered repeat-major, then task order)."""
    runs = len(results)
    if runs == 0:
        raise ValueError("cannot summarize a variant with no results")
    task_count = runs // variant.repeats
    if task_count == 0 or task_count * variant.repeats != runs:
        raise ValueError(
            f"results ({runs}) do not divide into {variant.repeats} repeats of whole tasks"
        )
    passed = sum(1 for result in results if result.passed)
    repeat_pass_rates = tuple(
        sum(1 for result in results[index * task_count : (index + 1) * task_count] if result.passed)
        / task_count
        for index in range(variant.repeats)
    )
    costs = [result.cost_usd for result in results if result.cost_usd is not None]
    failures: list[FailureRecord] = []
    for index, result in enumerate(results):
        if not result.passed:
            failures.append(
                FailureRecord(
                    task_id=result.task_id,
                    repeat=index // task_count + 1,
                    reason=_failure_reason(result),
                )
            )
    return VariantSummary(
        variant=variant.name,
        description=variant.description,
        task_count=task_count,
        repeats=variant.repeats,
        runs=runs,
        passed=passed,
        pass_rate=passed / runs,
        repeat_pass_rates=repeat_pass_rates,
        pass_rate_std=statistics.pstdev(repeat_pass_rates) if variant.repeats > 1 else 0.0,
        mean_turns=statistics.fmean(result.turns for result in results),
        mean_tokens=statistics.fmean(result.usage.total for result in results),
        mean_duration_seconds=statistics.fmean(result.duration_seconds for result in results),
        mean_compactions=statistics.fmean(result.compactions for result in results),
        total_cost_usd=sum(costs) if costs else None,
        failures=tuple(failures),
    )


async def run_ablation(
    tasks: Sequence[EvalTask],
    provider_factory: ProviderFactory,
    variants: Sequence[Variant],
    *,
    timeout: float | None = None,
    prices: Mapping[str, ModelPrice] | None = None,
    concurrency: int = 1,
    progress: ProgressCallback | None = None,
) -> list[VariantSummary]:
    """Run every variant × repeat × task and return summaries in variant order.

    ``provider_factory(variant)`` is called once per (variant, repeat, task) job
    and its result is closed with ``aclose`` when the provider exposes it.
    """
    if not tasks:
        raise ValueError("no tasks to evaluate")
    if not variants:
        raise ValueError("no variants to evaluate")
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")

    jobs: list[tuple[int, int, int, Variant, EvalTask]] = []
    for variant_index, variant in enumerate(variants):
        for repeat in range(variant.repeats):
            for task in tasks:
                jobs.append((variant_index, repeat, len(jobs), variant, task))

    results: list[EvalResult | None] = [None] * len(jobs)
    semaphore = asyncio.Semaphore(concurrency)

    async def run_job(job: tuple[int, int, int, Variant, EvalTask]) -> None:
        _, repeat, order, variant, task = job
        async with semaphore:
            provider = provider_factory(variant)
            try:
                result = await run_task(
                    task,
                    provider,
                    timeout=timeout,
                    prices=prices,
                    options=variant.options(),
                )
            finally:
                close = getattr(provider, "aclose", None)
                if callable(close):
                    await close()
            results[order] = result
            if progress is not None:
                status = "passed" if result.passed else "failed"
                progress(
                    f"[{variant.name} {repeat + 1}/{variant.repeats}] "
                    f"{task.id}: {status} ({result.turns} turns, {result.duration_seconds:.1f}s)"
                )

    await asyncio.gather(*(run_job(job) for job in jobs))

    summaries: list[VariantSummary] = []
    for variant_index, variant in enumerate(variants):
        selected: list[EvalResult] = []
        ordered = sorted(
            (job for job in jobs if job[0] == variant_index),
            key=lambda job: job[2],
        )
        for job in ordered:
            value = results[job[2]]
            if value is None:  # pragma: no cover - every job assigns a result
                raise RuntimeError(f"missing result for {job[4].id}")
            selected.append(value)
        summaries.append(summarize_variant(variant, selected))
    return summaries


def render_ablation_report(
    summaries: Sequence[VariantSummary], console: Console | None = None
) -> None:
    """Print a rich table comparing variants, plus failing task lines."""
    target = console or Console()
    table = Table(title="mini-agent ablations")
    table.add_column("variant")
    table.add_column("runs", justify="right")
    table.add_column("pass", justify="right")
    table.add_column("std", justify="right")
    table.add_column("turns", justify="right")
    table.add_column("tokens", justify="right")
    table.add_column("time", justify="right")
    table.add_column("comp", justify="right")
    table.add_column("cost", justify="right")
    for summary in summaries:
        std = f"±{summary.pass_rate_std * 100:.1f}pp" if summary.repeats > 1 else "-"
        cost = f"${summary.total_cost_usd:.4f}" if summary.total_cost_usd is not None else "-"
        table.add_row(
            escape(summary.variant),
            str(summary.runs),
            f"{summary.passed}/{summary.runs} ({summary.pass_rate * 100:.1f}%)",
            std,
            f"{summary.mean_turns:.1f}",
            f"{summary.mean_tokens:.0f}",
            f"{summary.mean_duration_seconds:.1f}s",
            f"{summary.mean_compactions:.1f}",
            cost,
        )
    target.print(table)
    for summary in summaries:
        if not summary.failures:
            target.print(f"[green]{escape(summary.variant)}: all runs passed[/]")
            continue
        shown = "; ".join(
            f"{failure.task_id}#{failure.repeat} ({failure.reason})"
            for failure in summary.failures[:3]
        )
        extra = len(summary.failures) - 3
        if extra > 0:
            shown += f"; +{extra} more"
        target.print(f"[red]{escape(summary.variant)} failures:[/] {escape(shown[:300])}")


def ablation_to_json(summaries: Sequence[VariantSummary]) -> str:
    """Serialize variant summaries as a JSON array."""
    payload = [
        {
            "variant": summary.variant,
            "description": summary.description,
            "task_count": summary.task_count,
            "repeats": summary.repeats,
            "runs": summary.runs,
            "passed": summary.passed,
            "pass_rate": round(summary.pass_rate, 4),
            "repeat_pass_rates": [round(rate, 4) for rate in summary.repeat_pass_rates],
            "pass_rate_std": round(summary.pass_rate_std, 4),
            "mean_turns": round(summary.mean_turns, 3),
            "mean_tokens": round(summary.mean_tokens, 2),
            "mean_duration_seconds": round(summary.mean_duration_seconds, 3),
            "mean_compactions": round(summary.mean_compactions, 3),
            "total_cost_usd": (
                round(summary.total_cost_usd, 6) if summary.total_cost_usd is not None else None
            ),
            "failures": [
                {"task_id": failure.task_id, "repeat": failure.repeat, "reason": failure.reason}
                for failure in summary.failures
            ],
        }
        for summary in summaries
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)
