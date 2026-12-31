"""Built-in evaluation tasks, loader, runner, and ablations."""

from mini_coding.evals.ablation import (
    FailureRecord,
    Variant,
    VariantSummary,
    ablation_to_json,
    render_ablation_report,
    run_ablation,
    summarize_variant,
)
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
from mini_coding.evals.runner import (
    EvalOptions,
    check_workspace,
    comparison_to_json,
    load_results,
    render_comparison,
    render_report,
    results_to_json,
    run_eval,
    run_task,
)

__all__ = [
    "CheckResult",
    "CommandSucceeds",
    "EvalCheck",
    "EvalOptions",
    "EvalResult",
    "EvalTask",
    "FileContains",
    "FileExists",
    "FailureRecord",
    "FileNotContains",
    "Variant",
    "VariantSummary",
    "ablation_to_json",
    "check_workspace",
    "comparison_to_json",
    "default_tasks_dir",
    "load_results",
    "load_task_file",
    "load_tasks",
    "render_ablation_report",
    "render_comparison",
    "render_report",
    "results_to_json",
    "run_ablation",
    "run_eval",
    "run_task",
    "summarize_variant",
]
