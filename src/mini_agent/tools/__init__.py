"""Tool protocol, registry, and the default coding toolset."""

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
class ToolResult:
    """Text result returned to the model."""

    content: str
    is_error: bool = False


class Tool(Protocol):
    name: str
    description: str
    parameters: dict[str, Any]

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult: ...


class ToolRegistry:
    """Name-addressed collection of tools."""

    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {tool.name: tool for tool in tools}

    def get(self, name: str) -> Tool | None:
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


def default_tools() -> ToolRegistry:
    """Build the built-in read / write / edit / bash toolset."""
    from mini_agent.tools.fs import EditTool, ReadTool, WriteTool
    from mini_agent.tools.shell import BashTool

    return ToolRegistry([ReadTool(), WriteTool(), EditTool(), BashTool()])
