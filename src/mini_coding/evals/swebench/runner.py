"""Offline-testable orchestration for SWE-bench instances.

``InstanceExecutor`` abstracts one instance workspace (real implementation:
the official SWE-bench Docker image in PR B). The runner only sequences the
phases and judges the outcome; everything environment-specific lives behind
the protocol, which keeps the whole flow unit-testable without Docker.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mini_coding.evals.swebench.dataset import SweInstance

RESOLVED = "resolved"
NO_PATCH = "no_patch"
AGENT_ERROR = "agent_error"
TIMEOUT = "timeout"
FAIL_TO_PASS_FAILED = "fail_to_pass_failed"  # nosec B105 - SWE-bench field name, not a secret  # nosec B105 - SWE-bench field name, not a secret
PASS_TO_PASS_FAILED = "pass_to_pass_failed"  # nosec B105 - SWE-bench field name, not a secret  # nosec B105 - SWE-bench field name, not a secret
FAIL_AND_PASS_FAILED = "fail_and_pass_failed"  # nosec B105 - SWE-bench field name, not a secret  # nosec B105 - SWE-bench field name, not a secret

FailureCategory = str


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    """What the coding agent produced for one instance."""

    patch: str | None = None
    turns: int = 0
    tokens: int = 0
    cost_usd: float | None = None
    error: str | None = None
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class TestReport:
    """Per-test results after applying ``test_patch`` and running the suite.

    Keys are test ids from ``FAIL_TO_PASS`` / ``PASS_TO_PASS``; a missing id
    counts as failed (the real executor parses the test log, and any test the
    log never mentions did not run).
    """

    # Keep pytest from trying to collect this dataclass as a test class.
    __test__ = False

    fail_to_pass_results: dict[str, bool] = field(default_factory=dict)
    pass_to_pass_results: dict[str, bool] = field(default_factory=dict)
    log: str = ""


class InstanceExecutor(Protocol):
    """Environment-specific lifecycle for one SWE-bench instance."""

    def prepare(self, instance: SweInstance) -> None:
        """Bring the workspace up at ``base_commit`` (container/image ready)."""
        ...

    async def run_agent(self, instance: SweInstance) -> AgentOutcome:
        """Run the coding agent on ``problem_statement`` and collect the patch."""
        ...

    def run_tests(self, instance: SweInstance) -> TestReport:
        """Apply ``test_patch`` and run the official test commands."""
        ...

    def cleanup(self, instance: SweInstance) -> None:
        """Stop and remove the workspace/container."""
        ...


@dataclass(frozen=True, slots=True)
class SweResult:
    """Judged outcome of one instance."""

    instance_id: str
    repo: str
    resolved: bool
    category: FailureCategory
    turns: int
    duration_seconds: float
    tokens: int = 0
    cost_usd: float | None = None
    patch: str | None = None
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "resolved": self.resolved,
            "category": self.category,
            "turns": self.turns,
            "duration_seconds": round(self.duration_seconds, 3),
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "patch": self.patch,
            "error": self.error,
        }


def _judge(report: TestReport, instance: SweInstance) -> tuple[bool, FailureCategory]:
    fail_failed = [
        test_id
        for test_id in instance.fail_to_pass
        if not report.fail_to_pass_results.get(test_id, False)
    ]
    pass_failed = [
        test_id
        for test_id in instance.pass_to_pass
        if not report.pass_to_pass_results.get(test_id, False)
    ]
    if not fail_failed and not pass_failed:
        return True, RESOLVED
    if fail_failed and pass_failed:
        return False, FAIL_AND_PASS_FAILED
    if fail_failed:
        return False, FAIL_TO_PASS_FAILED
    return False, PASS_TO_PASS_FAILED


async def run_swe_instance(
    instance: SweInstance,
    executor: InstanceExecutor,
    *,
    timeout: float | None = None,
) -> SweResult:
    """Run one instance end to end and judge it against the official tests."""
    started = time.perf_counter()
    try:
        try:
            executor.prepare(instance)
            if timeout is not None:
                async with asyncio.timeout(timeout):
                    outcome = await executor.run_agent(instance)
            else:
                outcome = await executor.run_agent(instance)
        except TimeoutError:
            return SweResult(
                instance_id=instance.instance_id,
                repo=instance.repo,
                resolved=False,
                category=TIMEOUT,
                turns=0,
                duration_seconds=time.perf_counter() - started,
                error=f"agent timed out after {timeout} seconds",
            )
        except (RuntimeError, OSError) as exc:
            return SweResult(
                instance_id=instance.instance_id,
                repo=instance.repo,
                resolved=False,
                category=AGENT_ERROR,
                turns=0,
                duration_seconds=time.perf_counter() - started,
                error=str(exc),
            )
        duration = time.perf_counter() - started
        patch = outcome.patch.strip() if outcome.patch else ""
        if not patch:
            category = AGENT_ERROR if outcome.error or outcome.timed_out else NO_PATCH
            return SweResult(
                instance_id=instance.instance_id,
                repo=instance.repo,
                resolved=False,
                category=category,
                turns=outcome.turns,
                duration_seconds=duration,
                tokens=outcome.tokens,
                cost_usd=outcome.cost_usd,
                error=outcome.error or ("agent timed out" if outcome.timed_out else None),
            )
        report = executor.run_tests(instance)
        resolved, category = _judge(report, instance)
        return SweResult(
            instance_id=instance.instance_id,
            repo=instance.repo,
            resolved=resolved,
            category=category,
            turns=outcome.turns,
            duration_seconds=duration,
            tokens=outcome.tokens,
            cost_usd=outcome.cost_usd,
            patch=patch,
            error=outcome.error,
        )
    finally:
        executor.cleanup(instance)


@dataclass(frozen=True, slots=True)
class SweSummary:
    """Aggregate outcome of a SWE-bench run."""

    instances: int
    resolved: int
    pass_rate: float
    categories: dict[str, int]
    mean_turns: float
    mean_tokens: float
    mean_duration_seconds: float
    total_cost_usd: float | None
    seed: int | None = None
    repos: tuple[str, ...] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "instances": self.instances,
            "resolved": self.resolved,
            "pass_rate": self.pass_rate,
            "categories": self.categories,
            "mean_turns": self.mean_turns,
            "mean_tokens": self.mean_tokens,
            "mean_duration_seconds": self.mean_duration_seconds,
            "total_cost_usd": self.total_cost_usd,
            "seed": self.seed,
            "repos": list(self.repos) if self.repos is not None else None,
        }


def summarize_results(
    results: Sequence[SweResult],
    *,
    seed: int | None = None,
    repos: tuple[str, ...] | None = None,
) -> SweSummary:
    """Aggregate instance results; raises on an empty run."""
    if not results:
        raise ValueError("cannot summarize an empty SWE-bench run")
    resolved = sum(1 for result in results if result.resolved)
    categories: dict[str, int] = {}
    for result in results:
        categories[result.category] = categories.get(result.category, 0) + 1
    costs = [result.cost_usd for result in results if result.cost_usd is not None]
    return SweSummary(
        instances=len(results),
        resolved=resolved,
        pass_rate=resolved / len(results),
        categories=dict(sorted(categories.items())),
        mean_turns=statistics.fmean(result.turns for result in results),
        mean_tokens=statistics.fmean(result.tokens for result in results),
        mean_duration_seconds=statistics.fmean(result.duration_seconds for result in results),
        total_cost_usd=sum(costs) if costs else None,
        seed=seed,
        repos=repos,
    )


def swe_results_to_json(
    results: Sequence[SweResult],
    summary: SweSummary,
) -> str:
    """Serialize a full run (summary first, then per-instance results)."""
    payload = {
        "summary": summary.to_json(),
        "results": [result.to_json() for result in results],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


async def run_swe_instances(
    instances: Sequence[SweInstance],
    executor_factory: Callable[[SweInstance], InstanceExecutor],
    *,
    timeout: float | None = None,
    concurrency: int = 1,
    progress: Callable[[str], None] | None = None,
) -> AsyncIterator[SweResult]:
    """Run instances with bounded concurrency, yielding results as they finish."""
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    if not instances:
        raise ValueError("no SWE-bench instances to run")
    semaphore = asyncio.Semaphore(concurrency)

    async def run_one(instance: SweInstance) -> SweResult:
        async with semaphore:
            result = await run_swe_instance(instance, executor_factory(instance), timeout=timeout)
        if progress is not None:
            status = "resolved" if result.resolved else result.category
            progress(
                f"{instance.instance_id}: {status} "
                f"({result.turns} turns, {result.duration_seconds:.1f}s)"
            )
        return result

    for coro in asyncio.as_completed([run_one(instance) for instance in instances]):
        yield await coro
