"""Command-line frontend for mini-agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from rich.console import Console

from mini_agent import __version__
from mini_agent.events import AgentEvent
from mini_agent.provider import ModelProvider
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_ai.anthropic import AnthropicProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.redact import redact_secrets
from mini_ai.retry import RetryPolicy
from mini_coding.approvals import make_approver
from mini_coding.commands import CommandRegistry, default_commands
from mini_coding.config import (
    DEFAULT_ANTHROPIC_BASE_URL,
    DEFAULT_BASE_URL,
    PROVIDER_KINDS,
    ConfigError,
    Settings,
    load_settings,
)
from mini_coding.evals import (
    comparison_to_json,
    default_tasks_dir,
    load_results,
    load_tasks,
    render_comparison,
    render_report,
    results_to_json,
    run_eval,
)
from mini_coding.history import ReplHistory
from mini_coding.mcp import discover_mcp_servers
from mini_coding.paths import (
    atomic_write_text,
    audit_log_path,
    latest_session_path,
    mini_home,
    new_session_path,
    prune_sessions,
    session_paths,
)
from mini_coding.render import Renderer
from mini_coding.resources import has_project_resources
from mini_coding.sandbox import docker_available
from mini_coding.session import CodingSession
from mini_coding.trust import TrustStore

ProviderFactory = Callable[[Settings], ModelProvider]
CONTINUATION_PROMPT = "... "


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini",
        description="A tiny coding agent written from scratch in Python.",
        epilog=(
            "Subcommands: 'mini eval' runs built-in evals; 'mini sessions' lists saved sessions; "
            "'mini doctor' checks the local environment."
        ),
    )
    parser.add_argument("prompt", nargs="*", help="prompt text; omit to start interactive chat")
    parser.add_argument("-m", "--model", help="model name (default: MINI_MODEL or gpt-4o-mini)")
    parser.add_argument(
        "--provider",
        choices=list(PROVIDER_KINDS),
        help="provider protocol: openai (default) or anthropic (MINI_PROVIDER / config.toml)",
    )
    parser.add_argument(
        "--base-url",
        help="API base URL (OpenAI-compatible, or Anthropic base ending in /anthropic or /v1)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="path to config.toml (default: $MINI_HOME/config.toml)",
    )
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
    parser.add_argument(
        "--sandbox",
        choices=["local", "docker"],
        help="where bash commands run: local shell (default) or a Docker container",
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
    if settings.provider == "anthropic":
        if not settings.api_key and settings.base_url == DEFAULT_ANTHROPIC_BASE_URL.rstrip("/"):
            raise ConfigError(
                "missing API key: set ANTHROPIC_API_KEY or MINI_API_KEY, "
                "or pass --base-url for a local server"
            )
        return AnthropicProvider(
            api_key=settings.api_key,
            base_url=settings.base_url,
            model=settings.model,
            max_tokens=settings.max_output_tokens,
            timeout=settings.request_timeout,
            retry=RetryPolicy(max_attempts=settings.retry_max_attempts),
        )
    if not settings.api_key and settings.base_url == DEFAULT_BASE_URL.rstrip("/"):
        raise ConfigError(
            "missing API key: set OPENAI_API_KEY or MINI_API_KEY, "
            "or pass --base-url for a local server"
        )
    return OpenAICompatibleProvider(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        timeout=settings.request_timeout,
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
        f"[yellow]project resources found in {workspace}[/] "
        "(AGENTS.md / skills / prompts / .mcp.json)"
    )
    try:
        answer = input(f"Trust project resources in {workspace}? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        console.print()
        return
    if answer.strip().lower() in {"y", "yes"}:
        store.trust(workspace)
        console.print("[green]trusted[/] project resources for this workspace")


def _stdin_is_interactive() -> bool:
    return sys.stdin.isatty()


def _resolve_future(future: asyncio.Future[str | None], value: str | None) -> None:
    if not future.done():
        future.set_result(value)


class _LineReader:
    """Reads stdin on a daemon thread so one pending read can outlive a run."""

    def __init__(self) -> None:
        self._future: asyncio.Future[str | None] | None = None

    def read(self, prompt: str) -> asyncio.Future[str | None]:
        """Start a read, or reuse the still-pending one from an earlier call."""
        if self._future is not None and not self._future.done():
            return self._future
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()
        self._future = future

        def worker() -> None:
            try:
                line: str | None = input(prompt)
            except (EOFError, KeyboardInterrupt, StopIteration):
                line = None
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(_resolve_future, future, line)

        threading.Thread(target=worker, daemon=True).start()
        return future


def _continuation_prefix(line: str) -> str | None:
    """Return the line without its trailing backslash when it continues on the next line."""
    stripped = line.rstrip()
    if not stripped.endswith("\\"):
        return None
    return stripped[:-1].rstrip()


async def _read_input(reader: _LineReader, prompt: str) -> str | None:
    """Read one REPL input, joining consecutive lines that end with a backslash."""
    raw = await reader.read(prompt)
    if raw is None:
        return None
    parts: list[str] = []
    while True:
        head = _continuation_prefix(raw)
        if head is None:
            parts.append(raw)
            return "\n".join(parts)
        parts.append(head)
        raw = await reader.read(CONTINUATION_PROMPT)
        if raw is None:
            return None


async def _run_prompt_interactive(
    session: CodingSession,
    text: str,
    renderer: Renderer,
    reader: _LineReader,
    *,
    steering: bool,
) -> asyncio.Future[str | None] | None:
    """Run one prompt, optionally consuming steering/cancel input while it runs."""
    input_future: asyncio.Future[str | None] | None = None
    try:
        stream = session.prompt(text)
        event_task: asyncio.Future[AgentEvent] | None = asyncio.ensure_future(anext(stream))
        if steering:
            input_future = reader.read("")
        try:
            while event_task is not None:
                wait_set: set[asyncio.Future[Any]] = {event_task}
                if input_future is not None and not input_future.done():
                    wait_set.add(input_future)
                done, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
                if event_task in done:
                    try:
                        event = event_task.result()
                    except StopAsyncIteration:
                        event_task = None
                        break
                    renderer.render(event)
                    event_task = asyncio.ensure_future(anext(stream))
                if input_future is not None and input_future in done:
                    line = input_future.result()
                    if line is None:
                        input_future = None
                    else:
                        stripped = line.strip()
                        if stripped == "/cancel":
                            session.harness.cancel()
                            renderer.console.print("[yellow]cancelling[/]")
                        elif stripped:
                            session.harness.steer(stripped)
                            renderer.console.print("[dim]steer queued[/]")
                        input_future = reader.read("")
        finally:
            if event_task is not None:
                if not event_task.done():
                    event_task.cancel()
                await asyncio.gather(event_task, return_exceptions=True)
            await stream.aclose()
    except (KeyboardInterrupt, asyncio.CancelledError):
        session.repair()
        renderer.console.print("\n[yellow]cancelled[/]")
    if input_future is not None and not input_future.done():
        return input_future
    return None


async def _repl(
    session: CodingSession,
    renderer: Renderer,
    commands: CommandRegistry,
    reader: _LineReader | None = None,
) -> int:
    settings = session.settings
    location = str(session.storage.path) if session.storage is not None else "disabled"
    renderer.console.print(
        f"[dim]model={session.model} workspace={settings.workspace} session={location}[/]"
    )
    interactive = _stdin_is_interactive()
    if interactive:
        renderer.console.print("[dim]运行中输入内容可 steer，/cancel 取消当前任务[/]")
    line_reader = reader or _LineReader()
    history = ReplHistory()
    history.sync_readline()
    pending: asyncio.Future[str | None] | None = None
    while True:
        try:
            if pending is not None and not pending.done():
                raw = await pending
            else:
                raw = await _read_input(line_reader, "you> ")
            pending = None
        except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
            renderer.console.print()
            return 0
        if raw is None:
            renderer.console.print()
            return 0
        line = raw.strip()
        if not line:
            continue
        if line in {"exit", "quit"}:
            return 0
        result = await commands.dispatch(session, line)
        if result is not None:
            if result.should_exit:
                return 0
            history.add(line)
            if result.output is not None:
                renderer.console.print(result.output)
            if result.prompt is not None:
                pending = await _run_prompt_interactive(
                    session,
                    result.prompt,
                    renderer,
                    line_reader,
                    steering=interactive,
                )
            continue
        history.add(line)
        pending = await _run_prompt_interactive(
            session, line, renderer, line_reader, steering=interactive
        )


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
            provider=args.provider,
            workspace=args.cwd,
            max_turns=args.max_turns,
            context_limit=args.context_limit,
            compaction_enabled=False if args.no_compact else None,
            retry_max_attempts=1 if args.no_retry else None,
            agents_md_enabled=False if args.no_agents_md else None,
            approval_mode=approval_mode,
            parallel_tool_calls=False if args.no_parallel_tools else None,
            sandbox=args.sandbox,
            config_path=args.config,
        )
        factory = provider_factory or _default_provider
        provider = factory(settings)
        storage = _open_storage(args, settings)
    except (ConfigError, SessionError) as exc:
        console.print(f"[red]error:[/] {redact_secrets(str(exc))}")
        return 2

    prompt = " ".join(args.prompt).strip()
    interactive = not prompt
    if interactive:
        _maybe_prompt_trust(console, settings.workspace)
    elif has_project_resources(settings.workspace) and not TrustStore().is_trusted(
        settings.workspace
    ):
        console.print("[dim]project resources ignored: workspace is not trusted[/]")

    renderer = Renderer(console, model=settings.model, prices=settings.pricing)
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
    parser.add_argument("--provider", choices=list(PROVIDER_KINDS), help="provider protocol")
    parser.add_argument("--model", help="model name override")
    parser.add_argument("--base-url", help="API base URL override")
    parser.add_argument("--save", type=Path, help="write raw results JSON to this path")
    parser.add_argument(
        "--compare",
        type=Path,
        help="compare current results against a saved baseline JSON file",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="path to config.toml (default: $MINI_HOME/config.toml)",
    )
    return parser


async def _eval_main(argv: list[str], *, provider_factory: ProviderFactory | None) -> int:
    args = build_eval_parser().parse_args(argv)
    console = Console()
    tasks_dir = args.tasks or default_tasks_dir()
    try:
        tasks = load_tasks(tasks_dir)
    except ValueError as exc:
        console.print(f"[red]error:[/] {redact_secrets(str(exc))}")
        return 2
    if args.filter_text:
        tasks = [task for task in tasks if args.filter_text in task.id]
    if not tasks:
        console.print("[red]error:[/] no eval tasks matched")
        return 2
    try:
        settings = load_settings(
            model=args.model,
            base_url=args.base_url,
            provider=args.provider,
            config_path=args.config,
        )
        provider = (provider_factory or _default_provider)(settings)
    except ConfigError as exc:
        console.print(f"[red]error:[/] {redact_secrets(str(exc))}")
        return 2
    try:
        results = await run_eval(tasks, provider, timeout=args.timeout, prices=settings.pricing)
    finally:
        close_provider = getattr(provider, "aclose", None)
        if callable(close_provider):
            await close_provider()
    if args.save is not None:
        if not args.save.parent.is_dir():
            console.print(f"[red]error:[/] directory does not exist: {args.save.parent}")
            return 2
        try:
            atomic_write_text(args.save, results_to_json(results) + "\n")
        except OSError as exc:
            console.print(f"[red]error:[/] {redact_secrets(str(exc))}")
            return 2
    if args.compare is not None:
        try:
            baseline = load_results(args.compare)
        except ValueError as exc:
            console.print(f"[red]error:[/] {redact_secrets(str(exc))}")
            return 2
        if args.json:
            print(comparison_to_json(baseline, results))
        else:
            render_comparison(baseline, results, console)
    elif args.json:
        print(results_to_json(results))
    else:
        render_report(results, console)
    return 0 if all(result.passed for result in results) else 1


def _sessions_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="mini sessions", description="List saved sessions.")
    parser.add_argument("--prune", action="store_true", help="delete old session files")
    parser.add_argument(
        "--keep",
        type=int,
        default=None,
        help="number of newest sessions to keep when pruning (default: 20)",
    )
    args = parser.parse_args(argv)
    console = Console()
    if args.keep is not None and not args.prune:
        console.print("[red]error:[/] --keep requires --prune")
        return 2
    if args.prune:
        keep = args.keep if args.keep is not None else 20
        if keep < 1:
            console.print("[red]error:[/] --keep must be at least 1")
            return 2
        removed = prune_sessions(keep)
        console.print(f"deleted {len(removed)} old session(s)")
    available = session_paths()
    if not available:
        console.print("[dim]no sessions yet[/]")
        return 0
    for index, path in enumerate(available, start=1):
        console.print(f"{index}. {path}")
    return 0


def build_doctor_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini doctor",
        description="Check the local environment and configuration for mini-agent.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="path to config.toml (default: $MINI_HOME/config.toml)",
    )
    parser.add_argument("--cwd", type=Path, help="workspace directory to check")
    parser.add_argument("--json", action="store_true", help="print results as JSON")
    return parser


def _doctor_main(argv: list[str]) -> int:
    args = build_doctor_parser().parse_args(argv)
    workspace = (args.cwd or Path.cwd()).expanduser().resolve()
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info >= (3, 12):  # noqa: UP036 - doctor reports the interpreter it runs on
        add("python", "ok", f"{version} at {sys.executable}")
    else:
        add("python", "fail", f"python {version} is too old; need >= 3.12")

    settings: Settings | None = None
    try:
        settings = load_settings(workspace=workspace, config_path=args.config)
    except ConfigError as exc:
        add("config", "fail", redact_secrets(str(exc)))
    else:
        add(
            "config",
            "ok",
            f"workspace={settings.workspace} model={settings.model} provider={settings.provider}",
        )

    if settings is None:
        add("api_key", "warn", "configuration could not be loaded")
    elif settings.api_key:
        add("api_key", "ok", "API key is set")
    elif settings.base_url != (
        DEFAULT_ANTHROPIC_BASE_URL if settings.provider == "anthropic" else DEFAULT_BASE_URL
    ).rstrip("/"):
        add("api_key", "ok", "using a custom base URL without an API key")
    else:
        key_env = (
            "ANTHROPIC_API_KEY or MINI_API_KEY"
            if settings.provider == "anthropic"
            else "OPENAI_API_KEY or MINI_API_KEY"
        )
        add("api_key", "warn", f"missing API key: set {key_env}")

    if settings is None:
        add("sandbox", "warn", "configuration could not be loaded")
    elif settings.sandbox == "local":
        add("sandbox", "ok", "local shell (no container isolation)")
    elif docker_available():
        add("sandbox", "ok", f"docker image={settings.sandbox_image}")
    else:
        add("sandbox", "fail", "sandbox=docker but the docker executable was not found")

    if not workspace.exists():
        add("workspace", "fail", f"directory does not exist: {workspace}")
    elif not workspace.is_dir():
        add("workspace", "fail", f"not a directory: {workspace}")
    elif not os.access(workspace, os.W_OK):
        add("workspace", "fail", f"directory is not writable: {workspace}")
    else:
        add("workspace", "ok", str(workspace))

    if has_project_resources(workspace) and not TrustStore().is_trusted(workspace):
        add("trust", "warn", "project resources found but workspace is not trusted")
    else:
        add("trust", "ok", "no trust confirmation needed")

    home = mini_home()
    state_detail = (
        f"home={home} sessions={len(session_paths())} "
        f"audit={'present' if audit_log_path().exists() else 'absent'}"
    )
    if home.exists() or os.access(home.parent, os.W_OK):
        add("state", "ok", state_detail)
    else:
        add("state", "warn", f"state directory is not writable: {state_detail}")

    try:
        servers = discover_mcp_servers(workspace, config_path=args.config)
    except ConfigError as exc:
        add("mcp", "fail", redact_secrets(str(exc)))
    else:
        names = ", ".join(servers)
        detail = f"{len(servers)} server(s) configured" + (f": {names}" if names else "")
        add("mcp", "ok", detail)

    ok = all(check["status"] != "fail" for check in checks)
    if args.json:
        print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False))
    else:
        console = Console()
        styles = {"ok": "green", "warn": "yellow", "fail": "red"}
        for check in checks:
            style = styles[check["status"]]
            console.print(f"[{style}]{check['status']}[/] {check['name']}: {check['detail']}")
        if ok:
            console.print("[green]all checks passed[/]")
        else:
            console.print("[red]doctor found problems[/]")
    return 0 if ok else 1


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
        if args and args[0] == "doctor":
            return _doctor_main(args[1:])
        return asyncio.run(_amain(args, provider_factory=provider_factory))
    except KeyboardInterrupt:
        return 130
