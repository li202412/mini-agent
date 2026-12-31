from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_mini_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the real ~/.mini-agent (config, sessions, trust)."""
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "mini-home"))
