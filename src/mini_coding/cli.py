"""Command-line frontend for mini-agent."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from pathlib import Path

from rich.console import Console

from mini_agent import __version__
from mini_agent.events import CompactionFinished, CompactionStarted
from mini_agent.provider import ModelProvider, ProviderError
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.retry import RetryPolicy
from mini_coding.config import DEFAULT_BASE_URL, ConfigError, Settings, load_settings
from mini_coding.context_window import CompactionError
from mini_coding.paths import latest_session_path, new_session_path
from mini_coding.render import Renderer
from mini_coding.session import CodingSession

ProviderFactory = Callable[[Settings], ModelProvider]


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
    parser.add_argument("--no-retry", action="store_true", help="disable provider retries")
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


async def _run_compact(session: CodingSession, renderer: Renderer) -> None:
    try:
        result = await session.compact()
    except (ProviderError, CompactionError) as exc:
        renderer.console.print(f"[red]error:[/] compaction failed: {exc}")
        return
    if result is None:
        renderer.console.print("[dim]nothing to compact[/]")
        return
    renderer.render(CompactionStarted(tokens_before=result.tokens_before))
    renderer.render(
        CompactionFinished(
            tokens_before=result.tokens_before,
            tokens_after=result.tokens_after,
            removed=result.removed,
        )
    )


async def _repl(session: CodingSession, renderer: Renderer) -> int:
    settings = session.settings
    location = str(session.storage.path) if session.storage is not None else "disabled"
    renderer.console.print(
        f"[dim]model={settings.model} workspace={settings.workspace} session={location}[/]"
    )
    while True:
        try:
            line = (await asyncio.to_thread(input, "you> ")).strip()
        except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
            renderer.console.print()
            return 0
        if not line:
            continue
        if line in {"exit", "quit", "/exit", "/quit"}:
            return 0
        if line == "/compact":
            await _run_compact(session, renderer)
            continue
        if line == "/usage":
            total = session.tracker.total
            renderer.console.print(
                f"[dim]usage: in={total.input_tokens} out={total.output_tokens} "
                f"total={total.total} turns={session.tracker.turns}[/]"
            )
            continue
        await _run_prompt(session, line, renderer)


async def _amain(
    argv: list[str] | None,
    *,
    provider_factory: ProviderFactory | None,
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
            retry_max_attempts=1 if args.no_retry else None,
        )
        factory = provider_factory or _default_provider
        provider = factory(settings)
        storage = _open_storage(args, settings)
    except (ConfigError, SessionError) as exc:
        console.print(f"[red]error:[/] {exc}")
        return 2

    renderer = Renderer(console)
    prompt = " ".join(args.prompt).strip()
    session = await CodingSession.create(
        settings, provider, storage=storage, interactive=not prompt
    )
    try:
        if prompt:
            await _run_prompt(session, prompt, renderer)
            return 0
        return await _repl(session, renderer)
    finally:
        await session.aclose()


def main(
    argv: list[str] | None = None,
    *,
    provider_factory: ProviderFactory | None = None,
) -> int:
    try:
        return asyncio.run(_amain(argv, provider_factory=provider_factory))
    except KeyboardInterrupt:
        return 130
