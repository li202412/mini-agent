import io

from rich.console import Console

from mini_agent.events import (
    AgentError,
    AgentFinished,
    CompactionFinished,
    CompactionStarted,
    SubagentFinished,
    SubagentStarted,
    ToolFinished,
    ToolStarted,
)
from mini_agent.messages import ToolCall, ToolResultMessage
from mini_agent.provider_events import ThinkingDelta
from mini_coding.approvals import ApprovalRequest
from mini_coding.render import Renderer, print_diff, render_approval


def test_renderer_redacts_agent_error_and_warns_on_length() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))

    renderer.render(AgentError(message="failed api_key=secret123 sk-abcdefghijk Bearer abc.def"))
    renderer.render(AgentFinished("completed", finish_reason="length"))

    output = buffer.getvalue()
    assert "api_key=***" in output
    assert "sk-***" in output
    assert "Bearer ***" in output
    assert "secret123" not in output
    assert "truncated" in output


def test_renderer_handles_thinking_tools_and_compaction() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))
    call = ToolCall(id="c1", name="mcp__broken", arguments={"path": "a.txt"})

    renderer.render(ThinkingDelta("hmm"))
    renderer.render(
        ToolStarted(call=ToolCall(id="c2", name="mcp__srv__echo", arguments={"text": "hi"}))
    )
    renderer.render(
        ToolFinished(
            call=call,
            result=ToolResultMessage(
                tool_call_id="c1", name="mcp__broken", content="boom", is_error=True
            ),
        )
    )
    renderer.render(CompactionStarted(tokens_before=100))
    renderer.render(CompactionFinished(tokens_before=100, tokens_after=40, removed=2))
    renderer.render(AgentFinished("completed"))
    renderer.render(AgentFinished("max_turns"))

    output = buffer.getvalue()
    assert "hmm" in output
    assert "mcp:srv:echo" in output
    assert "x mcp__broken" in output
    assert "boom" in output
    assert "compacting context (~100 tokens)" in output
    assert "100 -> 40 tokens (2 messages summarized)" in output
    assert "stopped: max_turns" in output
    assert "truncated" not in output


def test_renderer_handles_subagent_events() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))

    renderer.render(SubagentStarted(agent="explorer", task="find files"))
    renderer.render(
        SubagentFinished(agent="explorer", ok=False, summary="could not\nfind files", turns=3)
    )

    output = buffer.getvalue()
    assert "subagent explorer" in output
    assert "failed" in output
    assert "(3 turns) could not find files" in output


def test_render_approval_and_diff_styles() -> None:
    buffer = io.StringIO()
    console = Console(file=buffer, width=200)

    render_approval(console, ApprovalRequest(tool_name="write", arguments={}, preview=None))
    print_diff(console, "--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n context")
    render_approval(console, ApprovalRequest(tool_name="write", arguments={}, preview="+added"))

    output = buffer.getvalue()
    assert "approve write" in output
    assert "-old" in output
    assert "+new" in output
    assert "context" in output
