from pathlib import Path

import pytest

from mini_agent.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from mini_agent.session import JsonlSessionStorage, SessionError, active_path
from mini_coding import paths as paths_module
from mini_coding.paths import latest_session_path, new_session_path


def test_session_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "chat.jsonl"
    session = JsonlSessionStorage.create(path, metadata={"model": "fake"})
    session.append_message(UserMessage(content="hi"))
    session.append_message(AssistantMessage(content="hello"))
    session.append_message(
        AssistantMessage(
            content="",
            tool_calls=[ToolCall(id="c1", name="read", arguments={"path": "a"})],
        )
    )
    session.append_message(ToolResultMessage(tool_call_id="c1", name="read", content="data"))

    loaded = JsonlSessionStorage.load(path)

    assert loaded.metadata["model"] == "fake"
    assert loaded.messages() == session.messages()
    assert len(loaded.entries) == 4


def test_entries_are_chained_by_parent_id(tmp_path: Path) -> None:
    session = JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={})
    session.append_message(UserMessage(content="a"))
    session.append_message(AssistantMessage(content="b"))

    assert session.entries[0].parent_id is None
    assert session.entries[1].parent_id == session.entries[0].id
    assert [entry.id for entry in active_path(session.entries)] == [
        entry.id for entry in session.entries
    ]


def test_truncated_last_line_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "chat.jsonl"
    session = JsonlSessionStorage.create(path, metadata={})
    session.append_message(UserMessage(content="complete"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type":"entry","id":"x","kind":"message","payload":')

    loaded = JsonlSessionStorage.load(path)

    assert loaded.messages() == [UserMessage(content="complete")]


def test_corrupt_middle_record_raises(tmp_path: Path) -> None:
    path = tmp_path / "chat.jsonl"
    session = JsonlSessionStorage.create(path, metadata={})
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    session.append_message(UserMessage(content="later"))

    with pytest.raises(SessionError):
        JsonlSessionStorage.load(path)


def test_rewrite_replaces_file_contents(tmp_path: Path) -> None:
    path = tmp_path / "chat.jsonl"
    session = JsonlSessionStorage.create(path, metadata={"model": "fake"})
    session.append_message(UserMessage(content="old"))

    session.rewrite([UserMessage(content="new")])

    loaded = JsonlSessionStorage.load(path)
    assert loaded.messages() == [UserMessage(content="new")]
    assert loaded.metadata["model"] == "fake"
    assert not list(tmp_path.glob("*.tmp"))


def test_session_paths_use_sessions_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths_module, "sessions_dir", lambda: tmp_path)

    first = new_session_path()
    second = new_session_path()
    assert first != second

    JsonlSessionStorage.create(first, metadata={})
    JsonlSessionStorage.create(second, metadata={})
    assert latest_session_path() in {first, second}
