import asyncio
import io
import json
import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from mini_agent.cancel import CancelToken
from mini_agent.messages import Message, ToolCall, UserMessage
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta, ToolCallReady
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_coding.cli import main
from mini_coding.context_window import SUMMARY_SYSTEM_PROMPT
from mini_coding.evals import (
    CheckResult,
    CommandSucceeds,
    EvalOptions,
    EvalResult,
    EvalTask,
    FileContains,
    FileExists,
    FileNotContains,
    comparison_to_json,
    default_tasks_dir,
    load_results,
    load_task_file,
    load_tasks,
    render_comparison,
    render_report,
    results_to_json,
    run_eval,
    run_task,
)


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> ProviderEvent:
    return ToolCallReady(ToolCall(id=call_id, name=name, arguments=arguments))


def _factory(provider: FakeProvider) -> Any:
    def create(_settings: Any) -> FakeProvider:
        return provider

    return create


def test_load_default_tasks() -> None:
    tasks = load_tasks(default_tasks_dir())

    assert len(tasks) >= 10
    ids = [task.id for task in tasks]
    assert len(ids) == len(set(ids))
    for task in tasks:
        assert task.prompt
        assert task.checks
    assert any(task.files for task in tasks)
    assert any(isinstance(check, CommandSucceeds) for task in tasks for check in task.checks)


def test_load_task_file_parses_files_and_checks(tmp_path: Path) -> None:
    task_file = tmp_path / "demo.toml"
    task_file.write_text(
        """
[task]
id = "demo"
prompt = "do it"
max_turns = 3

[files]
"a.txt" = "hello"

[[checks]]
type = "file_exists"
path = "a.txt"

[[checks]]
type = "file_contains"
path = "a.txt"
text = "hello"

[[checks]]
type = "file_not_contains"
path = "a.txt"
text = "bye"

[[checks]]
type = "command_succeeds"
command = "python -c \\"print('ok')\\""
timeout_seconds = 5
""",
        encoding="utf-8",
    )

    task = load_task_file(task_file)

    assert task.id == "demo"
    assert task.prompt == "do it"
    assert task.max_turns == 3
    assert task.files == {"a.txt": "hello"}
    assert task.checks == (
        FileExists("a.txt"),
        FileContains("a.txt", "hello"),
        FileNotContains("a.txt", "bye"),
        CommandSucceeds("python -c \"print('ok')\"", 5),
    )
    assert load_tasks(tmp_path) == [task]


