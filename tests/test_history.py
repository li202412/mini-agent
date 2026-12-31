from pathlib import Path

import pytest

from mini_coding import history as history_module
from mini_coding.history import ReplHistory, load_history


def test_load_history_returns_empty_when_missing(tmp_path: Path) -> None:
    assert load_history(tmp_path / "missing.jsonl") == []


def test_repl_history_persists_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    history = ReplHistory(path)

    history.add("first prompt")
    history.add("first prompt")
    history.add("  ")
    history.add("multi\nline")
    history.add("first prompt")

    reloaded = ReplHistory(path)
    assert reloaded.entries == ["first prompt", "multi\nline", "first prompt"]
    assert load_history(path) == reloaded.entries
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3


def test_repl_history_trims_to_limit(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    history = ReplHistory(path, limit=2)
    for text in ("one", "two", "three"):
        history.add(text)

    assert history.entries == ["two", "three"]
    assert load_history(path, limit=2) == ["two", "three"]


def test_repl_history_trims_to_byte_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_module, "MAX_HISTORY_BYTES", 60)
    path = tmp_path / "history.jsonl"
    history = ReplHistory(path)

    for text in ("a" * 30, "b" * 30, "c" * 30):
        history.add(text)

    assert history.entries == ["c" * 30]
    assert load_history(path) == ["c" * 30]


def test_load_history_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text('"ok"\nnot json\n123\n"also ok"\n', encoding="utf-8")

    assert load_history(path) == ["ok", "also ok"]


def test_sync_readline_loads_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeReadline:
        def __init__(self) -> None:
            self.cleared = False
            self.limit: int | None = None
            self.added: list[str] = []

        def clear_history(self) -> None:
            self.cleared = True

        def set_history_length(self, limit: int) -> None:
            self.limit = limit

        def add_history(self, entry: str) -> None:
            self.added.append(entry)

    fake = FakeReadline()
    monkeypatch.setattr(history_module, "readline", fake)
    path = tmp_path / "history.jsonl"
    path.write_text('"one"\n"two"\n', encoding="utf-8")

    ReplHistory(path).sync_readline()

    assert fake.cleared
    assert fake.limit == 500
    assert fake.added == ["one", "two"]


def test_sync_readline_is_noop_without_readline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_module, "readline", None)

    ReplHistory(tmp_path / "history.jsonl").sync_readline()
