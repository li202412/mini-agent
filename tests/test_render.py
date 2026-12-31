import io

from rich.console import Console

from mini_agent.events import AgentError, AgentFinished
from mini_coding.render import Renderer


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