def test_loader_rejects_unknown_check_type(tmp_path: Path) -> None:
    task_file = tmp_path / "bad.toml"
    task_file.write_text(
        """
[task]
id = "bad"
prompt = "do it"

[[checks]]
type = "mystery"
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unknown check type"):
        load_task_file(task_file)


def test_loader_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not found"):
        load_tasks(tmp_path / "missing")


def test_loader_rejects_empty_checks(tmp_path: Path) -> None:
    task_file = tmp_path / "empty.toml"
    task_file.write_text('[task]\nid = "empty"\nprompt = "do it"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="must not be empty"):
        load_task_file(task_file)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("model = [unterminated\n", "failed to load eval task"),
        ('[files]\n"a.txt" = "x"\n', r"missing \[task\] table"),
        (
            '[task]\nprompt = "do it"\n[[checks]]\ntype = "file_exists"\npath = "a"\n',
            r"\[task\]\.id",
        ),
        (
            '[task]\nid = "x"\n[[checks]]\ntype = "file_exists"\npath = "a"\n',
            r"\[task\]\.prompt",
        ),
        (
            '[task]\nid = "x"\nprompt = "do"\nmax_turns = 0\n'
            '[[checks]]\ntype = "file_exists"\npath = "a"\n',
            "max_turns must be a positive integer",
        ),
        (
            'files = "nope"\n[task]\nid = "x"\nprompt = "do"\n'
            '[[checks]]\ntype = "file_exists"\npath = "a"\n',
            r"\[files\] must be a table",
        ),
        (
            '[files]\n"a.txt" = 1\n[task]\nid = "x"\nprompt = "do"\n'
            '[[checks]]\ntype = "file_exists"\npath = "a"\n',
            r"\[files\]\.a\.txt must be a string",
        ),
        ('checks = "nope"\n[task]\nid = "x"\nprompt = "do"\n', r"\[\[checks\]\] must be an array"),
        (
            'checks = ["nope"]\n[task]\nid = "x"\nprompt = "do"\n',
            "each check must be a table",
        ),
        (
            '[task]\nid = "x"\nprompt = "do"\n[[checks]]\ntype = "file_contains"\npath = "a.txt"\n',
            "requires a non-empty string 'text'",
        ),
        (
            '[task]\nid = "x"\nprompt = "do"\n[[checks]]\ntype = "command_succeeds"\n'
            'command = "echo hi"\ntimeout_seconds = 0\n',
            "timeout_seconds must be positive",
        ),
    ],
)
def test_loader_rejects_malformed_tasks(tmp_path: Path, content: str, message: str) -> None:
    task_file = tmp_path / "bad.toml"
    task_file.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_task_file(task_file)


def test_loader_reports_unreadable_task_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="failed to load eval task"):
        load_task_file(tmp_path / "missing.toml")


def test_loader_rejects_duplicate_task_ids(tmp_path: Path) -> None:
    for name in ("a.toml", "b.toml"):
        (tmp_path / name).write_text(
            """
[task]
id = "same"
prompt = "do it"

[[checks]]
type = "file_exists"
path = "a.txt"
""",
            encoding="utf-8",
        )

    with pytest.raises(ValueError, match="duplicate eval task id: same"):
        load_tasks(tmp_path)


def test_loader_rejects_seed_file_escaping_workspace(tmp_path: Path) -> None:
    task_file = tmp_path / "escape.toml"
    task_file.write_text(
        """
[task]
id = "escape"
prompt = "do it"

[files]
"../escape.txt" = "nope"

[[checks]]
type = "file_exists"
path = "a.txt"
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="escapes the workspace"):
        load_task_file(task_file)


async def test_run_task_passes_and_collects_stats() -> None:
    task = EvalTask(
        id="pass-task",
        prompt="say done",
        files={"note.txt": "hello world"},
        checks=(
            FileExists("note.txt"),
            FileContains("note.txt", "hello"),
            FileNotContains("note.txt", "goodbye"),
            CommandSucceeds("python -c \"print('ok')\""),
        ),
    )
    provider = FakeProvider(
        script=[[TextDelta("done"), ProviderDone(usage=Usage(input_tokens=10, output_tokens=5))]]
    )

    result = await run_task(task, provider)

    assert result.passed
    assert result.stop_reason == "completed"
    assert result.turns == 1
    assert result.usage == Usage(input_tokens=10, output_tokens=5)
    assert result.error is None
    assert all(check.passed for check in result.checks)
    assert result.duration_seconds >= 0
    assert provider.requests[0].messages == [UserMessage(content="say done")]


async def test_run_task_executes_tool_calls(tmp_path: Path) -> None:
    task = EvalTask(
        id="write-task",
        prompt="create out.txt",
        checks=(FileContains("out.txt", "created"),),
    )
    provider = FakeProvider(
        script=[
            [_tool_call("c1", "write", {"path": "out.txt", "content": "created"}), ProviderDone()],
            [TextDelta("created it"), ProviderDone()],
        ]
    )

    result = await run_task(task, provider)

    assert result.passed
    assert result.turns == 2
    assert not (tmp_path / "out.txt").exists()


async def test_run_task_fails_when_check_fails() -> None:
    task = EvalTask(
        id="fail-task",
        prompt="say done",
        checks=(FileExists("missing.txt"),),
    )
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    result = await run_task(task, provider)

    assert not result.passed
    assert result.stop_reason == "completed"
    assert result.checks[0].passed is False
    assert result.checks[0].detail == "missing"


async def test_run_task_command_check_uses_resolved_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mini_coding.evals import runner as runner_module

    original = runner_module.resolve_shell  # type: ignore[attr-defined]
    calls: list[int] = []

    def counting_resolve(platform_name: str | None = None) -> Any:
        calls.append(1)
        return original(platform_name)

    monkeypatch.setattr(runner_module, "resolve_shell", counting_resolve)
    task = EvalTask(
        id="cmd-shell",
        prompt="say done",
        checks=(CommandSucceeds("python -c \"print('ok')\""),),
    )
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    result = await run_task(task, provider)

    assert result.passed
    assert calls


