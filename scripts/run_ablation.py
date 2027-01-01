"""Run evaluation ablations against a real model and print comparable summaries.

Examples::

    uv run python scripts/run_ablation.py --variants "baseline:3,no-compaction"
    uv run python scripts/run_ablation.py --variants baseline:2 --filter fix- --json
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

from mini_agent.provider import ModelProvider
from mini_ai.anthropic import AnthropicProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.retry import RetryPolicy
from mini_coding.config import ConfigError, Settings, load_settings
from mini_coding.evals import (
    Variant,
    ablation_to_json,
    default_tasks_dir,
    load_tasks,
    render_ablation_report,
    run_ablation,
)
from mini_coding.paths import atomic_write_text

DEFAULT_VARIANTS = "baseline:2,no-compaction,aggressive-compaction,sequential-tools"


def _variant_builders() -> dict[str, Callable[[int], Variant]]:
    return {
        "baseline": lambda repeats: Variant(
            "baseline",
            description="shipped defaults (compaction on, parallel tools on)",
            repeats=repeats,
        ),
        "no-compaction": lambda repeats: Variant(
            "no-compaction",
            description="compaction disabled",
            compaction_enabled=False,
            repeats=repeats,
        ),
        "aggressive-compaction": lambda repeats: Variant(
            "aggressive-compaction",
            description="200-token context forces mid-loop proactive compaction on every few turns",
            context_limit=200,
            repeats=repeats,
        ),
        "wide-context": lambda repeats: Variant(
            "wide-context",
            description="8k context limit (useful with --filter long-session)",
            context_limit=8000,
            repeats=repeats,
        ),
        "no-wrap-up": lambda repeats: Variant(
            "no-wrap-up",
            description="final-turn wrap-up disabled",
            wrap_up_final_turn=False,
            repeats=repeats,
        ),
        "tight-wrap-up": lambda repeats: Variant(
            "tight-wrap-up",
            description="max_turns capped at 3, final-turn wrap-up on",
            max_turns=3,
            repeats=repeats,
        ),
        "tight-no-wrap-up": lambda repeats: Variant(
            "tight-no-wrap-up",
            description="max_turns capped at 3, final-turn wrap-up off",
            max_turns=3,
            wrap_up_final_turn=False,
            repeats=repeats,
        ),
        "sequential-tools": lambda repeats: Variant(
            "sequential-tools",
            description="tool calls run one at a time",
            parallel_tool_calls=False,
            repeats=repeats,
        ),
        "reasoner": lambda repeats: Variant(
            "reasoner",
            description="same settings with deepseek-reasoner",
            model="deepseek-reasoner",
            repeats=repeats,
        ),
    }


def parse_variants(spec: str, default_repeat: int) -> list[Variant]:
    """Parse ``name[:repeats]`` comma-separated variant specs."""
    if default_repeat < 1:
        raise ValueError("--repeat must be at least 1")
    builders = _variant_builders()
    variants: list[Variant] = []
    seen: set[str] = set()
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        name, _, repeat_text = item.partition(":")
        name = name.strip()
        if name not in builders:
            known = ", ".join(sorted(builders))
            raise ValueError(f"unknown variant {name!r} (known: {known})")
        if name in seen:
            raise ValueError(f"duplicate variant {name!r}")
        seen.add(name)
        repeat = default_repeat
        if repeat_text:
            try:
                repeat = int(repeat_text)
            except ValueError as exc:
                raise ValueError(f"invalid repeat count for {name!r}: {repeat_text!r}") from exc
        if repeat < 1:
            raise ValueError(f"repeat count for {name!r} must be at least 1")
        variants.append(builders[name](repeat))
    if not variants:
        raise ValueError("no variants selected")
    return variants


def build_provider_factory(settings: Settings) -> Callable[[Variant], ModelProvider]:
    """Create one provider per job; variant.model overrides settings.model."""

    def factory(variant: Variant) -> ModelProvider:
        model = variant.model or settings.model
        if settings.provider == "anthropic":
            return AnthropicProvider(
                api_key=settings.api_key,
                base_url=settings.base_url,
                model=model,
                max_tokens=settings.max_output_tokens,
                timeout=settings.request_timeout,
                retry=RetryPolicy(max_attempts=settings.retry_max_attempts),
            )
        return OpenAICompatibleProvider(
            api_key=settings.api_key,
            base_url=settings.base_url,
            model=model,
            timeout=settings.request_timeout,
            retry=RetryPolicy(max_attempts=settings.retry_max_attempts),
        )

    return factory


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_ablation",
        description="Compare eval configurations (variants) and repeats against a real model.",
    )
    parser.add_argument("--tasks", type=Path, help="directory with TASK TOML files")
    parser.add_argument("--filter", help="only run tasks whose id contains this substring")
    parser.add_argument(
        "--variants",
        default=DEFAULT_VARIANTS,
        help=f"comma list of name[:repeats] (default: {DEFAULT_VARIANTS})",
    )
    parser.add_argument("--repeat", type=int, default=1, help="default repeats per variant")
    parser.add_argument("--timeout", type=float, default=90.0, help="per-task timeout seconds")
    parser.add_argument("--concurrency", type=int, default=4, help="parallel task runs")
    parser.add_argument("--model", help="default model name (overrides env/config)")
    parser.add_argument("--provider", choices=["openai", "anthropic"], help="provider protocol")
    parser.add_argument("--config", type=Path, help="path to config.toml")
    parser.add_argument("--save", type=Path, help="write summary JSON to this path")
    parser.add_argument("--json", action="store_true", help="print summary JSON instead of a table")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(model=args.model, provider=args.provider, config_path=args.config)
        variants = parse_variants(args.variants, args.repeat)
        tasks = load_tasks(args.tasks if args.tasks is not None else default_tasks_dir())
    except (ConfigError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.filter:
        tasks = [task for task in tasks if args.filter in task.id]
    if not tasks:
        print("error: no tasks matched", file=sys.stderr)
        return 2

    def progress(message: str) -> None:
        print(message, file=sys.stderr)

    summaries = asyncio.run(
        run_ablation(
            tasks,
            build_provider_factory(settings),
            variants,
            timeout=args.timeout,
            prices=settings.pricing,
            concurrency=args.concurrency,
            progress=progress,
        )
    )
    payload = ablation_to_json(summaries)
    if args.save is not None:
        if not args.save.parent.is_dir():
            print(f"error: directory does not exist: {args.save.parent}", file=sys.stderr)
            return 2
        try:
            atomic_write_text(args.save, payload + "\n")
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if args.json:
        print(payload)
    else:
        render_ablation_report(summaries)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
