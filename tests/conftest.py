from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_mini_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the real ~/.minicoding (config, sessions, trust)."""
    monkeypatch.setenv("MINI_HOME", str(tmp_path / "mini-home"))
    # Keep rich output width deterministic across terminals and CI runners.
    monkeypatch.setenv("COLUMNS", "200")
    for key in (
        "MINI_PROVIDER",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "MINI_MAX_OUTPUT_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)
