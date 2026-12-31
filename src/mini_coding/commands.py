"""Slash command registry for the interactive REPL."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from rich.console import RenderableType
from rich.text import Text
from rich.tree import Tree

from mini_agent.provider import ProviderError
from mini_agent.session import Entry, SessionError, children, path_to_entry
from mini_coding import paths
from mini_coding.context_window import CompactionError
from mini_coding.history import load_history
from mini_coding.resources import expand_prompt_template, skill_index_entries
from mini_coding.session import CodingSession


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Outcome of one slash command."""

    output: str | RenderableType | None = None
    should_exit: bool = False
    prompt: str | None = None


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


async def _history(session: CodingSession, args: str) -> CommandResult:
    limit = 20
    if args:
        try:
            limit = max(1, int(args))
        except ValueError:
            return CommandResult(output="usage: /history [count]")
    entries = load_history()
    if not entries:
        return CommandResult(output="[dim]no history yet[/]")
    selected = entries[-limit:]
    start = len(entries) - len(selected) + 1
    lines: list[str] = []
    for index, entry in enumerate(selected, start=start):
        preview = " ".join(entry.split())
        if len(preview) > 80:
            preview = preview[:77] + "..."
        lines.append(f"{index}. {preview}")
    return CommandResult(output="\n".join(lines))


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
    path = session.new()
    return CommandResult(output=f"[dim]new session: {path}[/]")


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
        session.resume(target)
    except SessionError as exc:
        return CommandResult(output=f"[red]error:[/] {exc}")
    return CommandResult(
        output=f"[dim]resumed {target} ({len(session.harness.messages)} messages)[/]"
    )


async def _tree(session: CodingSession, args: str) -> CommandResult:
    return CommandResult(output=_render_tree(session))


async def _fork(session: CodingSession, args: str) -> CommandResult:
    if session.storage is None:
        return CommandResult(output="[dim]session persistence is disabled[/]")
    if not args:
        return CommandResult(output="usage: /fork <entry-id>")
    entry_id = _resolve_entry(session.storage.entries, args)
    if entry_id is None:
        return CommandResult(output=f"[red]entry not found:[/] {args}")
    try:
        session.fork(entry_id)
    except (KeyError, SessionError) as exc:
        return CommandResult(output=f"[red]error:[/] {exc}")
    return CommandResult(
        output=f"[dim]forked to {entry_id} ({len(session.harness.messages)} messages)[/]"
    )


async def _label(session: CodingSession, args: str) -> CommandResult:
    if session.storage is None:
        return CommandResult(output="[dim]session persistence is disabled[/]")
    parts = args.split(maxsplit=1)
    if len(parts) != 2:
        return CommandResult(output="usage: /label <entry-id> <text>")
    entry_id = _resolve_entry(session.storage.entries, parts[0])
    if entry_id is None:
        return CommandResult(output=f"[red]entry not found:[/] {parts[0]}")
    try:
        session.label(entry_id, parts[1])
    except (KeyError, SessionError) as exc:
        return CommandResult(output=f"[red]error:[/] {exc}")
    return CommandResult(output=f"[dim]labeled {entry_id}: {parts[1]}[/]")


async def _skills(session: CodingSession, args: str) -> CommandResult:
    entries = skill_index_entries(session.skills, session.settings.workspace)
    if not entries:
        return CommandResult(output="[dim]no skills available[/]")
    lines = [f"- {entry}" for entry in entries]
    return CommandResult(output="skills:\n" + "\n".join(lines))


async def _mcp(session: CodingSession, args: str) -> CommandResult:
    if not session.mcp_clients:
        return CommandResult(output="[dim]no MCP servers connected[/]")
    lines: list[str] = []
    for client in session.mcp_clients:
        command = " ".join([client.config.command, *client.config.args]).strip()
        lines.append(f"- {client.config.name}: {command}")
    mcp_tools = [name for name in session.tools.names() if name.startswith("mcp__")]
    if mcp_tools:
        lines.append("tools: " + ", ".join(mcp_tools))
    return CommandResult(output="mcp:\n" + "\n".join(lines))


async def _prompt(session: CodingSession, args: str) -> CommandResult:
    parts = args.split(maxsplit=1)
    if not parts:
        names = ", ".join(template.name for template in session.prompts) or "(none)"
        return CommandResult(output=f"prompts: {names}")
    name = parts[0]
    template = next((item for item in session.prompts if item.name == name), None)
    if template is None:
        return CommandResult(output=f"[red]prompt template not found:[/] {name}")
    template_args = parts[1] if len(parts) > 1 else ""
    return CommandResult(prompt=expand_prompt_template(template.body, template_args))


