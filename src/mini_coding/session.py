"""CodingSession: assembles the coding environment around an AgentHarness."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from pathlib import Path

from rich.console import Console

from mini_agent.cancel import CancelToken
from mini_agent.events import (
    AgentError,
    AgentEvent,
    AgentFinished,
    CompactionFinished,
    CompactionStarted,
    TurnFinished,
)
from mini_agent.harness import AgentHarness, AgentHarnessConfig
from mini_agent.messages import AssistantMessage, Message
from mini_agent.provider import ModelProvider, ProviderError
from mini_agent.session import JsonlSessionStorage, SessionError
from mini_agent.tool_history import repair_tool_history
from mini_agent.tools import ToolRegistry
from mini_agent.usage import Usage
from mini_coding import paths
from mini_coding.approvals import Approver, make_approver, make_before_tool_call
from mini_coding.config import Settings
from mini_coding.context_window import (
    CompactionError,
    CompactionResult,
    ContextAnchor,
    compact_history,
    estimate_history_tokens,
    needs_compaction,
    plan_compaction,
)
from mini_coding.mcp import McpClient, close_mcp_clients, connect_mcp_tools
from mini_coding.policy import AuditLog
from mini_coding.resources import (
    PromptTemplate,
    Skill,
    discover_prompts,
    discover_skills,
    skill_index_entries,
)
from mini_coding.subagent import SubagentTool
from mini_coding.system_prompt import PromptResources, build_system_prompt, discover_agents_md
from mini_coding.tools import create_coding_tools
from mini_coding.trust import TrustStore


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


def _repair_storage(storage: JsonlSessionStorage) -> None:
    """Persist repairs for dangling tool calls found in stored messages."""
    stored = storage.messages()
    repaired = repair_tool_history(stored)
    if repaired == stored:
        return
    if len(repaired) > len(stored) and repaired[: len(stored)] == stored:
        for message in repaired[len(stored) :]:
            storage.append_message(message)
        return
    storage.rewrite(repaired)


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
        skills: Sequence[Skill] = (),
        prompts: Sequence[PromptTemplate] = (),
        mcp_clients: Sequence[McpClient] = (),
    ) -> None:
        self.settings = settings
        self.provider = provider
        self.tools = tools
        self.storage = storage
        self.harness = harness
        self.interactive = interactive
        self.tracker = UsageTracker()
        provider_model = getattr(provider, "model", None)
        self.model = provider_model if isinstance(provider_model, str) else settings.model
        self.skills = list(skills)
        self.prompts = list(prompts)
        self.mcp_clients = list(mcp_clients)
        self._anchor: ContextAnchor | None = None
        self._pending_compaction_usage: Usage | None = None
        self.harness.config.before_turn = self._before_turn

    @classmethod
    async def create(
        cls,
        settings: Settings,
        provider: ModelProvider,
        *,
        storage: JsonlSessionStorage | None = None,
        interactive: bool = False,
        approver: Approver | None = None,
        load_resources: bool = True,
        enable_mcp: bool = True,
    ) -> CodingSession:
        """Assemble a session from settings, provider, and optional storage."""
        history: list[Message] = []
        if storage is not None:
            _repair_storage(storage)
            history = storage.messages()
        if approver is None and settings.approval_mode != "auto":
            approver = make_approver(Console(), settings.approval_mode, interactive=interactive)
        audit = AuditLog() if settings.audit_log else None
        raw_session_id = storage.metadata.get("id") if storage is not None else None
        session_id = raw_session_id if isinstance(raw_session_id, str) else None
        before_tool_call = make_before_tool_call(
            approver,
            workspace=settings.workspace,
            policy=settings.command_policy,
            audit=audit,
            mode=settings.approval_mode,
            session_id=session_id,
        )
        tools = create_coding_tools(
            sandbox=settings.sandbox,
            sandbox_image=settings.sandbox_image,
        )
        tools.register(
            SubagentTool(
                provider=provider,
                settings=settings,
                before_tool_call=before_tool_call,
            )
        )
        trusted = (
            TrustStore().is_trusted(settings.workspace) if (load_resources or enable_mcp) else False
        )
        mcp_clients: list[McpClient] = []
        if enable_mcp:
            mcp_tools, mcp_clients = await connect_mcp_tools(
                settings.workspace, include_project=trusted
            )
            for mcp_tool in mcp_tools:
                tools.register(mcp_tool)
        if load_resources:
            agents_md = (
                discover_agents_md(settings.workspace, include_project=trusted)
                if settings.agents_md_enabled
                else ""
            )
            skills = discover_skills(settings.workspace, include_project=trusted)
            prompts = discover_prompts(settings.workspace, include_project=trusted)
        else:
            agents_md = ""
            skills = []
            prompts = []
        resources = PromptResources(
            agents_md=agents_md,
            skills=skill_index_entries(skills, settings.workspace),
        )
        harness = AgentHarness(
            AgentHarnessConfig(
                provider=provider,
                system_prompt=build_system_prompt(settings, resources),
                tools=tools,
                workspace=settings.workspace,
                max_turns=settings.max_turns,
                on_message=storage.append_message if storage is not None else None,
                before_tool_call=before_tool_call,
                parallel_tool_calls=settings.parallel_tool_calls,
                wrap_up_final_turn=settings.wrap_up_final_turn,
                cache_key=session_id,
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
            skills=skills,
            prompts=prompts,
            mcp_clients=mcp_clients,
        )

    def set_model(self, name: str) -> None:
        """Switch the model used for subsequent requests."""
        self.model = name
        if isinstance(getattr(self.provider, "model", None), str):
            self.provider.model = name  # type: ignore[attr-defined]
        if self.storage is not None:
            self.storage.append_entry("model_change", model=name)
        self._anchor = None

    def use_storage(self, storage: JsonlSessionStorage | None) -> None:
        """Switch the active session storage and replay its messages."""
        if storage is not None:
            _repair_storage(storage)
        self.storage = storage
        self.harness.config.on_message = storage.append_message if storage is not None else None
        raw_session_id = storage.metadata.get("id") if storage is not None else None
        self.harness.config.cache_key = raw_session_id if isinstance(raw_session_id, str) else None
        self.harness.replace_messages(storage.messages() if storage is not None else [])
        self.tracker = UsageTracker()
        self._anchor = None

    def new(self) -> Path:
        """Start a fresh session file and switch to it."""
        storage = JsonlSessionStorage.create(
            paths.new_session_path(),
            metadata={"model": self.model, "workspace": str(self.settings.workspace)},
        )
        self.use_storage(storage)
        return storage.path

    def resume(self, path: Path) -> None:
        """Load a saved session file and switch to it."""
        self.use_storage(JsonlSessionStorage.load(path))

    def fork(self, entry_id: str) -> None:
        """Move the active leaf to an earlier entry and replay its messages."""
        if self.storage is None:
            raise SessionError("session persistence is disabled")
        self.storage.fork(entry_id)
        self.harness.replace_messages(self.storage.messages())
        self._anchor = None

    def label(self, entry_id: str, text: str) -> None:
        """Attach a label to an entry without changing the conversation."""
        if self.storage is None:
            raise SessionError("session persistence is disabled")
        self.storage.label(entry_id, text)

    async def prompt(self, text: str) -> AsyncGenerator[AgentEvent, None]:
        """Compact when needed, then stream one prompt through the harness.

        A provider-reported context overflow triggers one forced compaction and
        retry on the same history instead of surfacing the error immediately.
        """
        compaction_usage: Usage | None = None
        if (
            needs_compaction(
                self.harness.messages,
                settings=self.settings,
                system_prompt=self.harness.config.system_prompt,
                tools=self.tools.schemas(),
                anchor=self._anchor,
            )
            and self._can_compact()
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

        allow_overflow_retry = True
        first_attempt = True
        while True:
            stream = self.harness.prompt(text) if first_attempt else self.harness.continue_loop()
            first_attempt = False
            overflowed = False
            try:
                async for event in stream:
                    if isinstance(event, TurnFinished):
                        usage = event.usage
                        if compaction_usage is not None:
                            usage = (
                                compaction_usage + usage if usage is not None else compaction_usage
                            )
                            compaction_usage = None
                        if self._pending_compaction_usage is not None:
                            pending = self._pending_compaction_usage
                            self._pending_compaction_usage = None
                            usage = pending + usage if usage is not None else pending
                        self.tracker.record_turn(usage)
                        self._update_anchor(event.usage)
                        yield TurnFinished(turn=event.turn, usage=usage)
                        continue
                    if (
                        allow_overflow_retry
                        and isinstance(event, AgentError)
                        and event.kind == "context_overflow"
                    ):
                        overflowed = True
                        continue
                    if overflowed and isinstance(event, AgentFinished):
                        continue
                    yield event
            finally:
                await stream.aclose()
                if self._pending_compaction_usage is not None:
                    self.tracker.add(self._pending_compaction_usage)
                    self._pending_compaction_usage = None
                self.repair()
            if not overflowed:
                return

            allow_overflow_retry = False
            if not self._can_compact():
                yield AgentError(
                    "context overflow: history could not be compacted further",
                    kind="context_overflow",
                )
                yield AgentFinished("error")
                return
            yield CompactionStarted(tokens_before=estimate_history_tokens(self.harness.messages))
            try:
                recovered = await compact_history(
                    self.harness.messages,
                    provider=self.provider,
                    settings=self.settings,
                    cancel=CancelToken(),
                )
            except (ProviderError, CompactionError) as exc:
                yield AgentError(
                    f"context overflow recovery failed: {exc}", kind="context_overflow"
                )
                yield AgentFinished("error")
                return
            if recovered is None:  # pragma: no cover - guarded by _can_compact
                yield AgentError(
                    "context overflow: history could not be compacted further",
                    kind="context_overflow",
                )
                yield AgentFinished("error")
                return
            self._apply_compaction(recovered)
            if recovered.usage is not None:
                self.tracker.add(recovered.usage)
            yield CompactionFinished(
                tokens_before=recovered.tokens_before,
                tokens_after=recovered.tokens_after,
                removed=recovered.removed,
            )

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
        if self.storage is None:
            return
        stored = self.storage.messages()
        if stored == self.harness.messages:
            return
        if (
            len(self.harness.messages) > len(stored)
            and self.harness.messages[: len(stored)] == stored
        ):
            for message in self.harness.messages[len(stored) :]:
                self.storage.append_message(message)
            return
        self.storage.rewrite(self.harness.messages)

    async def aclose(self) -> None:
        """Release long-lived resources owned by the session."""
        await close_mcp_clients(self.mcp_clients)
        self.mcp_clients.clear()
        close_provider = getattr(self.provider, "aclose", None)
        if callable(close_provider):
            await close_provider()

    def _can_compact(self) -> bool:
        """Whether a compaction pass would actually reclaim context."""
        return plan_compaction(self.harness.messages, self.settings.keep_tokens) is not None

    async def _before_turn(self, turn: int) -> AsyncIterator[AgentEvent]:
        """Compact between tool turns when the anchored context nears its limit.

        The first turn is covered by the pre-prompt compaction check in
        :meth:`prompt`; later turns are where long single-prompt tool loops
        would otherwise grow without bound.
        """
        if turn <= 1:
            return
        messages = self.harness.messages
        if (
            not needs_compaction(
                messages,
                settings=self.settings,
                system_prompt=self.harness.config.system_prompt,
                tools=self.tools.schemas(),
                anchor=self._anchor,
            )
            or not self._can_compact()
        ):
            return
        yield CompactionStarted(tokens_before=estimate_history_tokens(messages))
        try:
            compacted = await compact_history(
                messages,
                provider=self.provider,
                settings=self.settings,
                cancel=CancelToken(),
            )
        except (ProviderError, CompactionError) as exc:
            yield AgentError(f"compaction failed: {exc}")
            return
        if compacted is None:
            return
        self._apply_compaction(compacted)
        if compacted.usage is not None:
            self._pending_compaction_usage = (
                compacted.usage
                if self._pending_compaction_usage is None
                else self._pending_compaction_usage + compacted.usage
            )
        yield CompactionFinished(
            tokens_before=compacted.tokens_before,
            tokens_after=compacted.tokens_after,
            removed=compacted.removed,
        )

    def _update_anchor(self, usage: Usage | None) -> None:
        """Anchor context accounting to the latest successful provider response."""
        if usage is None or usage.input_tokens <= 0:
            return
        messages = self.harness.messages
        for index in range(len(messages) - 1, -1, -1):
            if isinstance(messages[index], AssistantMessage):
                self._anchor = ContextAnchor(input_tokens=usage.input_tokens, message_index=index)
                return

    def _apply_compaction(self, result: CompactionResult) -> None:
        self.harness.replace_messages(result.messages)
        self._anchor = None
        if self.storage is not None:
            self.storage.append_compaction(result)
