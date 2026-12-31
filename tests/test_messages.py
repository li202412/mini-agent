from mini_agent.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
    message_from_dict,
    message_to_dict,
)
from mini_ai.openai_compatible import to_openai_messages


def test_message_round_trip() -> None:
    messages: list[Message] = [
        UserMessage(content="hello"),
        AssistantMessage(
            content="checking",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="contents", is_error=False),
    ]

    restored = [message_from_dict(message_to_dict(message)) for message in messages]

    assert restored == messages


def test_unknown_role_is_rejected() -> None:
    try:
        message_from_dict({"role": "system", "content": "x"})
    except ValueError as exc:
        assert "system" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_to_openai_messages_includes_system_and_tool_calls() -> None:
    history: list[Message] = [
        UserMessage(content="read a.txt"),
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a.txt"})],
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="data"),
    ]

    payload = to_openai_messages(history, "be helpful")

    assert payload[0] == {"role": "system", "content": "be helpful"}
    assert payload[1] == {"role": "user", "content": "read a.txt"}
    assistant = payload[2]
    assert assistant["role"] == "assistant"
    assert assistant["content"] is None
    assert assistant["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read", "arguments": '{"path": "a.txt"}'},
        }
    ]
    assert payload[3] == {"role": "tool", "tool_call_id": "c1", "content": "data"}
