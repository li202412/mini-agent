from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from mini_coding.cli import main
from mini_coding.trust import TrustStore


def _doctor_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code = main(["doctor", "--json", *args])
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, dict)
    return code, payload


def _checks(payload: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {check["name"]: check for check in payload["checks"]}


def test_doctor_all_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "config.toml"
    config.write_text('api_key = "test-key"\nmodel = "demo"\n', encoding="utf-8")

    code, payload = _doctor_json(capsys, "--cwd", str(workspace), "--config", str(config))

    assert code == 0
    assert payload["ok"] is True
    checks = _checks(payload)
    assert list(checks) == [
        "python",
        "config",
        "api_key",
        "sandbox",
        "workspace",
        "trust",
        "state",
        "mcp",
    ]
    assert all(check["status"] == "ok" for check in checks.values())
    assert "demo" in checks["config"]["detail"]
    assert "API key is set" in checks["api_key"]["detail"]
    assert checks["mcp"]["detail"].startswith("0 server")


def test_doctor_text_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    code = main(["doctor", "--cwd", str(workspace)])

    out = capsys.readouterr().out
    assert code == 0
    assert "ok python:" in out
    assert "warn api_key:" in out
    assert "all checks passed" in out


def test_doctor_invalid_config_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "bad.toml"
    config.write_text("unknown_key = 1\n", encoding="utf-8")

    code, payload = _doctor_json(capsys, "--cwd", str(workspace), "--config", str(config))

    assert code == 1
    assert payload["ok"] is False
    checks = _checks(payload)
    assert checks["config"]["status"] == "fail"
    assert "unknown key" in checks["config"]["detail"]
    assert checks["api_key"]["status"] == "warn"
    assert checks["mcp"]["status"] == "fail"


def test_doctor_warns_on_untrusted_project_resources(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("rules", encoding="utf-8")

    code, payload = _doctor_json(capsys, "--cwd", str(workspace))

    assert code == 0
    assert payload["ok"] is True
    assert _checks(payload)["trust"]["status"] == "warn"

    TrustStore().trust(workspace)
    code, payload = _doctor_json(capsys, "--cwd", str(workspace))
    assert _checks(payload)["trust"]["status"] == "ok"


def test_doctor_missing_workspace_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _doctor_json(capsys, "--cwd", str(tmp_path / "missing"))

    checks = _checks(payload)
    assert code == 1
    assert checks["workspace"]["status"] == "fail"
    assert "does not exist" in checks["workspace"]["detail"]


def test_doctor_workspace_not_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    code, payload = _doctor_json(capsys, "--cwd", str(file_path))

    checks = _checks(payload)
    assert code == 1
    assert checks["workspace"]["status"] == "fail"
    assert "not a directory" in checks["workspace"]["detail"]


def test_doctor_workspace_not_writable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    real_access = os.access
    monkeypatch.setattr(
        "mini_coding.cli.os.access",
        lambda path, mode: False if Path(path) == workspace else real_access(path, mode),
    )

    code, payload = _doctor_json(capsys, "--cwd", str(workspace))

    checks = _checks(payload)
    assert code == 1
    assert checks["workspace"]["status"] == "fail"
    assert "not writable" in checks["workspace"]["detail"]


def test_doctor_state_warns_when_home_unwritable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "missing-parent" / "home"
    monkeypatch.setenv("MINI_HOME", str(home))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    real_access = os.access
    monkeypatch.setattr(
        "mini_coding.cli.os.access",
        lambda path, mode: False if Path(path) == home.parent else real_access(path, mode),
    )

    code, payload = _doctor_json(capsys, "--cwd", str(workspace))

    checks = _checks(payload)
    assert code == 0
    assert checks["state"]["status"] == "warn"
    assert "not writable" in checks["state"]["detail"]


def test_doctor_reports_old_python(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr("mini_coding.cli.sys.version_info", (3, 11, 9))

    code, payload = _doctor_json(capsys, "--cwd", str(workspace))

    checks = _checks(payload)
    assert code == 1
    assert checks["python"]["status"] == "fail"
    assert "3.11.9" in checks["python"]["detail"]


def test_doctor_custom_base_url_without_key(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MINI_BASE_URL", "http://127.0.0.1:8080/v1")

    code, payload = _doctor_json(capsys, "--cwd", str(workspace))

    checks = _checks(payload)
    assert code == 0
    assert checks["api_key"]["status"] == "ok"
    assert "custom base URL" in checks["api_key"]["detail"]


def test_doctor_reports_mcp_servers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "config.toml"
    config.write_text(
        'api_key = "test-key"\n\n[mcp_servers.demo]\ncommand = "python"\n',
        encoding="utf-8",
    )

    code, payload = _doctor_json(capsys, "--cwd", str(workspace), "--config", str(config))

    checks = _checks(payload)
    assert code == 0
    assert checks["mcp"]["detail"] == "1 server(s) configured: demo"
