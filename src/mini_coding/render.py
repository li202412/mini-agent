"""Terminal rendering for agent events using rich."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING

from rich.console import Console
from rich.markup import escape

from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    AssistantMessageDone,
    CompactionFinished,
    CompactionStarted,
    SubagentFinished,
    SubagentStarted,
    ToolFinished,
    ToolStarted,
    TurnFinished,
)
from mini_agent.messages import ResponseTiming
from mini_agent.provider_events import TextDelta, ThinkingDelta
from mini_agent.usage import Usage
from mini_ai.pricing import ModelPrice, cost_for_usage
from mini_ai.redact import redact_secrets

if TYPE_CHECKING:
    from mini_coding.approvals import ApprovalRequest


def _display_tool_name(name: str) -> str:
    """Shorten ``mcp__server__tool`` names for compact terminal output."""
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            return f"mcp:{parts[1]}:{parts[2]}"
    return name


def render_approval(console: Console, request: ApprovalRequest) -> None:
    """Show the tool being approved and a colored preview of its effect."""
    console.print(f"[bold yellow]approve[/] [bold]{escape(request.tool_name)}[/]")
    if request.preview:
        print_diff(console, request.preview)


def print_diff(console: Console, preview: str) -> None:
    """Print a unified diff or command preview with +/- coloring."""
    for line in preview.splitlines():
        style: str | None = None
        if line.startswith(("+++", "---")):
            style = "dim"
        elif line.startswith("@@"):
            style = "cyan"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        console.print(line, style=style, markup=False, highlight=False)


class Renderer:
    """Print streamed text and compact tool activity to a console."""

    def __init__(
        self,
        console: Console | None = None,
        *,
        model: str | None = None,
        prices: Mapping[str, ModelPrice] | None = None,
    ) -> None:
        self.console = console or Console()
        self.model = model
        self.prices = prices
        self._mid_line = False
        self._last_timing: ResponseTiming | None = None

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
                f"[bold cyan]-> {escape(_display_tool_name(event.call.name))}[/] "
                f"{escape(arguments[:200])}"
            )
        elif isinstance(event, ToolFinished):
            summary = event.result.content.strip().splitlines()
            first_line = summary[0] if summary else ""
            mark = "x" if event.result.is_error else "ok"
            color = "red" if event.result.is_error else "green"
            self.console.print(
                f"[{color}]{mark} {escape(_display_tool_name(event.call.name))}[/] "
                f"{escape(first_line[:160])}"
            )
        elif isinstance(event, AssistantMessageDone):
            self._last_timing = event.message.timing
            self._end_line()
        elif isinstance(event, TurnFinished):
            if event.usage is not None:
                self._end_line()
                self.console.print(f"[dim]{self._usage_line(event.usage)}[/]")
        elif isinstance(event, CompactionStarted):
            self._end_line()
            self.console.print(f"[dim]compacting context (~{event.tokens_before} tokens)...[/]")
        elif isinstance(event, CompactionFinished):
            self.console.print(
                f"[dim]compacted context: {event.tokens_before} -> {event.tokens_after} tokens "
                f"({event.removed} messages summarized)[/]"
            )
        elif isinstance(event, SubagentStarted):
            self._end_line()
            self.console.print(
                f"[bold magenta]subagent[/] [bold]{escape(event.agent)}[/] "
                f"{escape(event.task[:160])}"
            )
        elif isinstance(event, SubagentFinished):
            self._end_line()
            status = "done" if event.ok else "failed"
            color = "green" if event.ok else "red"
            preview = " ".join(event.summary.split())[:160]
            self.console.print(
                f"[{color}]subagent {escape(event.agent)} {status}[/] "
                f"({event.turns} turns) {escape(preview)}"
            )
        elif isinstance(event, AgentError):
            self._end_line()
            self.console.print(f"[red]error:[/] {escape(redact_secrets(event.message))}")
        elif isinstance(event, AgentFinished):
            self._end_line()
            if event.stop_reason not in {"completed"}:
                self.console.print(f"[yellow]stopped: {event.stop_reason}[/]")
            elif event.finish_reason == "length":
                self.console.print("[yellow]warning: response truncated (finish_reason=length)[/]")

    def _usage_line(self, usage: Usage) -> str:
        parts = [f"tokens: in={usage.input_tokens} out={usage.output_tokens}"]
        timing = self._last_timing
        if timing is not None:
            parts.append(f"ttft={timing.time_to_first_output_ms}ms")
            if timing.total_duration_ms > 0 and usage.output_tokens > 0:
                speed = usage.output_tokens / (timing.total_duration_ms / 1000)
                parts.append(f"speed={speed:.1f} tok/s")
        if self.model:
            cost = cost_for_usage(self.model, usage, self.prices)
            if cost is not None:
                parts.append(f"cost=${cost:.4f}")
        return "  ".join(parts)

    def _end_line(self) -> None:
        if self._mid_line:
            self.console.print()
            self._mid_line = False
