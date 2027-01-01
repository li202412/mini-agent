"""Context window management: estimate token usage and summarize older messages."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass

from mini_agent.cancel import CancelToken
from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolResultMessage,
    UserMessage,
)
from mini_agent.provider import ModelProvider
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.session.memory import (
    SUMMARY_HEADER,
    is_summary_message,
    preserved_request_from,
    summary_body,
    summary_message,
)
from mini_agent.usage import Usage
from mini_coding.config import Settings

SUMMARY_SYSTEM_PROMPT = """\
You compact a coding-agent conversation so the agent can keep working on the same task with \
less context. The current user request is preserved verbatim next to your summary, so do not \
restate it. If the transcript starts with a "## Previous summary" section, merge it with the \
newer events into one updated summary, keep the whole summary concise (under 200 words), and \
merge duplicate bullets. Write bullet points under these headings:
- Progress: completed steps, files created or changed, commands run and their outcomes
- Key facts: exact file paths, identifiers, values, formats and constraints that must not be lost
- Remaining work: every unfinished requirement as an explicit checklist
Keep exact identifiers, paths, commands, numbers and formatting rules verbatim instead of \
paraphrasing them. Drop details that are already superseded. Do not invent details and do not \
call tools. Output only the summary."""


class CompactionError(RuntimeError):
    """Raised when a summary cannot be produced."""


def estimate_tokens(text: str) -> int:
    """Rough token estimate: ASCII ~4 chars per token, other scripts ~1 token per char."""
    if not text:
        return 0
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    return math.ceil(ascii_chars / 4) + (len(text) - ascii_chars)


def estimate_message_tokens(message: Message) -> int:
    """Estimate the tokens one message occupies in the request payload."""
    overhead = 4
    if isinstance(message, UserMessage):
        return overhead + estimate_tokens(message.content)
    if isinstance(message, AssistantMessage):
        total = overhead + estimate_tokens(message.content)
        for call in message.tool_calls:
            arguments = json.dumps(call.arguments, ensure_ascii=False)
            total += 8 + estimate_tokens(call.name) + estimate_tokens(arguments)
        return total
    if isinstance(message, ToolResultMessage):
        return overhead + estimate_tokens(message.content)
    raise TypeError(f"unknown message type: {type(message)!r}")


def estimate_history_tokens(messages: Sequence[Message]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)


def estimate_context_tokens(
    messages: Sequence[Message],
    *,
    system_prompt: str = "",
    tools: Sequence[dict[str, object]] = (),
) -> int:
    """Estimate everything sent to the model in one request."""
    total = estimate_tokens(system_prompt) + estimate_history_tokens(messages)
    if tools:
        total += estimate_tokens(json.dumps(list(tools), ensure_ascii=False))
    return total


def _has_tool_calls(message: Message) -> bool:
    return isinstance(message, AssistantMessage) and bool(message.tool_calls)


def safe_split_index(messages: Sequence[Message], keep_tokens: int) -> int:
    """Return the index where the verbatim tail starts.

    Walks back from the newest message until ``keep_tokens`` is covered, then
    moves the split point earlier if it would separate a tool call from its
    results.
    """
    kept = 0
    split = len(messages)
    while split > 0 and kept < keep_tokens:
        split -= 1
        kept += estimate_message_tokens(messages[split])
    if split == 0 and len(messages) > 1 and estimate_message_tokens(messages[-1]) > keep_tokens:
        split = len(messages) - 1
    while split > 0 and _splits_tool_exchange(messages, split):
        split -= 1
    return split


def _splits_tool_exchange(messages: Sequence[Message], split: int) -> bool:
    """Whether cutting at ``split`` separates a tool call from its results."""
    if split < len(messages) and isinstance(messages[split], ToolResultMessage):
        return True
    return _has_tool_calls(messages[split - 1])


def _real_prefix_tokens(messages: Sequence[Message]) -> int:
    """Tokens of non-summary messages in a compaction prefix."""
    return sum(
        estimate_message_tokens(message) for message in messages if not is_summary_message(message)
    )


def plan_compaction(messages: Sequence[Message], keep_tokens: int) -> int | None:
    """Index where the verbatim tail starts, or ``None`` when nothing can be reclaimed.

    Rewriting a summary-only prefix costs a model call and cannot shrink the
    history, and folding a tiny exchange into a large summary is also a net
    loss. The greedy keep tail must therefore leave enough real messages in the
    prefix (at least an eighth of the keep budget, min 1 token); otherwise the
    split advances to the next safe boundary that folds
    more real content into the summary. If no such boundary exists,
    compaction would make no progress and ``None`` is returned.
    """
    split = safe_split_index(messages, keep_tokens)
    if split <= 0:
        return None
    min_reclaim = max(1, keep_tokens // 8)
    if _real_prefix_tokens(messages[:split]) >= min_reclaim:
        return split
    candidate = split
    while candidate + 1 < len(messages):
        candidate += 1
        if _splits_tool_exchange(messages, candidate):
            continue
        if _real_prefix_tokens(messages[:candidate]) >= min_reclaim:
            return candidate
    return None


@dataclass(frozen=True, slots=True)
class ContextAnchor:
    """Provider-reported context size anchored at one assistant message.

    ``input_tokens`` is the ``usage.input_tokens`` of the latest successful
    response; ``message_index`` is the index of the assistant message that
    response produced. The next request is that anchored size plus an estimate
    of the messages from that assistant message onward.
    """

    input_tokens: int
    message_index: int


def anchored_context_tokens(
    messages: Sequence[Message],
    anchor: ContextAnchor | None,
) -> int | None:
    """Anchored context size, or ``None`` when the anchor is unusable."""
    if anchor is None or anchor.input_tokens <= 0:
        return None
    if not 0 <= anchor.message_index < len(messages):
        return None
    return anchor.input_tokens + estimate_history_tokens(messages[anchor.message_index :])


def needs_compaction(
    messages: Sequence[Message],
    *,
    settings: Settings,
    system_prompt: str | None = None,
    tools: Sequence[dict[str, object]] = (),
    anchor: ContextAnchor | None = None,
) -> bool:
    """Whether the request is close enough to the context limit to compact.

    Provider-reported usage from the latest successful response is preferred
    over the character estimate; the estimate is used only when no valid
    anchor exists.
    """
    if not settings.compaction_enabled or len(messages) < 2:
        return False
    anchored = anchored_context_tokens(messages, anchor)
    if anchored is not None:
        return anchored >= settings.trigger_tokens
    prompt = settings.system_prompt if system_prompt is None else system_prompt
    total = estimate_context_tokens(messages, system_prompt=prompt, tools=tools)
    return total >= settings.trigger_tokens


@dataclass(frozen=True, slots=True)
class CompactionResult:
    """Outcome of one compaction pass."""

    messages: list[Message]
    summary: str
    removed: int
    kept_count: int
    tokens_before: int
    tokens_after: int
    usage: Usage | None = None
    preserved_request: str | None = None


def render_transcript(messages: Sequence[Message]) -> str:
    """Flatten messages into a plain-text transcript for the summarizer.

    Replaying raw assistant tool calls and tool results as chat turns makes the
    summarizer continue the conversation (or emit tool-call markup) instead of
    summarizing it, so the summary request carries a single user message.
    """
    blocks: list[str] = []
    for message in messages:
        if is_summary_message(message):
            body = summary_body(message)
            if body:
                blocks.append(f"## Previous summary\n{body}")
            continue
        if isinstance(message, UserMessage):
            blocks.append(f"## User\n{message.content}")
        elif isinstance(message, AssistantMessage):
            parts: list[str] = []
            if message.content.strip():
                parts.append(message.content.strip())
            for call in message.tool_calls:
                arguments = json.dumps(call.arguments, ensure_ascii=False)
                parts.append(f"[tool call: {call.name}({arguments})]")
            blocks.append("## Assistant\n" + "\n".join(parts))
        elif isinstance(message, ToolResultMessage):
            header = f"## Tool result ({message.name})"
            if message.is_error:
                header += " [error]"
            blocks.append(f"{header}\n{message.content}")
    return "\n\n".join(blocks)


def summary_request(messages: Sequence[Message]) -> list[Message]:
    """Build the single-message request sent to the summarizer."""
    transcript = render_transcript(messages)
    return [
        UserMessage(
            content=(
                "Summarize this conversation transcript for the agent that will continue "
                "the task. If it starts with a previous summary, merge it with the newer "
                "events and output only the updated summary."
                f"\n\n<transcript>\n{transcript}\n</transcript>"
            )
        )
    ]


async def _summarize(
    messages: Sequence[Message],
    *,
    provider: ModelProvider,
    cancel: CancelToken,
) -> tuple[str, Usage | None]:
    parts: list[str] = []
    usage: Usage | None = None
    async for event in provider.stream(
        summary_request(messages),
        system_prompt=SUMMARY_SYSTEM_PROMPT,
        tools=[],
        cancel=cancel,
    ):
        if isinstance(event, TextDelta):
            parts.append(event.text)
        elif isinstance(event, ProviderDone):
            usage = event.usage
            break
    summary = "".join(parts).strip()
    if not summary:
        raise CompactionError("model returned an empty summary")
    return summary, usage


async def summarize_messages(
    messages: Sequence[Message],
    *,
    provider: ModelProvider,
    cancel: CancelToken,
) -> str:
    """Ask the model for a compact summary of ``messages``."""
    summary, _ = await _summarize(messages, provider=provider, cancel=cancel)
    return summary


def pinned_request(messages: Sequence[Message]) -> str | None:
    """Latest real user request in ``messages``, else a previously pinned one.

    Compaction replaces the user request along with the older history, so the
    request is pinned verbatim next to the summary. When a later compaction has
    no fresh user message in its prefix (repeated compaction of one long task),
    the request pinned by the previous summary message is carried forward.
    """
    for message in reversed(messages):
        if not isinstance(message, UserMessage):
            continue
        if message.content.startswith(SUMMARY_HEADER):
            preserved = preserved_request_from(message)
            if preserved is not None:
                return preserved
            continue
        text = message.content.strip()
        if text:
            return text
    return None


async def compact_history(
    messages: Sequence[Message],
    *,
    provider: ModelProvider,
    settings: Settings,
    cancel: CancelToken,
    keep_tokens: int | None = None,
) -> CompactionResult | None:
    """Replace older messages with a model-written summary.

    The newest messages (covering ``keep_tokens``) stay verbatim. Returns
    ``None`` when nothing can be safely compacted, including when the only
    prefix candidate is a previous summary (no progress would be made).
    """
    budget = settings.keep_tokens if keep_tokens is None else keep_tokens
    split = plan_compaction(messages, budget)
    if split is None:
        return None
    older = list(messages[:split])
    recent = list(messages[split:])
    tokens_before = estimate_history_tokens(messages)
    preserved = pinned_request(older)
    summary, usage = await _summarize(older, provider=provider, cancel=cancel)
    compacted: list[Message] = [summary_message(summary, preserved), *recent]
    return CompactionResult(
        messages=compacted,
        summary=summary,
        removed=len(older),
        kept_count=len(recent),
        tokens_before=tokens_before,
        tokens_after=estimate_history_tokens(compacted),
        usage=usage,
        preserved_request=preserved,
    )
