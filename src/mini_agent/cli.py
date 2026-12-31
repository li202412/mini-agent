"""Command-line entry point for mini-agent."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from pathlib import Path

from rich.console import Console

from mini_agent import __version__
from mini_agent.cancel import CancelToken
from mini_agent.compaction import CompactionError, compact_history
from mini_agent.config import (
    DEFAULT_BASE_URL,
    ConfigError,
    Settings,
    load_settings,
)
from mini_agent.events import CompactionFinished, CompactionStarted
from mini_agent.loop import repair_tool_history, run_turn
from mini_agent.messages import Message
from mini_agent.provider import OpenAICompatibleProvider, Provider, ProviderError
from mini_agent.render import Renderer
from mini_agent.session import (
    Session,
    SessionError,
    latest_session_path,
    new_session_path,
)
from mini_agent.tools import ToolRegistry, default_tools

ProviderFactory = Callable[[Settings], Provider]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini",
        description="A tiny coding agent written from scratch in Python.",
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
    parser.add_argument("--version", action="version", version=f"mini-agent {__version__}")
    return parser


def _default_provider(settings: Settings) -> Provider:
    if not settings.api_key and settings.base_url == DEFAULT_BASE_URL.rstrip("/"):
        raise ConfigError(
            "missing API key: set OPENAI_API_KEY or MINI_API_KEY, "
            "or pass --base-url for a local server"
        )
    return OpenAICompatibleProvider(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
    )


def _open_session(args: argparse.Namespace, settings: Settings) -> Session | None:
    if args.no_session:
        return None
    metadata = {"model": settings.model, "workspace": str(settings.workspace)}
    if args.session is not None:
        if args.session.exists():
            return Session.load(args.session)
        return Session.create(args.session, metadata=metadata)
    if args.continue_latest:
        latest = latest_session_path()
        if latest is not None:
            return Session.load(latest)
    return Session.create(new_session_path(), metadata=metadata)


def _run_once(
    prompt: str,
    *,
    history: list[Message],
    provider: Provider,
    tools: ToolRegistry,
    settings: Settings,
    session: Session | None,
    renderer: Renderer,
) -> None:
    cancel = CancelToken()

    async def drive() -> None:
        async for event in run_turn(
            prompt,
            history=history,
            provider=provider,
            tools=tools,
            settings=settings,
            cancel=cancel,
            on_message=session.append if session is not None else None,
        ):
            if isinstance(event, CompactionFinished) and session is not None:
                session.rewrite(history)
            renderer.render(event)

    try:
        asyncio.run(drive())
    except KeyboardInterrupt:
        repaired = repair_tool_history(history)
        history[:] = repaired
        if session is not None:
            session.rewrite(repaired)
        renderer.console.print("\n[yellow]cancelled[/]")


def _compact(
    history: list[Message],
    *,
    provider: Provider,
    settings: Settings,
    session: Session | None,
    renderer: Renderer,
) -> None:
    cancel = CancelToken()

    async def drive() -> None:
        result = await compact_history(history, provider=provider, settings=settings, cancel=cancel)
        if result is None:
            renderer.console.print("[dim]nothing to compact[/]")
            return
        history[:] = result.messages
        if session is not None:
            session.rewrite(history)
        renderer.render(CompactionStarted(tokens_before=result.tokens_before))
        renderer.render(
            CompactionFinished(
                tokens_before=result.tokens_before,
                tokens_after=result.tokens_after,
                removed=result.removed,
            )
        )

    try:
        asyncio.run(drive())
    except (ProviderError, CompactionError) as exc:
        renderer.console.print(f"[red]error:[/] compaction failed: {exc}")


def main(
    argv: list[str] | None = None,
    *,
    provider_factory: ProviderFactory | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    console = Console()
    try:
        settings = load_settings(
            model=args.model,
            base_url=args.base_url,
            workspace=args.cwd,
            max_turns=args.max_turns,
            context_limit=args.context_limit,
            compaction_enabled=not args.no_compact,
        )
        factory = provider_factory or _default_provider
        provider = factory(settings)
        session = _open_session(args, settings)
    except (ConfigError, SessionError) as exc:
        console.print(f"[red]error:[/] {exc}")
        return 2

    history = list(session.messages) if session is not None else []
    if session is not None:
        repaired = repair_tool_history(history)
        if repaired != history:
            history = repaired
            session.rewrite(history)

    tools = default_tools()
    renderer = Renderer(console)
    prompt = " ".join(args.prompt).strip()

    if prompt:
        _run_once(
            prompt,
            history=history,
            provider=provider,
            tools=tools,
            settings=settings,
            session=session,
            renderer=renderer,
        )
        return 0

    location = str(session.path) if session is not None else "disabled"
    console.print(
        f"[dim]model={settings.model} workspace={settings.workspace} session={location}[/]"
    )
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return 0
        if not line:
            continue
        if line in {"exit", "quit", "/exit", "/quit"}:
            return 0
        if line == "/compact":
            _compact(
                history,
                provider=provider,
                settings=settings,
                session=session,
                renderer=renderer,
            )
            continue
        _run_once(
            line,
            history=history,
            provider=provider,
            tools=tools,
            settings=settings,
            session=session,
            renderer=renderer,
        )
