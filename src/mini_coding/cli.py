"""Command-line frontend for mini-agent."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

from rich.console import Console

from mini_agent import __version__
from mini_agent.provider import ModelProvider
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.retry import RetryPolicy
from mini_coding.approvals import make_approver
from mini_coding.commands import CommandRegistry, default_commands
from mini_coding.config import DEFAULT_BASE_URL, ConfigError, Settings, load_settings
from mini_coding.evals import (
    default_tasks_dir,
    load_tasks,
    render_report,
    results_to_json,
    run_eval,
)
from mini_coding.paths import latest_session_path, new_session_path, session_paths
from mini_coding.render import Renderer
from mini_coding.resources import has_project_resources
from mini_coding.session import CodingSession
from mini_coding.trust import TrustStore

ProviderFactory = Callable[[Settings], ModelProvider]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini",
        description="A tiny coding agent written from scratch in Python.",
        epilog=(
            "Subcommands: 'mini eval' runs built-in evals; 'mini sessions' lists saved sessions."
        ),
    )
    parser.add_argument("prompt", nargs="*", help="prompt text; omit to start interactive chat")
    parser.add_argument("-m", "--model", help="model name (default: MINI_MODEL or gpt-4o-mini)")
    parser.add_argument("--base-url", help="OpenAI-compatible API base URL")
    parser.add_argument("--cwd", type=Path, help="workspace directory for tools")
    parser.add_argument("--session", type=Path, help="session JSONL file to use or create")
    parser.add_argument(
        "--continue",
        dest="continue_latest",
        action="store_true",
        help="resume the most recent session",
    )
    parser.add_argument("--max-turns", type=int, help="maximum model turns per prompt")
    parser.add_argument("--context-limit", type=int, help="context budget in tokens")
    parser.add_argument(
        "--no-compact",
        action="store_true",
        help="disable automatic context compaction",
    )
    parser.add_argument("--no-session", action="store_true", help="do not persist messages")
    parser.add_argument("--no-retry", action="store_true", help="disable provider retries")
    parser.add_argument(
        "--no-agents-md",
        action="store_true",
        help="do not load AGENTS.md into the system prompt",
    )
    parser.add_argument(
        "--no-parallel-tools",
        action="store_true",
        help="run tool calls one at a time instead of concurrently",
    )
    approval = parser.add_mutually_exclusive_group()
    approval.add_argument(
        "--yolo",
        action="store_true",
        help="auto-approve every tool call (approval mode: auto)",
    )
    approval.add_argument(
        "--readonly",
        action="store_true",
        help="deny non-read-only tool calls (approval mode: readonly)",
    )
    parser.add_argument("--version", action="version", version=f"mini-agent {__version__}")
    return parser


def _default_provider(settings: Settings) -> ModelProvider:
    if not settings.api_key and settings.base_url == DEFAULT_BASE_URL.rstrip("/"):
        raise ConfigError(
            "missing API key: set OPENAI_API_KEY or MINI_API_KEY, "
            "or pass --base-url for a local server"
        )
    return OpenAICompatibleProvider(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        retry=RetryPolicy(max_attempts=settings.retry_max_attempts),
    )


def _open_storage(args: argparse.Namespace, settings: Settings) -> JsonlSessionStorage | None:
    if args.no_session:
        return None
    metadata = {"model": settings.model, "workspace": str(settings.workspace)}
    if args.session is not None:
        if args.session.exists():
            return JsonlSessionStorage.load(args.session)
        return JsonlSessionStorage.create(args.session, metadata=metadata)
    if args.continue_latest:
        latest = latest_session_path()
        if latest is not None:
            return JsonlSessionStorage.load(latest)
    return JsonlSessionStorage.create(new_session_path(), metadata=metadata)


async def _run_prompt(session: CodingSession, text: str, renderer: Renderer) -> None:
    try:
        async for event in session.prompt(text):
            renderer.render(event)
    except (KeyboardInterrupt, asyncio.CancelledError):
        session.repair()
        renderer.console.print("\n[yellow]cancelled[/]")


def _maybe_prompt_trust(console: Console, workspace: Path) -> None:
    """Ask once whether project resources in an untrusted workspace may be used."""
    if not has_project_resources(workspace):
        return
    store = TrustStore()
    if store.is_trusted(workspace):
        return
    console.print(
        f"[yellow]project resources found in {workspace}[/] (AGENTS.md / skills / prompts)"
    )
    try:
        answer = input(f"Trust project resources in {workspace}? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        console.print()
        return
    if answer.strip().lower() in {"y", "yes"}:
        store.trust(workspace)
        console.print("[green]trusted[/] project resources for this workspace")


async def _repl(session: CodingSession, renderer: Renderer, commands: CommandRegistry) -> int:
    settings = session.settings
    location = str(session.storage.path) if session.storage is not None else "disabled"
    renderer.console.print(
        f"[dim]model={session.model} workspace={settings.workspace} session={location}[/]"
    )
    while True:
        try:
            line = (await asyncio.to_thread(input, "you> ")).strip()
        except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
            renderer.console.print()
            return 0
        if not line:
            continue
        if line in {"exit", "quit"}:
            return 0
        result = await commands.dispatch(session, line)
        if result is not None:
            if result.should_exit:
                return 0
            if result.output is not None:
                renderer.console.print(result.output)
            if result.prompt is not None:
                await _run_prompt(session, result.prompt, renderer)
            continue
        await _run_prompt(session, line, renderer)


async def _amain(
    argv: list[str] | None,
    *,
    provider_factory: ProviderFactory | None,
) -> int:
    args = build_parser().parse_args(argv)
    console = Console()
    approval_mode = "auto" if args.yolo else "readonly" if args.readonly else None
    try:
        settings = load_settings(
            model=args.model,
            base_url=args.base_url,
            workspace=args.cwd,
            max_turns=args.max_turns,
            context_limit=args.context_limit,
            compaction_enabled=not args.no_compact,
            retry_max_attempts=1 if args.no_retry else None,
            agents_md_enabled=not args.no_agents_md,
            approval_mode=approval_mode,
            parallel_tool_calls=False if args.no_parallel_tools else None,
        )
        factory = provider_factory or _default_provider
        provider = factory(settings)
        storage = _open_storage(args, settings)
    except (ConfigError, SessionError) as exc:
        console.print(f"[red]error:[/] {exc}")
        return 2

    prompt = " ".join(args.prompt).strip()
    interactive = not prompt
    if interactive:
        _maybe_prompt_trust(console, settings.workspace)
    elif has_project_resources(settings.workspace) and not TrustStore().is_trusted(
        settings.workspace
    ):
        console.print("[dim]project resources ignored: workspace is not trusted[/]")

    renderer = Renderer(console)
    approver = make_approver(console, settings.approval_mode, interactive=interactive)
    session = await CodingSession.create(
        settings,
        provider,
        storage=storage,
        interactive=interactive,
        approver=approver,
    )
    try:
        if prompt:
            await _run_prompt(session, prompt, renderer)
            return 0
        return await _repl(session, renderer, default_commands())
    finally:
        await session.aclose()


def build_eval_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini eval",
        description="Run evaluation tasks and report pass rate, turns, tokens, and time.",
    )
    parser.add_argument(
        "--tasks",
        type=Path,
        help="directory with task *.toml files (default: built-in tasks)",
    )
    parser.add_argument(
        "--filter", dest="filter_text", help="only run tasks whose id contains text"
    )
    parser.add_argument("--json", action="store_true", help="print results as JSON")
    parser.add_argument("--timeout", type=float, help="per-task timeout in seconds")
    return parser


async def _eval_main(argv: list[str], *, provider_factory: ProviderFactory | None) -> int:
    args = build_eval_parser().parse_args(argv)
    console = Console()
    tasks_dir = args.tasks or default_tasks_dir()
    try:
        tasks = load_tasks(tasks_dir)
    except ValueError as exc:
        console.print(f"[red]error:[/] {exc}")
        return 2
    if args.filter_text:
        tasks = [task for task in tasks if args.filter_text in task.id]
    if not tasks:
        console.print("[red]error:[/] no eval tasks matched")
        return 2
    try:
        settings = load_settings()
        provider = (provider_factory or _default_provider)(settings)
    except ConfigError as exc:
        console.print(f"[red]error:[/] {exc}")
        return 2
    results = await run_eval(tasks, provider, timeout=args.timeout)
    if args.json:
        print(results_to_json(results))
    else:
        render_report(results, console)
    return 0 if all(result.passed for result in results) else 1


def _sessions_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="mini sessions", description="List saved sessions.")
    parser.parse_args(argv)
    console = Console()
    available = session_paths()
    if not available:
        console.print("[dim]no sessions yet[/]")
        return 0
    for index, path in enumerate(available, start=1):
        console.print(f"{index}. {path}")
    return 0


def main(
    argv: list[str] | None = None,
    *,
    provider_factory: ProviderFactory | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] == "eval":
            return asyncio.run(_eval_main(args[1:], provider_factory=provider_factory))
        if args and args[0] == "sessions":
            return _sessions_main(args[1:])
        return asyncio.run(_amain(args, provider_factory=provider_factory))
    except KeyboardInterrupt:
        return 130
