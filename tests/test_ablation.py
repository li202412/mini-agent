"""Tests for the ablation / repeatability runner."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from rich.console import Console

from mini_agent.provider import ModelProvider
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.usage import Usage
from mini_ai.fake import FakeProvider
from mini_coding.evals import (
    EvalOptions,
    EvalResult,
    EvalTask,
    FileContains,
    Variant,
    ablation_to_json,
    render_ablation_report,
    run_ablation,
    run_task,
    summarize_variant,
)
from mini_coding.evals import ablation as ablation_module


def _result(
    task_id: str,
    *,
    passed: bool,
    turns: int = 2,
    tokens: int = 100,
    duration: float = 1.0,
    cost: float | None = 0.01,
    error: str | None = None,
    compactions: int = 0,
) -> EvalResult:
    return EvalResult(
        task_id=task_id,
        passed=passed,
        checks=(),
        stop_reason="completed" if passed else "error",
        turns=turns,
        usage=Usage(input_tokens=tokens - 10, output_tokens=10),
        duration_seconds=duration,
        error=error,
        cost_usd=cost,
        compactions=compactions,
    )


def test_variant_validation_and_options() -> None:
    with pytest.raises(ValueError, match="name"):
        Variant("  ")
    with pytest.raises(ValueError, match="repeats"):
        Variant("x", repeats=0)
    options = Variant(
        "custom",
        compaction_enabled=False,
        parallel_tool_calls=False,
        context_limit=1400,
        compact_threshold=0.5,
    ).options()
    assert options == EvalOptions(
        compaction_enabled=False,
        parallel_tool_calls=False,
        context_limit=1400,
        compact_threshold=0.5,
    )


def test_summarize_variant_computes_variance_and_failures() -> None:
    variant = Variant("v", repeats=2)
    results = [
        _result("a", passed=True),
        _result("b", passed=True),
        _result("a", passed=True, turns=4, tokens=200, duration=2.0, cost=None),
        _result("b", passed=False, error="boom"),
    ]

    summary = summarize_variant(variant, results)

    assert summary.task_count == 2
    assert summary.runs == 4
    assert summary.passed == 3
    assert summary.pass_rate == pytest.approx(0.75)
    assert summary.repeat_pass_rates[0] == pytest.approx(1.0)
    assert summary.repeat_pass_rates[1] == pytest.approx(0.5)
    assert summary.pass_rate_std == pytest.approx(0.25)
    assert summary.mean_turns == pytest.approx(2.5)
    assert summary.mean_tokens == pytest.approx(125.0)
    assert summary.mean_duration_seconds == pytest.approx(1.25)
    assert summary.total_cost_usd == pytest.approx(0.03)
    assert len(summary.failures) == 1
    failure = summary.failures[0]
    assert (failure.task_id, failure.repeat, failure.reason) == ("b", 2, "boom")


def test_summarize_variant_rejects_bad_shapes() -> None:
    with pytest.raises(ValueError, match="no results"):
        summarize_variant(Variant("v"), [])
    with pytest.raises(ValueError, match="do not divide"):
        summarize_variant(Variant("v", repeats=2), [_result("a", passed=True)])


async def test_run_ablation_wires_variants_providers_and_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, EvalOptions]] = []
    closed: list[str] = []

    class DummyProvider(FakeProvider):
        def __init__(self, name: str) -> None:
            super().__init__()
            self.name = name

        async def aclose(self) -> None:
            closed.append(self.name)

    def factory(variant: Variant) -> ModelProvider:
        return DummyProvider(variant.name)

    async def fake_run_task(
        task: EvalTask,
        provider: Any,
        *,
        timeout: float | None = None,
        prices: Any = None,
        options: EvalOptions | None = None,
    ) -> EvalResult:
        assert timeout == 30
        assert options is not None
        name = getattr(provider, "name", "")
        calls.append((name, task.id, options))
        return _result(task.id, passed=name == "baseline")

    monkeypatch.setattr(ablation_module, "run_task", fake_run_task)
    tasks = [EvalTask(id="a", prompt="x"), EvalTask(id="b", prompt="y")]
    variants = [
        Variant("baseline", repeats=2),
        Variant(
            "no-compact",
            compaction_enabled=False,
            parallel_tool_calls=False,
            context_limit=1400,
            compact_threshold=0.5,
        ),
    ]

    summaries = await run_ablation(tasks, factory, variants, timeout=30, concurrency=2)

    assert len(calls) == 6
    assert len(closed) == 6
    assert [summary.variant for summary in summaries] == ["baseline", "no-compact"]
    assert summaries[0].runs == 4
    assert summaries[0].pass_rate == pytest.approx(1.0)
    assert summaries[0].repeats == 2
    assert summaries[1].runs == 2
    assert summaries[1].pass_rate == pytest.approx(0.0)
    no_compact_calls = [call for call in calls if call[0] == "no-compact"]
    assert no_compact_calls[0][2] == EvalOptions(
        compaction_enabled=False,
        parallel_tool_calls=False,
        context_limit=1400,
        compact_threshold=0.5,
    )


async def test_run_ablation_rejects_bad_inputs() -> None:
    provider = FakeProvider()
    with pytest.raises(ValueError, match="no tasks"):
        await run_ablation([], lambda _variant: provider, [Variant("v")])
    with pytest.raises(ValueError, match="no variants"):
        await run_ablation([EvalTask(id="t", prompt="x")], lambda _variant: provider, [])
    with pytest.raises(ValueError, match="concurrency"):
        await run_ablation(
            [EvalTask(id="t", prompt="x")],
            lambda _variant: provider,
            [Variant("v")],
            concurrency=0,
        )


async def test_run_ablation_with_fake_providers_end_to_end() -> None:
    def factory(_variant: Variant) -> FakeProvider:
        return FakeProvider(
            script=[
                [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=10, output_tokens=5))]
            ]
        )

    tasks = [
        EvalTask(
            id="pass",
            prompt="ok",
            files={"ready.txt": "ready"},
            checks=(FileContains("ready.txt", "ready"),),
        ),
        EvalTask(id="fail", prompt="nope", checks=(FileContains("missing.txt", "x"),)),
    ]
    variants = [Variant("baseline", repeats=2)]

    summaries = await run_ablation(
        tasks,
        factory,
        variants,
        timeout=30,
        prices=None,
        concurrency=2,
    )

    summary = summaries[0]
    assert summary.runs == 4
    assert summary.passed == 2
    assert summary.repeat_pass_rates[0] == pytest.approx(0.5)
    assert summary.repeat_pass_rates[1] == pytest.approx(0.5)
    assert summary.pass_rate_std == pytest.approx(0.0)
    assert {failure.task_id for failure in summary.failures} == {"fail"}
    assert summary.total_cost_usd is None


async def test_run_task_accepts_eval_options() -> None:
    provider = FakeProvider(
        script=[[TextDelta("done"), ProviderDone(usage=Usage(input_tokens=10, output_tokens=5))]]
    )
    task = EvalTask(id="opts", prompt="say done")

    result = await run_task(
        task,
        provider,
        timeout=30,
        options=EvalOptions(
            compaction_enabled=True,
            parallel_tool_calls=False,
            context_limit=1400,
            compact_threshold=0.5,
        ),
    )

    assert result.passed
    assert result.stop_reason == "completed"


def test_report_and_json_render_variants() -> None:
    summaries = [
        summarize_variant(
            Variant("baseline", description="defaults", repeats=2),
            [
                _result("a", passed=True),
                _result("b", passed=False, error="checks failed"),
                _result("a", passed=True),
                _result("b", passed=True),
            ],
        ),
        summarize_variant(
            Variant("no-cost"),
            [_result("a", passed=True, cost=None)],
        ),
    ]

    buffer = io.StringIO()
    render_ablation_report(summaries, console=Console(file=buffer, width=220))
    output = buffer.getvalue()
    assert "mini-agent ablations" in output
    assert "baseline" in output
    assert "±25.0pp" in output
    assert "checks failed" in output
    assert "no-cost: all runs passed" in output

    payload = json.loads(ablation_to_json(summaries))
    assert payload[0]["variant"] == "baseline"
    assert payload[0]["repeats"] == 2
    assert payload[0]["pass_rate"] == pytest.approx(0.75)
    assert payload[0]["pass_rate_std"] == pytest.approx(0.25)
    assert payload[0]["failures"][0]["reason"] == "checks failed"
    assert payload[1]["total_cost_usd"] is None


def test_variant_wrap_up_option_flows_to_eval_options() -> None:
    assert Variant("baseline").options().wrap_up_final_turn is True
    disabled = Variant("no-wrap-up", wrap_up_final_turn=False, repeats=1).options()
    assert disabled.wrap_up_final_turn is False


def test_variant_max_turns_override_flows_to_options() -> None:
    options = Variant("tight", max_turns=3).options()
    assert options.max_turns == 3
    assert Variant("baseline").options().max_turns is None


async def test_run_task_respects_max_turns_override() -> None:
    provider = FakeProvider(
        script=[[TextDelta("wrapped"), ProviderDone(usage=Usage(input_tokens=5, output_tokens=2))]]
    )
    task = EvalTask(id="tight", prompt="go", max_turns=5)

    result = await run_task(task, provider, timeout=30, options=EvalOptions(max_turns=1))

    assert result.turns == 1
    assert result.stop_reason == "completed"
    assert provider.requests[0].tools == []
    assert "final turn" in provider.requests[0].system_prompt.lower()


def test_summarize_variant_reports_mean_compactions() -> None:
    summary = summarize_variant(
        Variant("compacting"),
        [
            _result("a", passed=True, compactions=2),
            _result("b", passed=True, compactions=4),
        ],
    )

    assert summary.mean_compactions == pytest.approx(3.0)
    payload = json.loads(ablation_to_json([summary]))
    assert payload[0]["mean_compactions"] == 3.0