async def test_run_task_command_check_failure_reports_output() -> None:
    task = EvalTask(
        id="cmd-fail",
        prompt="say done",
        checks=(CommandSucceeds("python -c \"import sys; print('boom'); sys.exit(3)\""),),
    )
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    result = await run_task(task, provider)

    assert not result.passed
    assert "boom" in result.checks[0].detail


async def test_run_task_timeout_reports_error() -> None:
    class SlowProvider:
        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: CancelToken,
            cache_key: str | None = None,
        ) -> AsyncIterator[ProviderEvent]:
            await asyncio.sleep(1)
            yield ProviderDone()

    task = EvalTask(id="slow", prompt="wait")

    result = await run_task(task, SlowProvider(), timeout=0.05)

    assert not result.passed
    assert result.error is not None
    assert "timed out" in result.error


async def test_run_task_records_provider_error() -> None:
    class FailingProvider:
        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: CancelToken,
            cache_key: str | None = None,
        ) -> AsyncIterator[ProviderEvent]:
            raise ProviderError("provider down")
            yield ProviderDone()

    task = EvalTask(id="err", prompt="hi", checks=(FileExists("x.txt"),))

    result = await run_task(task, FailingProvider())

    assert not result.passed
    assert result.stop_reason == "error"
    assert result.error == "provider down"


async def test_run_task_text_checks_report_failures() -> None:
    task = EvalTask(
        id="text-checks",
        prompt="say done",
        files={"note.txt": "hello"},
        checks=(
            FileContains("note.txt", "absent"),
            FileNotContains("note.txt", "hello"),
            FileContains("missing.txt", "x"),
        ),
    )
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    result = await run_task(task, provider)

    assert not result.passed
    details = [check.detail for check in result.checks]
    assert "missing text" in details[0]
    assert "unexpected text" in details[1]
    assert "missing.txt" in details[2]


async def test_run_task_command_check_timeout_and_exit_code() -> None:
    task = EvalTask(
        id="cmd-bad",
        prompt="say done",
        checks=(
            CommandSucceeds('python -c "import sys; sys.exit(2)"'),
            CommandSucceeds(
                'python -c "import time; time.sleep(5)"',
                timeout_seconds=1,
            ),
        ),
    )
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    result = await run_task(task, provider)

    assert not result.passed
    assert result.checks[0].detail == "exit code 2"
    assert "timed out after 1s" in result.checks[1].detail


def test_resolve_python_command_variants() -> None:
    from mini_coding.evals import runner as runner_module

    assert runner_module._resolve_python_command("python") == f'"{sys.executable}"'
    assert runner_module._resolve_python_command("python -V") == f'"{sys.executable}" -V'
    assert runner_module._resolve_python_command("echo hi") == "echo hi"


async def test_run_task_rejects_seed_file_escaping_workspace() -> None:
    task = EvalTask(id="escape", prompt="hi", files={"../escape.txt": "nope"})

    with pytest.raises(ValueError, match="escapes workspace"):
        await run_task(task, FakeProvider())


async def test_run_eval_report_and_json() -> None:
    tasks = [
        EvalTask(
            id="seeded",
            prompt="say done",
            files={"good.txt": "x"},
            checks=(FileExists("good.txt"),),
        ),
        EvalTask(
            id="bad",
            prompt="say done",
            checks=(FileExists("missing.txt"),),
        ),
    ]
    provider = FakeProvider(
        script=[
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=3, output_tokens=2))],
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=4, output_tokens=1))],
        ]
    )

    results = await run_eval(tasks, provider)

    assert [result.passed for result in results] == [True, False]
    assert results[0].usage == Usage(input_tokens=3, output_tokens=2)

    buffer = io.StringIO()
    render_report(results, Console(file=buffer, width=200))
    output = buffer.getvalue()
    assert "seeded" in output
    assert "bad" in output
    assert "1/2 passed" in output

    payload = json.loads(results_to_json(results))
    assert [item["task_id"] for item in payload] == ["seeded", "bad"]
    assert payload[0]["passed"] is True
    assert payload[1]["checks"][0] == {
        "description": "missing.txt exists",
        "passed": False,
        "detail": "missing",
    }
    assert payload[0]["usage"] == {"input_tokens": 3, "output_tokens": 2, "total": 5}


