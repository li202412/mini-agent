import json
from pathlib import Path

import pytest

from mini_agent.messages import ToolCall
from mini_ai.fake import FakeProvider
from mini_coding.config import Settings
from mini_coding.policy import AuditLog, CommandPolicy, summarize_arguments
from mini_coding.session import CodingSession


def test_command_policy_matches_bash_commands_by_regex() -> None:
    policy = CommandPolicy(deny_commands=(r"rm\s+-rf",), allow_commands=(r"^pytest\b",))

    assert not policy.is_empty
    assert CommandPolicy().is_empty
    assert policy.deny_match("bash", {"command": "rm -rf /tmp/x"}) == r"rm\s+-rf"
    assert policy.deny_match("bash", {"command": "pytest -q"}) is None
    assert policy.deny_match("read", {"path": "rm -rf"}) is None
    assert policy.deny_match("bash", {"command": 1}) is None
    assert policy.allow_match("bash", {"command": "pytest -q"}) == r"^pytest\b"
    assert policy.allow_match("bash", {"command": "python -m pytest"}) is None
    assert policy.allow_match("write", {"command": "pytest"}) is None


def test_audit_log_appends_jsonl_entries(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)
    call = ToolCall(id="c1", name="write", arguments={"path": "a.txt", "content": "x" * 300})

    audit.record(
        call,
        decision="allow",
        reason="user_approved",
        workspace=tmp_path,
        session_id="sess-1",
    )
    audit.record(
        ToolCall(id="c2", name="bash", arguments={"command": "ls"}),
        decision="deny",
        reason="policy_deny",
        detail="rm",
    )

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["tool"] == "write"
    assert first["call_id"] == "c1"
    assert first["session_id"] == "sess-1"
    assert first["decision"] == "allow"
    assert first["reason"] == "user_approved"
    assert first["workspace"] == str(tmp_path)
    assert first["arguments"]["path"] == "a.txt"
    assert first["arguments"]["content"] == "<300 chars>"
    second = json.loads(lines[1])
    assert second["tool"] == "bash"
    assert second["call_id"] == "c2"
    assert second["reason"] == "policy_deny"
    assert second["detail"] == "rm"
    assert "workspace" not in second
    assert "session_id" not in second


def test_summarize_arguments_serializes_non_strings() -> None:
    summary = summarize_arguments({"timeout_seconds": 5, "nested": {"a": [1, 2]}})

    assert summary == {"timeout_seconds": "5", "nested": '{"a": [1, 2]}'}


def test_summarize_arguments_redacts_secrets_and_elides_bodies() -> None:
    summary = summarize_arguments(
        {
            "content": "print('secret')",
            "old_string": "old",
            "new_string": "new",
            "command": "export API_KEY=secret123",
            "token": "sk-abcdefghijk",
            "header": "Authorization: Bearer abc.def",
        }
    )

    assert summary["content"] == "<15 chars>"
    assert summary["old_string"] == "<3 chars>"
    assert summary["new_string"] == "<3 chars>"
    assert summary["command"] == "export API_KEY=***"
    assert summary["token"] == "sk-***"
    assert summary["header"] == "Authorization: Bearer ***"


def test_audit_log_rotates_when_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mini_coding.policy.MAX_AUDIT_BYTES", 10)
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)

    for index in range(1, 6):
        audit.record(
            ToolCall(id=f"c{index}", name="bash", arguments={"command": f"cmd{index}"}),
            decision="allow",
            reason="auto",
        )

    assert json.loads((tmp_path / "audit.jsonl.1").read_text(encoding="utf-8"))["call_id"] == "c4"
    assert json.loads((tmp_path / "audit.jsonl.2").read_text(encoding="utf-8"))["call_id"] == "c3"
    assert json.loads((tmp_path / "audit.jsonl.3").read_text(encoding="utf-8"))["call_id"] == "c2"
    assert not (tmp_path / "audit.jsonl.4").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["call_id"] == "c5"


def test_audit_log_ignores_unwritable_path(tmp_path: Path) -> None:
    directory = tmp_path / "as-dir"
    directory.mkdir()
    audit = AuditLog(directory)

    audit.record(
        ToolCall(id="c1", name="bash", arguments={"command": "ls"}),
        decision="allow",
        reason="auto",
    )


async def test_session_enforces_policy_and_audits_in_auto_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    settings = Settings(
        api_key="test",
        workspace=workspace,
        approval_mode="auto",
        command_policy=CommandPolicy(deny_commands=(r"rm\s+-rf",)),
    )
    session = await CodingSession.create(settings, FakeProvider())
    hook = session.harness.config.before_tool_call
    assert hook is not None

    denied = await hook(ToolCall(id="c1", name="bash", arguments={"command": "rm -rf build"}))
    allowed = await hook(ToolCall(id="c2", name="read", arguments={"path": "a.txt"}))

    assert denied is not None
    assert "denied by policy" in denied
    assert allowed is None
    entries = [
        json.loads(line) for line in (home / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [(entry["tool"], entry["decision"], entry["reason"]) for entry in entries] == [
        ("bash", "deny", "policy_deny"),
        ("read", "allow", "auto"),
    ]
    assert [entry["call_id"] for entry in entries] == ["c1", "c2"]


async def test_session_audit_entries_include_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mini_agent.session import JsonlSessionStorage

    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("MINI_HOME", str(home))
    settings = Settings(api_key="test", workspace=workspace, approval_mode="auto")
    storage = JsonlSessionStorage.create(tmp_path / "sess.jsonl", metadata={"model": "test"})
    session = await CodingSession.create(settings, FakeProvider(), storage=storage)
    hook = session.harness.config.before_tool_call
    assert hook is not None

    await hook(ToolCall(id="c9", name="read", arguments={"path": "a.txt"}))

    entry = json.loads((home / "audit.jsonl").read_text(encoding="utf-8"))
    assert entry["call_id"] == "c9"
    assert entry["session_id"] == storage.metadata["id"]
