import json
from pathlib import Path

import pytest

from mini_agent.messages import AssistantMessage, UserMessage
from mini_agent.session import (
    SESSION_VERSION,
    JsonlSessionStorage,
    SessionError,
    active_path,
    children,
    path_to_entry,
)


def _storage(tmp_path: Path) -> JsonlSessionStorage:
    return JsonlSessionStorage.create(tmp_path / "chat.jsonl", metadata={"model": "fake"})


def test_fork_switches_active_path_and_replays_branch(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    first = storage.append_entry("message", message={"role": "user", "content": "one"})
    second = storage.append_entry("message", message={"role": "assistant", "content": "answer"})
    storage.append_entry("message", message={"role": "user", "content": "two"})
    assert storage.messages() == [
        UserMessage(content="one"),
        AssistantMessage(content="answer"),
        UserMessage(content="two"),
    ]

    leaf = storage.fork(first.id)
    assert leaf.kind == "leaf"
    assert leaf.parent_id == first.id
    assert storage.messages() == [UserMessage(content="one")]

    storage.append_message(AssistantMessage(content="other"))
    assert storage.messages() == [UserMessage(content="one"), AssistantMessage(content="other")]

    # The abandoned branch stays on disk and can be forked back to.
    storage.fork(second.id)
    assert storage.messages() == [UserMessage(content="one"), AssistantMessage(content="answer")]

    with pytest.raises(KeyError):
        storage.fork("missing")


def test_label_and_model_change_do_not_change_messages(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    first = storage.append_entry("message", message={"role": "user", "content": "hi"})
    storage.label(first.id, "start")
    storage.append_entry("model_change", model="gpt-x")
    storage.append_message(AssistantMessage(content="hello"))
    storage.label(first.id, "start-2")

    assert storage.messages() == [UserMessage(content="hi"), AssistantMessage(content="hello")]
    assert storage.labels() == {first.id: "start-2"}

    with pytest.raises(KeyError):
        storage.label("missing", "x")


def test_compaction_entry_replays_summary_plus_recent(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.append_message(UserMessage(content="a"))
    storage.append_message(AssistantMessage(content="b"))
    storage.append_message(UserMessage(content="c"))
    storage.append_entry(
        "compaction",
        summary="older stuff",
        kept_count=2,
        removed=1,
        tokens_before=100,
        tokens_after=40,
    )
    storage.append_message(AssistantMessage(content="d"))

    messages = storage.messages()
    assert isinstance(messages[0], UserMessage)
    assert "older stuff" in messages[0].content
    assert messages[1:] == [
        AssistantMessage(content="b"),
        UserMessage(content="c"),
        AssistantMessage(content="d"),
    ]


def test_compaction_with_zero_kept_count_keeps_only_summary(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.append_message(UserMessage(content="a"))
    storage.append_entry(
        "compaction",
        summary="all gone",
        kept_count=0,
        removed=1,
        tokens_before=10,
        tokens_after=5,
    )

    messages = storage.messages()

    assert len(messages) == 1
    assert isinstance(messages[0], UserMessage)
    assert "all gone" in messages[0].content


def test_multiple_compactions_replay_sequentially(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.append_message(UserMessage(content="u1"))
    storage.append_message(AssistantMessage(content="a1"))
    storage.append_message(UserMessage(content="u2"))
    storage.append_entry(
        "compaction",
        summary="sum1",
        kept_count=1,
        removed=2,
        tokens_before=90,
        tokens_after=50,
    )
    storage.append_message(AssistantMessage(content="a2"))
    storage.append_entry(
        "compaction",
        summary="sum2",
        kept_count=1,
        removed=2,
        tokens_before=80,
        tokens_after=30,
    )

    messages = storage.messages()

    assert len(messages) == 2
    assert isinstance(messages[0], UserMessage)
    assert "sum2" in messages[0].content
    assert messages[1] == AssistantMessage(content="a2")


def test_v1_session_is_migrated_to_v2(tmp_path: Path) -> None:
    path = tmp_path / "old.jsonl"
    header = {
        "type": "meta",
        "version": 1,
        "id": "legacy",
        "created_at": "2026-01-01T00:00:00+00:00",
        "model": "fake",
    }
    records = [
        {"type": "message", "message": {"role": "user", "content": "hi"}},
        {"type": "message", "message": {"role": "assistant", "content": "hello", "tool_calls": []}},
    ]
    path.write_text(
        "\n".join(json.dumps(record) for record in [header, *records]) + "\n",
        encoding="utf-8",
    )

    storage = JsonlSessionStorage.load(path)

    assert storage.metadata["version"] == SESSION_VERSION
    assert storage.metadata["model"] == "fake"
    assert storage.messages() == [UserMessage(content="hi"), AssistantMessage(content="hello")]
    assert len(storage.entries) == 2
    assert storage.entries[0].parent_id is None
    assert storage.entries[1].parent_id == storage.entries[0].id

    rewritten = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rewritten[0]["version"] == SESSION_VERSION
    assert rewritten[0]["type"] == "meta"
    assert [record["type"] for record in rewritten[1:]] == ["entry", "entry"]
    assert not list(tmp_path.glob("*.tmp"))


def test_v1_truncated_tail_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "old.jsonl"
    header = {"type": "meta", "version": 1, "id": "legacy", "created_at": "t"}
    lines = [
        json.dumps(header),
        json.dumps({"type": "message", "message": {"role": "user", "content": "complete"}}),
        '{"type":"message","message":{"role":"assis',
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    storage = JsonlSessionStorage.load(path)

    assert storage.messages() == [UserMessage(content="complete")]
    assert storage.metadata["version"] == SESSION_VERSION


def test_unknown_session_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "future.jsonl"
    path.write_text(
        json.dumps({"type": "meta", "version": 99, "id": "x"}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(SessionError):
        JsonlSessionStorage.load(path)


def test_tree_helpers(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    first = storage.append_entry("message", message={"role": "user", "content": "one"})
    second = storage.append_entry("message", message={"role": "assistant", "content": "two"})
    leaf = storage.fork(first.id)
    third = storage.append_entry("message", message={"role": "user", "content": "three"})

    chain = path_to_entry(storage.entries, third.id)
    assert [entry.id for entry in chain] == [first.id, leaf.id, third.id]
    assert [entry.id for entry in active_path(storage.entries)] == [entry.id for entry in chain]

    grouped = children(storage.entries)
    assert [entry.id for entry in grouped[first.id]] == [second.id, leaf.id]
    assert grouped[None] == [first]

    with pytest.raises(KeyError):
        path_to_entry(storage.entries, "missing")