def test_results_to_json_serializes_error() -> None:
    result = EvalResult(
        task_id="t",
        passed=False,
        checks=(),
        stop_reason="error",
        turns=0,
        usage=Usage(input_tokens=1, output_tokens=2),
        duration_seconds=0.1234,
        error="boom",
    )

    payload = json.loads(results_to_json([result]))

    assert payload[0]["error"] == "boom"
    assert payload[0]["duration_seconds"] == 0.123
    assert payload[0]["usage"]["total"] == 3


def _write_task_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "tasks"
    directory.mkdir()
    (directory / "pass.toml").write_text(
        """
[task]
id = "pass-task"
prompt = "say done"
max_turns = 3

[files]
"ready.txt" = "ready"

[[checks]]
type = "file_exists"
path = "ready.txt"
""",
        encoding="utf-8",
    )
    (directory / "fail.toml").write_text(
        """
[task]
id = "fail-task"
prompt = "say done"
max_turns = 3

[[checks]]
type = "file_exists"
path = "missing.txt"
""",
        encoding="utf-8",
    )
    return directory


def test_cli_eval_json_and_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    provider = FakeProvider(
        script=[
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=2, output_tokens=1))],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    code = main(["eval", "--tasks", str(tasks_dir), "--json"], provider_factory=_factory(provider))

    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [(item["task_id"], item["passed"]) for item in payload] == [
        ("fail-task", False),
        ("pass-task", True),
    ]

    filtered_provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])
    code = main(
        ["eval", "--tasks", str(tasks_dir), "--filter", "pass", "--json"],
        provider_factory=_factory(filtered_provider),
    )
    filtered = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [item["task_id"] for item in filtered] == ["pass-task"]


def test_cli_eval_report_and_help(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    code = main(
        ["eval", "--tasks", str(tasks_dir), "--filter", "pass"],
        provider_factory=_factory(provider),
    )

    output = capsys.readouterr().out
    assert code == 0
    assert "pass-task" in output
    assert "1/1 passed" in output

    with pytest.raises(SystemExit) as exc:
        main(["eval", "--help"])
    assert exc.value.code == 0
    assert "--tasks" in capsys.readouterr().out


def test_cli_eval_reports_missing_tasks_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["eval", "--tasks", str(tmp_path / "nope")])

    assert code == 2
    assert "not found" in capsys.readouterr().out


def test_cli_eval_config_flag_loads_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    config = tmp_path / "custom.toml"
    config.write_text('api_key = "test-key"\nmodel = "from-config"\n', encoding="utf-8")
    captured: list[Any] = []

    def factory(settings: Any) -> FakeProvider:
        captured.append(settings)
        return FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    code = main(
        [
            "eval",
            "--tasks",
            str(tasks_dir),
            "--filter",
            "pass",
            "--config",
            str(config),
            "--json",
        ],
        provider_factory=factory,
    )
    capsys.readouterr()

    assert code == 0
    assert captured[0].model == "from-config"


def test_cli_eval_config_flag_invalid_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    config = tmp_path / "broken.toml"
    config.write_text("model = [bad\n", encoding="utf-8")

    code = main(
        ["eval", "--tasks", str(tasks_dir), "--filter", "pass", "--config", str(config)],
        provider_factory=_factory(FakeProvider()),
    )

    assert code == 2
    assert "error:" in capsys.readouterr().out


def _eval_result(
    task_id: str,
    *,
    passed: bool = True,
    turns: int = 1,
    input_tokens: int = 10,
    output_tokens: int = 5,
    seconds: float = 1.0,
    error: str | None = None,
) -> EvalResult:
    return EvalResult(
        task_id=task_id,
        passed=passed,
        checks=(CheckResult(f"{task_id} check", passed),),
        stop_reason="completed",
        turns=turns,
        usage=Usage(input_tokens=input_tokens, output_tokens=output_tokens),
        duration_seconds=seconds,
        error=error,
    )


