"""Slash command registry for the interactive REPL."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from mini_agent.provider import ProviderError
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_coding import paths
from mini_coding.context_window import CompactionError
from mini_coding.session import CodingSession


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Outcome of one slash command."""

    output: str | None = None
    should_exit: bool = False


CommandHandler = Callable[[CodingSession, str], Awaitable[CommandResult]]


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    help: str
    handler: CommandHandler


class CommandRegistry:
    """Maps ``/name`` to handlers that operate on a :class:`CodingSession`."""

    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def register(self, name: str, handler: CommandHandler, *, help: str) -> None:
        self._commands[name] = Command(name=name, help=help, handler=handler)

    def get(self, name: str) -> Command | None:
        return self._commands.get(name)

    def names(self) -> list[str]:
        return list(self._commands)

    async def dispatch(self, session: CodingSession, line: str) -> CommandResult | None:
        """Run a slash command; return ``None`` when ``line`` is not a command."""
        if not line.startswith("/"):
            return None
        name, _, args = line.partition(" ")
        command = self._commands.get(name)
        if command is None:
            return CommandResult(output=f"[red]unknown command:[/] {name} (try /help)")
        return await command.handler(session, args.strip())

    def help_lines(self) -> list[str]:
        return [f"{command.name:<10} {command.help}" for command in self._commands.values()]


async def _usage(session: CodingSession, args: str) -> CommandResult:
    total = session.tracker.total
    return CommandResult(
        output=(
            f"usage: in={total.input_tokens} out={total.output_tokens} "
            f"total={total.total} turns={session.tracker.turns}"
        )
    )


async def _tools(session: CodingSession, args: str) -> CommandResult:
    return CommandResult(output=f"tools: {', '.join(session.tools.names())}")


async def _model(session: CodingSession, args: str) -> CommandResult:
    if not args:
        return CommandResult(output=f"model: {session.model}")
    session.set_model(args)
    return CommandResult(output=f"model set to {args}")


async def _compact(session: CodingSession, args: str) -> CommandResult:
    try:
        result = await session.compact()
    except (ProviderError, CompactionError) as exc:
        return CommandResult(output=f"[red]error:[/] compaction failed: {exc}")
    if result is None:
        return CommandResult(output="[dim]nothing to compact[/]")
    return CommandResult(
        output=(
            f"[dim]compacting context (~{result.tokens_before} tokens)...[/]\n"
            f"[dim]compacted context: {result.tokens_before} -> {result.tokens_after} tokens "
            f"({result.removed} messages summarized)[/]"
        )
    )


async def _new(session: CodingSession, args: str) -> CommandResult:
    storage = JsonlSessionStorage.create(
        paths.new_session_path(),
        metadata={"model": session.model, "workspace": str(session.settings.workspace)},
    )
    session.use_storage(storage)
    return CommandResult(output=f"[dim]new session: {storage.path}[/]")


async def _sessions(session: CodingSession, args: str) -> CommandResult:
    available = paths.session_paths()
    if not available:
        return CommandResult(output="[dim]no sessions yet[/]")
    lines: list[str] = []
    for index, path in enumerate(available, start=1):
        marker = " *" if session.storage is not None and session.storage.path == path else ""
        lines.append(f"{index}. {path}{marker}")
    return CommandResult(output="\n".join(lines))


async def _resume(session: CodingSession, args: str) -> CommandResult:
    if not args:
        return CommandResult(output="usage: /resume <id|number>")
    available = paths.session_paths()
    if not available:
        return CommandResult(output="[dim]no sessions yet[/]")
    target: Path | None = None
    if args.isdigit():
        index = int(args)
        if 1 <= index <= len(available):
            target = available[index - 1]
    if target is None:
        for path in available:
            if path.name.startswith(args) or path.stem.startswith(args):
                target = path
                break
    if target is None:
        return CommandResult(output=f"[red]session not found:[/] {args}")
    try:
        storage = JsonlSessionStorage.load(target)
    except SessionError as exc:
        return CommandResult(output=f"[red]error:[/] {exc}")
    session.use_storage(storage)
    return CommandResult(
        output=f"[dim]resumed {storage.path} ({len(storage.messages)} messages)[/]"
    )


async def _exit(session: CodingSession, args: str) -> CommandResult:
    return CommandResult(should_exit=True)


def _help_handler(registry: CommandRegistry) -> CommandHandler:
    async def handler(session: CodingSession, args: str) -> CommandResult:
        lines = ["Commands:", *registry.help_lines()]
        return CommandResult(output="\n".join(lines))

    return handler


def default_commands() -> CommandRegistry:
    """Build the registry of built-in slash commands."""
    registry = CommandRegistry()
    registry.register("/help", _help_handler(registry), help="show available commands")
    registry.register("/usage", _usage, help="show token usage for this session")
    registry.register("/tools", _tools, help="list available tools")
    registry.register("/model", _model, help="show or switch the model: /model [name]")
    registry.register("/compact", _compact, help="summarize older messages to free context")
    registry.register("/new", _new, help="start a new session")
    registry.register("/sessions", _sessions, help="list saved sessions")
    registry.register("/resume", _resume, help="switch to a saved session: /resume <id|number>")
    registry.register("/exit", _exit, help="quit mini-agent")
    registry.register("/quit", _exit, help="alias for /exit")
    return registry
