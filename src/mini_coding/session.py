"""CodingSession: assembles the coding environment around an AgentHarness."""

from __future__ import annotations

from collections.abc import AsyncIterator

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    CompactionFinished,
    CompactionStarted,
    TurnFinished,
)
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.messages import Message
from mini_agent.provider import ModelProvider, ProviderError
from mini_agent.session import JsonlSessionStorage
from mini_agent.tool_history import repair_tool_history
from mini_agent.tools import ToolRegistry
from mini_agent.usage import Usage
from mini_coding.config import Settings
from mini_coding.context_window import (
    CompactionError,
    CompactionResult,
    compact_history,
    estimate_history_tokens,
    needs_compaction,
)
from mini_coding.tools import create_coding_tools


class UsageTracker:
    """Accumulates token usage and turn counts across one coding session."""

    def __init__(self) -> None:
        self.total = Usage()
        self.turns = 0

    def add(self, usage: Usage | None) -> None:
        if usage is not None:
            self.total = self.total + usage

    def record_turn(self, usage: Usage | None) -> None:
        self.turns += 1
        self.add(usage)


class CodingSession:
    """Owns one coding conversation: provider, tools, storage, and harness."""

    def __init__(
        self,
        *,
        settings: Settings,
        provider: ModelProvider,
        tools: ToolRegistry,
        storage: JsonlSessionStorage | None,
        harness: AgentHarness,
        interactive: bool,
    ) -> None:
        self.settings = settings
        self.provider = provider
        self.tools = tools
        self.storage = storage
        self.harness = harness
        self.interactive = interactive
        self.tracker = UsageTracker()

    @classmethod
    async def create(
        cls,
        settings: Settings,
        provider: ModelProvider,
        *,
        storage: JsonlSessionStorage | None = None,
        interactive: bool = False,
    ) -> CodingSession:
        """Assemble a session from settings, provider, and optional storage."""
        history: list[Message] = []
        if storage is not None:
            repaired = repair_tool_history(storage.messages)
            if repaired != storage.messages:
                storage.rewrite(repaired)
            history = list(storage.messages)
        tools = create_coding_tools()
        harness = AgentHarness(
            AgentHarnessConfig(
                provider=provider,
                system_prompt=settings.system_prompt,
                tools=tools,
                workspace=settings.workspace,
                max_turns=settings.max_turns,
                on_message=storage.append if storage is not None else None,
            ),
            messages=history,
        )
        return cls(
            settings=settings,
            provider=provider,
            tools=tools,
            storage=storage,
            harness=harness,
            interactive=interactive,
        )

    async def prompt(self, text: str) -> AsyncIterator[AgentEvent]:
        """Compact when needed, then stream one prompt through the harness."""
        compaction_usage: Usage | None = None
        if needs_compaction(
            self.harness.messages, settings=self.settings, tools=self.tools.schemas()
        ):
            yield CompactionStarted(tokens_before=estimate_history_tokens(self.harness.messages))
            try:
                compacted = await compact_history(
                    self.harness.messages,
                    provider=self.provider,
                    settings=self.settings,
                    cancel=CancelToken(),
                )
            except (ProviderError, CompactionError) as exc:
                yield AgentError(f"compaction failed: {exc}")
                compacted = None
            if compacted is not None:
                self._apply_compaction(compacted)
                compaction_usage = compacted.usage
                yield CompactionFinished(
                    tokens_before=compacted.tokens_before,
                    tokens_after=compacted.tokens_after,
                    removed=compacted.removed,
                )

        stream = self.harness.prompt(text)
        try:
            async for event in stream:
                if isinstance(event, TurnFinished):
                    usage = event.usage
                    if compaction_usage is not None:
                        usage = compaction_usage + usage if usage is not None else compaction_usage
                        compaction_usage = None
                    self.tracker.record_turn(usage)
                    yield TurnFinished(turn=event.turn, usage=usage)
                    continue
                yield event
        finally:
            await stream.aclose()
            self.repair()

    async def compact(self) -> CompactionResult | None:
        """Summarize older messages on demand; ``None`` when nothing to compact."""
        result = await compact_history(
            self.harness.messages,
            provider=self.provider,
            settings=self.settings,
            cancel=CancelToken(),
        )
        if result is None:
            return None
        self._apply_compaction(result)
        self.tracker.add(result.usage)
        return result

    def repair(self) -> None:
        """Repair dangling tool calls in the history and persist any change."""
        self.harness.repair()
        if self.storage is not None and self.storage.messages != self.harness.messages:
            self.storage.rewrite(self.harness.messages)

    async def aclose(self) -> None:
        """Release long-lived resources owned by the session."""

    def _apply_compaction(self, result: CompactionResult) -> None:
        self.harness.replace_messages(result.messages)
        if self.storage is not None:
            self.storage.rewrite(result.messages)
