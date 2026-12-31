"""Built-in evaluation tasks, loader, and runner."""

from mini_coding.evals.loader import default_tasks_dir, load_task_file, load_tasks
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
from mini_coding.evals.runner import render_report, results_to_json, run_eval, run_task

__all__ = [
    "CheckResult",
    "CommandSucceeds",
    "EvalCheck",
    "EvalResult",
    "EvalTask",
    "FileContains",
    "FileExists",
    "FileNotContains",
    "default_tasks_dir",
    "load_task_file",
    "load_tasks",
    "render_report",
    "results_to_json",
    "run_eval",
    "run_task",
]
