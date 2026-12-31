"""Stateful agent harness: history, queues, cancellation, and listeners."""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from mini_agent.cancel import CancelToken
from mini_agent.events import AgentEvent
from mini_agent.loop import BeforeToolCall, BeforeTurn, run_agent_loop
from mini_agent.messages import Message, UserMessage
from mini_agent.provider import ModelProvider
from mini_agent.tool_history import repair_tool_history
from mini_agent.tools import ToolRegistry

EventListener = Callable[[AgentEvent], None]


@dataclass(slots=True)
class AgentHarnessConfig:
    """Dependencies and limits for one :class:`AgentHarness`."""

    provider: ModelProvider
    system_prompt: str
    tools: ToolRegistry
    workspace: Path = field(default_factory=Path.cwd)
    max_turns: int = 12
    on_message: Callable[[Message], None] | None = None
    before_tool_call: BeforeToolCall | None = None
    parallel_tool_calls: bool = True
    cache_key: str | None = None
    before_turn: BeforeTurn | None = None
    wrap_up_final_turn: bool = True


class AgentHarness:
    """The stateful brain around :func:`run_agent_loop`.

    Owns the conversation history, steering/follow-up queues, the active
    cancellation token, and event listeners. A frontend drives one prompt by
    iterating over :meth:`prompt`.
    """

    def __init__(self, config: AgentHarnessConfig, *, messages: Sequence[Message] = ()) -> None:
        self.config = config
        self._messages: list[Message] = list(messages)
        self._listeners: list[EventListener] = []
        self._steering: deque[Message] = deque()
        self._follow_up: deque[Message] = deque()
        self._cancel: CancelToken | None = None
        self._running = False

    @property
    def messages(self) -> list[Message]:
        """The live conversation history owned by the harness."""
        return self._messages

    @property
    def is_running(self) -> bool:
        return self._running

    def replace_messages(self, messages: Sequence[Message]) -> None:
        self._messages[:] = messages

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        """Register an event listener and return a function that removes it."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def steer(self, content: str) -> None:
        """Queue a user message injected before the next model turn."""
        self._steering.append(UserMessage(content=content))

    def follow_up(self, content: str) -> None:
        """Queue a user message sent after the current run finishes naturally."""
        self._follow_up.append(UserMessage(content=content))

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.cancel()

    def repair(self) -> None:
        """Fix dangling tool calls in the history without touching storage."""
        repaired = repair_tool_history(self._messages)
        if repaired != self._messages:
            self._messages[:] = repaired

    def prompt(self, content: str) -> AsyncGenerator[AgentEvent, None]:
        if self._running:
            raise RuntimeError("agent harness is already running")
        return self._run_prompt(content)

    def continue_loop(self) -> AsyncGenerator[AgentEvent, None]:
        """Run the loop on the existing history without recording a new user message.

        Used to recover from failures (for example context overflow) after the
        history has been compacted in place.
        """
        if self._running:
            raise RuntimeError("agent harness is already running")
        return self._run_prompt(None)

    async def _run_prompt(self, content: str | None) -> AsyncGenerator[AgentEvent, None]:
        if self._running:
            raise RuntimeError("agent harness is already running")
        self._running = True
        cancel = CancelToken()
        self._cancel = cancel
        try:
            self.repair()
            if content is not None:
                self._record(UserMessage(content=content))
            async for event in run_agent_loop(
                provider=self.config.provider,
                messages=self._messages,
                system_prompt=self.config.system_prompt,
                tools=self.config.tools,
                workspace=self.config.workspace,
                max_turns=self.config.max_turns,
                cancel=cancel,
                get_steering_messages=self._drain_steering,
                get_follow_up_messages=self._drain_follow_up,
                on_message=self.config.on_message,
                before_tool_call=self.config.before_tool_call,
                parallel_tool_calls=self.config.parallel_tool_calls,
                cache_key=self.config.cache_key,
                before_turn=self.config.before_turn,
                wrap_up_final_turn=self.config.wrap_up_final_turn,
            ):
                for listener in list(self._listeners):
                    listener(event)
                yield event
        finally:
            self._running = False
            self._cancel = None
            self.repair()

    def _record(self, message: Message) -> None:
        self._messages.append(message)
        if self.config.on_message is not None:
            self.config.on_message(message)

    def _drain_steering(self) -> list[Message]:
        messages = list(self._steering)
        self._steering.clear()
        return messages

    def _drain_follow_up(self) -> list[Message]:
        messages = list(self._follow_up)
        self._follow_up.clear()
        return messages
