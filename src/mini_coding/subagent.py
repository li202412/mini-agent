"""Sub-agent tool: run an isolated child harness and return its summary."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from mini_agent.events import (
    AgentFinished,
    AssistantMessageDone,
    SubagentFinished,
    SubagentStarted,
    TurnFinished,
)
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.loop import BeforeToolCall
from mini_agent.provider import ModelProvider
from mini_agent.session import JsonlSessionStorage
from mini_agent.tools import AgentTool, AgentToolResult, ToolContext, ToolRegistry
from mini_coding import paths
from mini_coding.config import Settings
from mini_coding.system_prompt import PromptResources, build_system_prompt, discover_agents_md
from mini_coding.tools import create_coding_tools
from mini_coding.trust import TrustStore

MAX_SUBAGENT_DEPTH = 2
SUBAGENT_MAX_TURNS = 8
GENERAL_TOOL_NAMES = ("read", "write", "edit", "bash", "glob", "grep")
EXPLORE_TOOL_NAMES = ("read", "glob", "grep")
AGENT_PROMPTS = {
    "explore": (
        "You are an explore sub-agent. Inspect the workspace with read-only tools and "
        "report concise, factual findings. Do not modify files."
    ),
    "general": (
        "You are a general sub-agent. Complete the assigned task with the available tools, "
        "then answer with a concise summary of what you found or changed."
    ),
}


class SubagentTool:
    """Delegate a focused task to a child agent with its own context window."""

    name = "agent"
    description = (
        "Delegate a focused task to an isolated sub-agent that has its own context. "
        "agent='explore' uses read-only tools; agent='general' can read, write, edit, "
        "and run commands. Returns the sub-agent's final summary."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "task": {"type": "string", "description": "What the sub-agent should do."},
            "agent": {
                "type": "string",
                "enum": ["explore", "general"],
                "description": "explore: read-only investigation; general: full tools (default).",
            },
        },
        "required": ["task"],
        "additionalProperties": False,
    }

    def __init__(
        self,
        *,
        provider: ModelProvider,
        settings: Settings,
        depth: int = 1,
        before_tool_call: BeforeToolCall | None = None,
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.depth = depth
        self.before_tool_call = before_tool_call

    async def run(self, arguments: dict[str, Any], ctx: ToolContext) -> AgentToolResult:
        task = arguments.get("task")
        if not isinstance(task, str) or not task.strip():
            return AgentToolResult("task must be a non-empty string", is_error=True)
        agent = arguments.get("agent", "general")
        if not isinstance(agent, str) or agent not in AGENT_PROMPTS:
            return AgentToolResult(
                f"unknown agent type: {agent!r} (expected explore or general)",
                is_error=True,
            )
        if ctx.cancel.cancelled:
            return AgentToolResult("Cancelled before execution.", is_error=True)

        if ctx.emit is not None:
            ctx.emit(SubagentStarted(agent=agent, task=task))

        harness = self._build_harness(agent, task)
        summary = ""
        turns = 0
        stop_reason = "completed"
        stream = harness.prompt(task)
        try:
            async for event in stream:
                if isinstance(event, AssistantMessageDone) and event.message.content:
                    summary = event.message.content
                elif isinstance(event, TurnFinished):
                    turns = event.turn
                elif isinstance(event, AgentFinished):
                    stop_reason = event.stop_reason
        finally:
            await stream.aclose()

        ok = stop_reason == "completed"
        text = summary.strip() or f"sub-agent stopped: {stop_reason}"
        if ctx.emit is not None:
            ctx.emit(SubagentFinished(agent=agent, ok=ok, summary=text, turns=turns))
        return AgentToolResult(content=text, is_error=not ok)

    def _build_harness(self, agent: str, task: str) -> AgentHarness:
        trusted = TrustStore().is_trusted(self.settings.workspace)
        agents_md = (
            discover_agents_md(self.settings.workspace, include_project=trusted)
            if self.settings.agents_md_enabled
            else ""
        )
        child_settings = replace(self.settings, system_prompt=AGENT_PROMPTS[agent])
        system_prompt = build_system_prompt(
            child_settings,
            PromptResources(agents_md=agents_md),
        )
        storage = JsonlSessionStorage.create(
            paths.new_subagent_session_path(),
            metadata={
                "agent": agent,
                "task": task[:200],
                "workspace": str(self.settings.workspace),
            },
        )
        return AgentHarness(
            AgentHarnessConfig(
                provider=self.provider,
                system_prompt=system_prompt,
                tools=self._child_tools(agent),
                workspace=self.settings.workspace,
                max_turns=SUBAGENT_MAX_TURNS,
                on_message=storage.append_message,
                before_tool_call=self.before_tool_call,
                parallel_tool_calls=self.settings.parallel_tool_calls,
            )
        )

    def _child_tools(self, agent: str) -> ToolRegistry:
        base = create_coding_tools(
            sandbox=self.settings.sandbox,
            sandbox_image=self.settings.sandbox_image,
        )
        names = EXPLORE_TOOL_NAMES if agent == "explore" else GENERAL_TOOL_NAMES
        tools: list[AgentTool] = [tool for name in names if (tool := base.get(name)) is not None]
        if agent == "general" and self.depth < MAX_SUBAGENT_DEPTH:
            tools.append(
                SubagentTool(
                    provider=self.provider,
                    settings=self.settings,
                    depth=self.depth + 1,
                    before_tool_call=self.before_tool_call,
                )
            )
        return ToolRegistry(tools)