def test_load_results_roundtrip(tmp_path: Path) -> None:
    results = [
        _eval_result("a", seconds=1.25),
        _eval_result(
            "b",
            passed=False,
            turns=3,
            input_tokens=1,
            output_tokens=2,
            seconds=0.5,
            error="boom",
        ),
    ]
    path = tmp_path / "results.json"
    path.write_text(results_to_json(results), encoding="utf-8")

    assert load_results(path) == results


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "{}",
        '[{"task_id": "a"}]',
        "[1]",
        '[{"task_id": "a", "passed": "yes"}]',
    ],
)
def test_load_results_rejects_bad_input(tmp_path: Path, content: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError):
        load_results(path)


def test_load_results_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        load_results(tmp_path / "missing.json")


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda item: item.update(error=123), "error must be a string or null"),
        (lambda item: item.update(checks="nope"), "checks must be an array"),
        (lambda item: item["checks"].append("nope"), "each check must be an object"),
        (lambda item: item.update(task_id=1), "task_id must be a string"),
        (lambda item: item.update(passed="yes"), "passed must be a boolean"),
        (lambda item: item.update(turns=True), "turns must be an integer"),
        (lambda item: item.update(duration_seconds="fast"), "duration_seconds must be a number"),
    ],
)
def test_load_results_rejects_invalid_fields(tmp_path: Path, mutate: Any, message: str) -> None:
    payload = json.loads(results_to_json([_eval_result("a")]))
    mutate(payload[0])
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_results(path)


def test_comparison_to_json_classifies_changes() -> None:
    baseline = [
        _eval_result("same", passed=True),
        _eval_result("improved", passed=False),
        _eval_result("regressed", passed=True),
        _eval_result("missing", passed=True),
    ]
    current = [
        _eval_result("same", passed=True),
        _eval_result("improved", passed=True),
        _eval_result("regressed", passed=False),
        _eval_result("new", passed=False),
    ]

    payload = json.loads(comparison_to_json(baseline, current))

    assert [item["task_id"] for item in payload] == [
        "same",
        "improved",
        "regressed",
        "new",
        "missing",
    ]
    assert [item["change"] for item in payload] == [
        "same",
        "improved",
        "regressed",
        "new",
        "missing",
    ]
    new_item = payload[3]
    assert new_item["baseline"] is None
    assert new_item["current"]["passed"] is False
    missing_item = payload[4]
    assert missing_item["current"] is None
    assert missing_item["baseline"]["passed"] is True


def test_render_comparison_outputs_table_and_summary() -> None:
    baseline = [
        _eval_result("alpha", passed=False, turns=1, input_tokens=10, output_tokens=5, seconds=1.0)
    ]
    current = [
        _eval_result("alpha", passed=True, turns=2, input_tokens=20, output_tokens=10, seconds=2.5)
    ]
    buffer = io.StringIO()

    render_comparison(baseline, current, Console(file=buffer, width=200))
    output = buffer.getvalue()

    assert "alpha" in output
    assert "passed" in output
    assert "improved" in output
    assert "+1" in output
    assert "+15" in output
    assert "+1.50s" in output
    assert "current 1/1 passed (baseline 0/1)" in output


def test_cli_eval_save_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    baseline_path = tmp_path / "baseline.json"
    provider = FakeProvider(
        script=[
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=2, output_tokens=1))],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    code = main(
        ["eval", "--tasks", str(tasks_dir), "--json", "--save", str(baseline_path)],
        provider_factory=_factory(provider),
    )
    payload = json.loads(capsys.readouterr().out)

    assert code == 1
    saved = load_results(baseline_path)
    assert [result.task_id for result in saved] == [item["task_id"] for item in payload]
    assert [result.passed for result in saved] == [item["passed"] for item in payload]

    compare_provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])
    code = main(
        [
            "eval",
            "--tasks",
            str(tasks_dir),
            "--filter",
            "pass",
            "--json",
            "--compare",
            str(baseline_path),
        ],
        provider_factory=_factory(compare_provider),
    )
    comparison = json.loads(capsys.readouterr().out)

    assert code == 0
    assert [(item["task_id"], item["change"]) for item in comparison] == [
        ("pass-task", "same"),
        ("fail-task", "missing"),
    ]

    table_provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])
    code = main(
        [
            "eval",
            "--tasks",
            str(tasks_dir),
            "--filter",
            "pass",
            "--compare",
            str(baseline_path),
        ],
        provider_factory=_factory(table_provider),
    )
    output = capsys.readouterr().out

    assert code == 0
    assert "pass-task" in output
    assert "current 1/1 passed (baseline 1/2)" in output


