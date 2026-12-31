"""Terminal rendering for agent events using rich."""

from __future__ import annotations

import json

from rich.console import Console
from rich.markup import escape

from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    AssistantMessageDone,
    CompactionFinished,
    CompactionStarted,
    ToolFinished,
    ToolStarted,
    TurnFinished,
)
from mini_agent.provider_events import TextDelta, ThinkingDelta


class Renderer:
    """Print streamed text and compact tool activity to a console."""

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()
        self._mid_line = False

    def render(self, event: AgentEvent) -> None:
        if isinstance(event, TextDelta):
            self.console.print(event.text, end="", markup=False, highlight=False, soft_wrap=True)
            self._mid_line = True
        elif isinstance(event, ThinkingDelta):
            self.console.print(
                event.text,
                end="",
                style="dim italic",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
            self._mid_line = True
        elif isinstance(event, ToolStarted):
            self._end_line()
            arguments = json.dumps(event.call.arguments, ensure_ascii=False)
            self.console.print(
                f"[bold cyan]-> {escape(event.call.name)}[/] {escape(arguments[:200])}"
            )
        elif isinstance(event, ToolFinished):
            summary = event.result.content.strip().splitlines()
            first_line = summary[0] if summary else ""
            mark = "x" if event.result.is_error else "ok"
            color = "red" if event.result.is_error else "green"
            self.console.print(
                f"[{color}]{mark} {escape(event.call.name)}[/] {escape(first_line[:160])}"
            )
        elif isinstance(event, AssistantMessageDone):
            self._end_line()
        elif isinstance(event, TurnFinished):
            if event.usage is not None:
                self._end_line()
                self.console.print(
                    f"[dim]tokens: in={event.usage.input_tokens} out={event.usage.output_tokens}[/]"
                )
        elif isinstance(event, CompactionStarted):
            self._end_line()
            self.console.print(f"[dim]compacting context (~{event.tokens_before} tokens)...[/]")
        elif isinstance(event, CompactionFinished):
            self.console.print(
                f"[dim]compacted context: {event.tokens_before} -> {event.tokens_after} tokens "
                f"({event.removed} messages summarized)[/]"
            )
        elif isinstance(event, AgentError):
            self._end_line()
            self.console.print(f"[red]error:[/] {escape(event.message)}")
        elif isinstance(event, AgentFinished):
            self._end_line()
            if event.stop_reason not in {"completed"}:
                self.console.print(f"[yellow]stopped: {event.stop_reason}[/]")

    def _end_line(self) -> None:
        if self._mid_line:
            self.console.print()
            self._mid_line = False
