"""Tool protocol, registry, and invocation types for the agent kernel."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from mini_agent.cancel import CancelToken


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Host services handed to a tool invocation."""

    workspace: Path
    cancel: CancelToken


@dataclass(frozen=True, slots=True)
class AgentToolResult:
    """Text result returned to the model."""

    content: str
    is_error: bool = False


class AgentTool(Protocol):
    name: str
    description: str
    parameters: dict[str, Any]

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult: ...


class ToolRegistry:
    """Name-addressed collection of tools."""

    def __init__(self, tools: Iterable[AgentTool]) -> None:
        self._tools: dict[str, AgentTool] = {tool.name: tool for tool in tools}

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        """Return OpenAI-compatible function tool schemas."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]