def test_cli_eval_compare_rejects_bad_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    baseline = tmp_path / "bad.json"
    baseline.write_text("{not json", encoding="utf-8")
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    code = main(
        [
            "eval",
            "--tasks",
            str(tasks_dir),
            "--filter",
            "pass",
            "--compare",
            str(baseline),
        ],
        provider_factory=_factory(provider),
    )
    output = capsys.readouterr().out

    assert code == 2
    assert "error:" in output


def test_cli_eval_save_requires_existing_parent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_dir = _write_task_dir(tmp_path)
    provider = FakeProvider(script=[[TextDelta("done"), ProviderDone()]])

    code = main(
        [
            "eval",
            "--tasks",
            str(tasks_dir),
            "--filter",
            "pass",
            "--save",
            str(tmp_path / "missing" / "out.json"),
        ],
        provider_factory=_factory(provider),
    )
    output = capsys.readouterr().out

    assert code == 2
    assert "error:" in output


async def test_new_tasks_pass_with_expected_solutions() -> None:
    tasks = {task.id: task for task in load_tasks(default_tasks_dir())}

    add_provider = FakeProvider(
        script=[
            [
                _tool_call(
                    "c1",
                    "write",
                    {
                        "path": "strings.py",
                        "content": (
                            "def shout(text):\n"
                            "    return text.upper()\n"
                            "\n"
                            "\n"
                            "def whisper(text):\n"
                            "    return text.lower()\n"
                        ),
                    },
                ),
                _tool_call(
                    "c2",
                    "write",
                    {
                        "path": "main.py",
                        "content": (
                            "from strings import shout, whisper\n"
                            "\n"
                            'print(shout("hi"))\n'
                            'print(whisper("HELLO"))\n'
                        ),
                    },
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    add_result = await run_task(tasks["add-function-and-use"], add_provider)
    assert add_result.passed, add_result.checks

    search_provider = FakeProvider(
        script=[
            [
                _tool_call(
                    "c1",
                    "write",
                    {"path": "todos.txt", "content": "docs/notes.md\nsrc/a.py\nsrc/c.py\n"},
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    search_result = await run_task(tasks["search-and-report"], search_provider)
    assert search_result.passed, search_result.checks

    fixed_parser = (
        "def parse_positive(text):\n"
        "    if not text:\n"
        '        raise ValueError("must be positive")\n'
        "    value = int(text)\n"
        "    if value <= 0:\n"
        '        raise ValueError("must be positive")\n'
        "    return value\n"
    )
    fix_provider = FakeProvider(
        script=[
            [
                _tool_call("c1", "write", {"path": "parser.py", "content": fixed_parser}),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    fix_result = await run_task(tasks["fix-boundary-case"], fix_provider)
    assert fix_result.passed, fix_result.checks

    remove_provider = FakeProvider(
        script=[
            [
                _tool_call(
                    "c1",
                    "write",
                    {
                        "path": "utils.py",
                        "content": "def normalize(text):\n    return text.strip().lower()\n",
                    },
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    remove_result = await run_task(tasks["remove-unused-function"], remove_provider)
    assert remove_result.passed, remove_result.checks

    greet_provider = FakeProvider(
        script=[
            [
                _tool_call(
                    "c1",
                    "write",
                    {
                        "path": "greet.py",
                        "content": 'def greet(name):\n    return f"Hello, {name}!"\n',
                    },
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    greet_result = await run_task(tasks["create-helper-module"], greet_provider)
    assert greet_result.passed, greet_result.checks

    import_provider = FakeProvider(
        script=[
            [
                _tool_call(
                    "c1",
                    "write",
                    {
                        "path": "main.py",
                        "content": "from pkg.helper import double\n\nprint(double(5))\n",
                    },
                ),
                ProviderDone("tool_calls"),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )
    import_result = await run_task(tasks["fix-import"], import_provider)
    assert import_result.passed, import_result.checks


def test_cli_sessions_subcommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("MINI_HOME", str(home))

    assert main(["sessions"]) == 0
    assert "no sessions yet" in capsys.readouterr().out

    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    saved = sessions / "20260101-000000-abcdef.jsonl"
    saved.write_text("", encoding="utf-8")

    assert main(["sessions"]) == 0
    assert saved.name in capsys.readouterr().out.replace("\n", "")


def test_load_task_supports_session_settings(tmp_path: Path) -> None:
    path = tmp_path / "t.toml"
    path.write_text(
        "[task]\n"
        'id = "t"\n'
        'prompt = "go"\n'
        "compaction_enabled = true\n"
        "context_limit = 4000\n"
        "compact_threshold = 0.5\n"
        "\n"
        "[[checks]]\n"
        'type = "file_exists"\n'
        'path = "x"\n',
        encoding="utf-8",
    )

    task = load_task_file(path)

    assert task.compaction_enabled is True
    assert task.context_limit == 4000
    assert task.compact_threshold == 0.5


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('compaction_enabled = "yes"', "compaction_enabled must be true or false"),
        ("context_limit = 0", "context_limit must be a positive integer"),
        ("context_limit = true", "context_limit must be a positive integer"),
        ("compact_threshold = 0", "compact_threshold must be in (0, 1]"),
        ("compact_threshold = 1.5", "compact_threshold must be in (0, 1]"),
    ],
)
def test_load_task_rejects_bad_session_settings(tmp_path: Path, line: str, message: str) -> None:
    path = tmp_path / "t.toml"
    path.write_text(
        f'[task]\nid = "t"\nprompt = "go"\n{line}\n\n[[checks]]\n'
        'type = "file_exists"\npath = "x"\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=re.escape(message)):
        load_task_file(path)


def test_results_json_roundtrip_keeps_compactions(tmp_path: Path) -> None:
    result = EvalResult(
        task_id="t",
        passed=True,
        checks=(),
        stop_reason="completed",
        turns=3,
        usage=Usage(input_tokens=10, output_tokens=5),
        duration_seconds=1.0,
        compactions=2,
    )
    payload = json.loads(results_to_json([result]))
    assert payload[0]["compactions"] == 2

    path = tmp_path / "results.json"
    path.write_text(results_to_json([result]), encoding="utf-8")
    assert load_results(path)[0].compactions == 2

    legacy = json.loads(results_to_json([result]))
    del legacy[0]["compactions"]
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert load_results(path)[0].compactions == 0

    legacy[0]["compactions"] = -1
    path.write_text(json.dumps(legacy), encoding="utf-8")
    with pytest.raises(ValueError, match="compactions must be a non-negative integer"):
        load_results(path)


async def test_task_session_settings_drive_compaction_and_options_override() -> None:
    task = EvalTask(
        id="t",
        prompt="read big.txt",
        files={"big.txt": "x" * 4000},
        compaction_enabled=True,
        context_limit=1000,
        max_turns=4,
    )

    class SummaryProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__(
                script=[
                    [_tool_call("c1", "read", {"path": "big.txt"}), ProviderDone()],
                    [_tool_call("c2", "read", {"path": "big.txt"}), ProviderDone()],
                    [TextDelta("done"), ProviderDone()],
                ]
            )
            self.summary_calls = 0

        async def stream(
            self,
            messages: list[Message],
            *,
            system_prompt: str,
            tools: list[dict[str, Any]],
            cancel: CancelToken,
            cache_key: str | None = None,
        ) -> AsyncIterator[ProviderEvent]:
            if system_prompt == SUMMARY_SYSTEM_PROMPT:
                self.summary_calls += 1
                yield TextDelta("summary")
                yield ProviderDone()
                return
            async for event in super().stream(
                messages,
                system_prompt=system_prompt,
                tools=tools,
                cancel=cancel,
                cache_key=cache_key,
            ):
                yield event

    provider = SummaryProvider()
    result = await run_task(task, provider, timeout=30)

    assert result.passed, result.checks
    assert result.compactions >= 1
    assert provider.summary_calls >= 1

    disabled_provider = SummaryProvider()
    disabled = await run_task(
        task,
        disabled_provider,
        timeout=30,
        options=EvalOptions(compaction_enabled=False),
    )
    assert disabled.passed, disabled.checks
    assert disabled.compactions == 0
    assert disabled_provider.summary_calls == 0
