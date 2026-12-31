"""Meta-tests that keep the built-in eval suite honest and solvable.

Two invariants are pinned here:

1. Every bundled task must *fail* at least one check on its seed workspace.
   A task whose seed already passes every check would silently inflate the
   pass rate, so the seed state is verified directly with ``check_workspace``.
2. Every task must be solvable by a concrete reference solution. The harder
   multi-file tasks are solved end-to-end through ``run_task`` with a
   scripted ``FakeProvider`` (no network), so the suite never ships a task
   whose checks are contradictory.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.messages import Message, ToolCall
from mini_agent.provider import ProviderRequest
from mini_agent.provider_events import ProviderDone, ProviderEvent, TextDelta, ToolCallReady
from mini_ai.fake import FakeProvider
from mini_coding.context_window import SUMMARY_SYSTEM_PROMPT
from mini_coding.evals import (
    EvalTask,
    check_workspace,
    default_tasks_dir,
    load_tasks,
    run_task,
)

TASKS = load_tasks(default_tasks_dir())
TASKS_BY_ID = {task.id: task for task in TASKS}

HARD_TASK_IDS = [
    "add-upper-flag",
    "break-import-cycle",
    "fix-cache-expiry",
    "fix-config-precedence",
    "fix-retry-boundary",
    "parallel-independent-checks",
    "long-session-compaction",
]


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> ProviderEvent:
    return ToolCallReady(ToolCall(id=call_id, name=name, arguments=arguments))


def _scripted_provider(*writes: tuple[str, str]) -> FakeProvider:
    tool_events: list[ProviderEvent] = [
        _tool_call(f"c{index}", "write", {"path": path, "content": content})
        for index, (path, content) in enumerate(writes)
    ]
    tool_events.append(ProviderDone("tool_calls"))
    return FakeProvider(
        script=[
            tool_events,
            [TextDelta("done"), ProviderDone()],
        ]
    )


def _seed(task: EvalTask, workspace: Path) -> None:
    for name, content in task.files.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("task", TASKS, ids=[task.id for task in TASKS])
async def test_builtin_task_seed_fails_at_least_one_check(task: EvalTask) -> None:
    with tempfile.TemporaryDirectory(prefix=f"mini-seed-{task.id}-") as temp_dir:
        workspace = Path(temp_dir)
        _seed(task, workspace)

        results = await check_workspace(workspace, task.checks)

    assert any(not check.passed for check in results), (
        f"task {task.id!r} already passes all checks on its seed files; "
        "the task is trivial and inflates the eval pass rate"
    )


@pytest.mark.parametrize("task_id", HARD_TASK_IDS)
async def test_hard_tasks_are_registered(task_id: str) -> None:
    assert task_id in TASKS_BY_ID


async def test_reference_solution_for_fix_cache_expiry() -> None:
    provider = _scripted_provider(
        (
            "expiry.py",
            "def is_expired(created_at, ttl, now):\n    return now - created_at >= ttl\n",
        )
    )

    result = await run_task(TASKS_BY_ID["fix-cache-expiry"], provider)

    assert result.passed, result.checks


async def test_reference_solution_for_add_upper_flag() -> None:
    provider = _scripted_provider(
        (
            "app/report.py",
            "def render(text, upper=False):\n    return text.upper() if upper else text\n",
        ),
        (
            "app/__main__.py",
            "import argparse\n"
            "\n"
            "from app.report import render\n"
            "\n"
            "\n"
            "def build_parser():\n"
            '    parser = argparse.ArgumentParser(prog="app")\n'
            '    parser.add_argument("text")\n'
            '    parser.add_argument("-u", "--upper", action="store_true")\n'
            "    return parser\n"
            "\n"
            "\n"
            "def main(argv=None):\n"
            "    args = build_parser().parse_args(argv)\n"
            "    print(render(args.text, upper=args.upper))\n"
            "\n"
            "\n"
            'if __name__ == "__main__":\n'
            "    main()\n",
        ),
    )

    result = await run_task(TASKS_BY_ID["add-upper-flag"], provider)

    assert result.passed, result.checks


async def test_reference_solution_for_break_import_cycle() -> None:
    provider = _scripted_provider(
        (
            "models.py",
            "class User:\n"
            "    def __init__(self, name, age):\n"
            "        self.name = name\n"
            "        self.age = age\n"
            "\n"
            "    def to_json(self):\n"
            "        from serializer import dumps\n"
            "\n"
            "        return dumps(self)\n",
        ),
    )

    result = await run_task(TASKS_BY_ID["break-import-cycle"], provider)

    assert result.passed, result.checks


async def test_reference_solution_for_fix_config_precedence() -> None:
    fixed = "\n".join(
        [
            'DEFAULTS = {"host": "localhost", "port": 8000, "debug": False}',
            "",
            "",
            "def load_config(env, file_values=None):",
            "    merged = dict(DEFAULTS)",
            "    if file_values:",
            "        for key, value in file_values.items():",
            "            if key in DEFAULTS:",
            "                merged[key] = value",
            "    for key, value in env.items():",
            "        if key in DEFAULTS:",
            "            merged[key] = value",
            "    return merged",
            "",
        ]
    )
    provider = _scripted_provider(("config.py", fixed))

    result = await run_task(TASKS_BY_ID["fix-config-precedence"], provider)

    assert result.passed, result.checks


async def test_reference_solution_for_fix_retry_boundary() -> None:
    fixed = "\n".join(
        [
            "RETRYABLE_STATUSES = {429, 500, 502, 503, 504}",
            "",
            "",
            "def should_retry(attempt, max_attempts, status):",
            "    if attempt >= max_attempts:",
            "        return False",
            "    return status in RETRYABLE_STATUSES",
            "",
        ]
    )
    provider = _scripted_provider(("retry.py", fixed))

    result = await run_task(TASKS_BY_ID["fix-retry-boundary"], provider)

    assert result.passed, result.checks


async def test_reference_solution_for_parallel_independent_checks() -> None:
    provider = FakeProvider(
        script=[
            [
                _tool_call("c1", "bash", {"command": "python slow_a.py"}),
                _tool_call("c2", "bash", {"command": "python slow_b.py"}),
                _tool_call("c3", "bash", {"command": "python slow_c.py"}),
                ProviderDone(),
            ],
            [
                _tool_call(
                    "c4",
                    "write",
                    {"path": "result.txt", "content": "alpha\nbravo\ncharlie\n"},
                ),
                ProviderDone(),
            ],
            [TextDelta("done"), ProviderDone()],
        ]
    )

    result = await run_task(TASKS_BY_ID["parallel-independent-checks"], provider)

    assert result.passed, result.checks
    assert result.duration_seconds < 4.0


async def test_reference_solution_for_long_session_compaction() -> None:
    task = TASKS_BY_ID["long-session-compaction"]
    per_part = {
        index: [
            match.group(1)
            for line in task.files[f"part_{index}.txt"].splitlines()
            if "flag=yes" in line
            for match in [re.search(r"id=(\S+)", line)]
            if match
        ]
        for index in range(1, 9)
    }

    class SummaryAwareProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__(script=[])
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
                yield TextDelta("Summary: keep appending ids to matches.txt.")
                yield ProviderDone()
                return
            turn = len(self.requests)
            self.requests.append(
                ProviderRequest(
                    messages=list(messages),
                    system_prompt=system_prompt,
                    tools=tools,
                    cache_key=cache_key,
                )
            )
            if turn < 16:
                part = turn // 2 + 1
                if turn % 2 == 0:
                    yield _tool_call(f"r{turn}", "read", {"path": f"part_{part}.txt"})
                else:
                    yield _tool_call(
                        f"w{turn}",
                        "write",
                        {
                            "path": f"out_{part}.txt",
                            "content": "\n".join(per_part[part]) + "\n",
                        },
                    )
                yield ProviderDone()
                return
            yield TextDelta("done")
            yield ProviderDone()

    provider = SummaryAwareProvider()

    result = await run_task(task, provider, timeout=60)

    assert result.passed, result.checks
    assert result.compactions >= 1
    assert provider.summary_calls >= 1