async def _exit(session: CodingSession, args: str) -> CommandResult:
    return CommandResult(should_exit=True)


def _resolve_entry(entries: Sequence[Entry], token: str) -> str | None:
    if not token:
        return None
    for entry in entries:
        if entry.id == token:
            return entry.id
    matches = [entry.id for entry in entries if entry.id.startswith(token)]
    return matches[0] if len(matches) == 1 else None


def _describe_entry(entry: Entry) -> str:
    payload = entry.payload
    if entry.kind == "message":
        raw = payload.get("message")
        if not isinstance(raw, dict):
            return "message"
        role = str(raw.get("role", "message"))
        calls = raw.get("tool_calls")
        if isinstance(calls, list) and calls:
            names = ", ".join(
                str(call.get("name", "?")) for call in calls if isinstance(call, dict)
            )
            return f"{role}: {names}"
        content = raw.get("content")
        preview = " ".join(str(content).split())[:40] if isinstance(content, str) else ""
        return f"{role}: {preview}" if preview else f"{role}: (empty)"
    if entry.kind == "compaction":
        summary = str(payload.get("summary", ""))[:40]
        kept = payload.get("kept_count", 0)
        return f"compaction: {summary} (kept {kept})"
    if entry.kind == "label":
        return f"label: {payload.get('text', '')}"
    if entry.kind == "leaf":
        return "leaf"
    if entry.kind == "model_change":
        return f"model: {payload.get('model', '')}"
    return entry.kind


def _render_tree(session: CodingSession) -> str | Tree:
    if session.storage is None:
        return "session persistence is disabled"
    entries = session.storage.entries
    if not entries:
        return "(empty session)"
    labels = session.storage.labels()
    active_ids = {entry.id for entry in path_to_entry(entries, entries[-1].id)}
    leaf_id = entries[-1].id
    children_map = children(entries)
    root = Tree("session")
    visited: set[str] = set()

    def add(entry: Entry, parent_node: Tree) -> None:
        visited.add(entry.id)
        marker = "● " if entry.id == leaf_id else ""
        label = f"{marker}{entry.id} {_describe_entry(entry)}"
        if entry.id in labels:
            label += f" [{labels[entry.id]}]"
        node = Tree(
            Text(label),
            style="bold green" if entry.id in active_ids else "dim",
        )
        parent_node.add(node)
        for child in children_map.get(entry.id, []):
            if child.id not in visited:
                add(child, node)

    for root_entry in children_map.get(None, []):
        if root_entry.id not in visited:
            add(root_entry, root)
    for entry in entries:
        if entry.id not in visited:
            add(entry, root)
    return root


def _help_handler(registry: CommandRegistry) -> CommandHandler:
    async def handler(session: CodingSession, args: str) -> CommandResult:
        lines = ["Commands:", *registry.help_lines()]
        return CommandResult(output="\n".join(lines))

    return handler


def default_commands() -> CommandRegistry:
    """Build the registry of built-in slash commands."""
    registry = CommandRegistry()
    registry.register("/help", _help_handler(registry), help="show available commands")
    registry.register("/history", _history, help="show recent prompt history: /history [count]")
    registry.register("/usage", _usage, help="show token usage for this session")
    registry.register("/tools", _tools, help="list available tools")
    registry.register("/skills", _skills, help="list available skills")
    registry.register("/mcp", _mcp, help="list connected MCP servers and tools")
    registry.register("/prompt", _prompt, help="run a prompt template: /prompt <name> [args]")
    registry.register("/model", _model, help="show or switch the model: /model [name]")
    registry.register("/compact", _compact, help="summarize older messages to free context")
    registry.register("/tree", _tree, help="show the session entry tree")
    registry.register("/fork", _fork, help="switch to an earlier entry: /fork <entry-id>")
    registry.register("/label", _label, help="label an entry: /label <entry-id> <text>")
    registry.register("/new", _new, help="start a new session")
    registry.register("/sessions", _sessions, help="list saved sessions")
    registry.register("/resume", _resume, help="switch to a saved session: /resume <id|number>")
    registry.register("/exit", _exit, help="quit mini-agent")
    registry.register("/quit", _exit, help="alias for /exit")
    return registry
