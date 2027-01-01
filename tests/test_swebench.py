"""Offline tests for the SWE-bench dataset loader and runner orchestration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from mini_coding.evals.swebench import (
    NO_PATCH,
    RESOLVED,
    TIMEOUT,
    AgentOutcome,
    SweInstance,
    TestReport,
    load_swe_instances,
    run_swe_instance,
    run_swe_instances,
    select_instances,
    summarize_results,
    swe_results_to_json,
)
from mini_coding.evals.swebench.dataset import swe_instance_from_dict
from mini_coding.evals.swebench.runner import (
    AGENT_ERROR,
    FAIL_AND_PASS_FAILED,
    FAIL_TO_PASS_FAILED,
    PASS_TO_PASS_FAILED,
)


def _instance(
    instance_id: str = "sympy__sympy-20594",
    repo: str = "sympy/sympy",
    fail_to_pass: tuple[str, ...] = ("tests/test_core.py::test_basic",),
    pass_to_pass: tuple[str, ...] = ("tests/test_core.py::test_other",),
) -> SweInstance:
    return SweInstance(
        instance_id=instance_id,
        repo=repo,
        base_commit="abc123",
        problem_statement="Division by zero in simplify",
        test_patch="diff --git a/tests/test_core.py",
        fail_to_pass=fail_to_pass,
        pass_to_pass=pass_to_pass,
        version="1.6",
    )


def _write_jsonl(path: Path, records: list[dict[str, object]]) -> Path:
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    return path


def _record(**overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "instance_id": "sympy__sympy-20594",
        "repo": "sympy/sympy",
        "base_commit": "abc123",
        "problem_statement": "Division by zero in simplify",
        "test_patch": "diff --git a",
        "fail_to_pass": ["tests/test_core.py::test_basic"],
        "pass_to_pass": ["tests/test_core.py::test_other"],
        "version": "1.6",
    }
    record.update(overrides)
    return record


class FakeExecutor:
    """Scripted executor recording the call order for orchestration tests."""

    def __init__(
        self,
        *,
        patch: str | None = "diff --git a/fix.py b/fix.py\n+fixed",
        error: str | None = None,
        timed_out: bool = False,
        delay: float = 0.0,
        fail_to_pass: dict[str, bool] | None = None,
        pass_to_pass: dict[str, bool] | None = None,
        prepare_error: str | None = None,
        agent_error: str | None = None,
    ) -> None:
        self.patch = patch
        self.error = error
        self.timed_out = timed_out
        self.delay = delay
        self.fail_to_pass = fail_to_pass
        self.pass_to_pass = pass_to_pass
        self.prepare_error = prepare_error
        self.agent_error = agent_error
        self.calls: list[str] = []

    def prepare(self, instance: SweInstance) -> None:
        self.calls.append("prepare")
        if self.prepare_error:
            raise RuntimeError(self.prepare_error)

    async def run_agent(self, instance: SweInstance) -> AgentOutcome:
        self.calls.append("run_agent")
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.agent_error:
            raise RuntimeError(self.agent_error)
        return AgentOutcome(
            patch=self.patch,
            turns=4,
            tokens=1234,
            cost_usd=0.012,
            error=self.error,
            timed_out=self.timed_out,
        )

    def run_tests(self, instance: SweInstance) -> TestReport:
        self.calls.append("run_tests")
        return TestReport(
            fail_to_pass_results=(
                self.fail_to_pass
                if self.fail_to_pass is not None
                else {test_id: True for test_id in instance.fail_to_pass}
            ),
            pass_to_pass_results=(
                self.pass_to_pass
                if self.pass_to_pass is not None
                else {test_id: True for test_id in instance.pass_to_pass}
            ),
        )

    def cleanup(self, instance: SweInstance) -> None:
        self.calls.append("cleanup")


def test_load_swe_instances_parses_list_and_json_string_forms(tmp_path: Path) -> None:
    record = _record(pass_to_pass='["a::t1", "a::t2"]')  # dataset stores JSON strings
    path = _write_jsonl(
        tmp_path / "subset.jsonl",
        [record, _record(instance_id="django__django-11039", repo="django/django")],
    )

    instances = load_swe_instances(path)

    assert [instance.instance_id for instance in instances] == [
        "sympy__sympy-20594",
        "django__django-11039",
    ]
    assert instances[0].pass_to_pass == ("a::t1", "a::t2")
    assert instances[1].pass_to_pass == ("tests/test_core.py::test_other",)


def test_load_swe_instances_reports_line_numbers_and_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text(
        json.dumps(_record()) + "\n" + "{not json" + "\n" + json.dumps(_record()) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"bad\.jsonl:2"):
        load_swe_instances(path)

    dup = _write_jsonl(tmp_path / "dup.jsonl", [_record(), _record()])
    with pytest.raises(ValueError, match="duplicate instance_id"):
        load_swe_instances(dup)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no SWE-bench instances"):
        load_swe_instances(empty)


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"problem_statement": None}, "missing required field"),
        ({"fail_to_pass": []}, "fail_to_pass must not be empty"),
        ({"fail_to_pass": "{not json}"}, "not valid JSON"),
        ({"pass_to_pass": ["", "x"]}, "non-empty test ids"),
    ],
)
def test_swe_instance_from_dict_validation(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        swe_instance_from_dict(_record(**overrides), "where")
    with pytest.raises(ValueError, match="must be a JSON object"):
        swe_instance_from_dict(["nope"], "where")


def test_select_instances_is_deterministic_and_filtered() -> None:
    instances = [
        _instance(instance_id=f"repo__prj-{index}", repo="a/a" if index % 2 else "b/b")
        for index in range(10)
    ]
    first = select_instances(instances, count=4, seed=42)
    second = select_instances(instances, count=4, seed=42)
    assert [instance.instance_id for instance in first] == [
        instance.instance_id for instance in second
    ]
    assert len(first) == 4
    assert all(
        instance.repo == "a/a"
        for instance in select_instances(instances, count=4, seed=7, repos=("a/a",))
    )
    with pytest.raises(ValueError, match="no instances match"):
        select_instances(instances, count=4, seed=1, repos=("c/c",))
    with pytest.raises(ValueError, match="only"):
        select_instances(instances, count=99, seed=1)
    with pytest.raises(ValueError, match="count"):
        select_instances(instances, count=0, seed=1)


async def test_run_swe_instance_resolved_records_order_and_result() -> None:
    executor = FakeExecutor()
    result = await run_swe_instance(_instance(), executor, timeout=30)

    assert executor.calls == ["prepare", "run_agent", "run_tests", "cleanup"]
    assert result.resolved is True
    assert result.category == RESOLVED
    assert result.turns == 4
    assert result.tokens == 1234
    assert result.cost_usd == 0.012
    assert result.patch and "fixed" in result.patch


async def test_run_swe_instance_without_patch_is_no_patch() -> None:
    executor = FakeExecutor(patch=None)
    result = await run_swe_instance(_instance(), executor)

    assert result.category == NO_PATCH
    assert result.resolved is False
    assert "run_tests" not in executor.calls


async def test_run_swe_instance_timeout_still_cleans_up() -> None:
    executor = FakeExecutor(delay=1.0)
    result = await run_swe_instance(_instance(), executor, timeout=0.01)

    assert result.category == TIMEOUT
    assert "timed out" in (result.error or "")
    assert executor.calls == ["prepare", "run_agent", "cleanup"]


async def test_run_swe_instance_maps_agent_and_executor_errors() -> None:
    prepare_failed = FakeExecutor(prepare_error="image pull failed")
    result = await run_swe_instance(_instance(), prepare_failed)
    assert result.category == AGENT_ERROR
    assert "image pull failed" in (result.error or "")
    assert prepare_failed.calls == ["prepare", "cleanup"]

    agent_failed = FakeExecutor(agent_error="provider down")
    result = await run_swe_instance(_instance(), agent_failed)
    assert result.category == AGENT_ERROR
    assert "provider down" in (result.error or "")


async def test_run_swe_instance_judges_test_outcomes() -> None:
    partial_fail = FakeExecutor(fail_to_pass={"tests/test_core.py::test_basic": False})
    result = await run_swe_instance(_instance(), partial_fail)
    assert result.category == FAIL_TO_PASS_FAILED

    regression = FakeExecutor(pass_to_pass={"tests/test_core.py::test_other": False})
    result = await run_swe_instance(_instance(), regression)
    assert result.category == PASS_TO_PASS_FAILED

    both = FakeExecutor(
        fail_to_pass={"tests/test_core.py::test_basic": False},
        pass_to_pass={"tests/test_core.py::test_other": False},
    )
    result = await run_swe_instance(_instance(), both)
    assert result.category == FAIL_AND_PASS_FAILED


async def test_run_swe_instances_streams_results_and_summary() -> None:
    instances = [_instance(instance_id=f"sympy__sympy-{20000 + index}") for index in range(4)]
    progress: list[str] = []

    def executor_factory(instance: SweInstance) -> FakeExecutor:
        # Vary outcomes: resolve even-indexed instances, fail odd ones on F2P.
        if int(instance.instance_id.rsplit("-", 1)[1]) % 2 == 0:
            return FakeExecutor()
        return FakeExecutor(fail_to_pass={"tests/test_core.py::test_basic": False})

    results = []
    async for result in run_swe_instances(
        instances,
        executor_factory,
        timeout=30,
        concurrency=2,
        progress=progress.append,
    ):
        results.append(result)

    assert len(results) == 4
    assert len(progress) == 4
    summary = summarize_results(results, seed=42, repos=("sympy/sympy",))
    assert summary.instances == 4
    assert summary.resolved == 2
    assert summary.pass_rate == 0.5
    assert summary.categories == {FAIL_TO_PASS_FAILED: 2, RESOLVED: 2}
    assert summary.mean_turns == 4
    assert summary.total_cost_usd == pytest.approx(0.048)
    assert summary.seed == 42

    payload = json.loads(swe_results_to_json(results, summary))
    assert payload["summary"]["pass_rate"] == 0.5
    assert len(payload["results"]) == 4

    with pytest.raises(ValueError, match="empty"):
        summarize_results([])
    with pytest.raises(ValueError, match="concurrency"):
        _ = [
            result
            async for result in run_swe_instances(
                instances, lambda _i: FakeExecutor(), concurrency=0
            )
        ]
    with pytest.raises(ValueError, match="no SWE-bench"):
        _ = [result async for result in run_swe_instances([], lambda _i: FakeExecutor())]


def test_result_json_serialization_roundtrip() -> None:
    executor = FakeExecutor(error="kept for the record")
    result = asyncio.run(run_swe_instance(_instance(), executor, timeout=30))
    payload = result.to_json()
    assert payload["resolved"] is True
    assert payload["error"] == "kept for the record"
    assert payload["duration_seconds"] >= 0
