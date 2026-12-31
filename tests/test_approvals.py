import io
import json
from pathlib import Path

from rich.console import Console

from mini_agent.messages import ToolCall
from mini_coding.approvals import (
    ApprovalRequest,
    build_preview,
    classify,
    make_approver,
    make_before_tool_call,
)
from mini_coding.policy import AuditLog, CommandPolicy


def _console() -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    return Console(file=buffer, width=120), buffer


def test_classify_covers_all_modes() -> None:
    assert classify("read", "ask") == "allow"
    assert classify("glob", "ask") == "allow"
    assert classify("grep", "ask") == "allow"
    assert classify("write", "ask") == "ask"
    assert classify("bash", "ask") == "ask"
    assert classify("mcp__fs__read", "ask") == "ask"

    assert classify("write", "auto") == "allow"
    assert classify("bash", "auto") == "allow"

    assert classify("read", "readonly") == "allow"
    assert classify("write", "readonly") == "deny"
    assert classify("bash", "readonly") == "deny"
    assert classify("write", "ask", auto_allow={"write"}) == "allow"


def test_build_preview_for_write_edit_bash_and_mcp(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n", encoding="utf-8")

    write_preview = build_preview("write", {"path": "a.txt", "content": "new\n"}, tmp_path)
    assert write_preview is not None
    assert "--- a/a.txt" in write_preview
    assert "+++ b/a.txt" in write_preview
    assert "-old" in write_preview
    assert "+new" in write_preview

    edit_preview = build_preview(
        "edit",
        {"path": "a.txt", "old_string": "old", "new_string": "changed"},
        tmp_path,
    )
    assert edit_preview is not None
    assert "-old" in edit_preview
    assert "+changed" in edit_preview

    new_file = build_preview("write", {"path": "b.txt", "content": "fresh\n"}, tmp_path)
    assert new_file is not None
    assert "+fresh" in new_file

    assert build_preview("bash", {"command": "ls -la"}, tmp_path) == "$ ls -la"

    mcp_preview = build_preview("mcp__srv__echo", {"text": "hi"}, tmp_path)
    assert mcp_preview is not None
    assert '"text": "hi"' in mcp_preview

    assert build_preview("read", {"path": "a.txt"}, tmp_path) is None


def test_build_preview_truncates_long_diffs(tmp_path: Path) -> None:
    content = "\n".join(f"line {index}" for index in range(100))

    preview = build_preview("write", {"path": "big.txt", "content": content}, tmp_path)

    assert preview is not None
    lines = preview.splitlines()
    assert len(lines) == 61
    assert lines[-1].startswith("... [")
    assert "more lines]" in lines[-1]


async def test_make_approver_auto_mode_returns_none() -> None:
    console, _ = _console()

    assert make_approver(console, "auto") is None


async def test_make_approver_readonly_denies_writes_without_prompting() -> None:
    console, buffer = _console()
    approver = make_approver(console, "readonly")
    assert approver is not None

    assert await approver(ApprovalRequest(tool_name="read", arguments={})) is True
    assert await approver(ApprovalRequest(tool_name="write", arguments={})) is False
    assert buffer.getvalue() == ""


async def test_make_approver_ask_always_allows_tool_for_session() -> None:
    console, buffer = _console()
    answers = iter(["a", "n"])
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    approver = make_approver(console, "ask", input_fn=fake_input)
    assert approver is not None
    request = ApprovalRequest(tool_name="write", arguments={"path": "a.txt"}, preview="+hi")

    assert await approver(request) is True
    assert await approver(request) is True
    assert len(prompts) == 1
    assert "Allow? [y/N/a]" in prompts[0]
    assert "approve write" in buffer.getvalue()

    bash = ApprovalRequest(tool_name="bash", arguments={"command": "ls"}, preview="$ ls")
    assert await approver(bash) is False
    assert len(prompts) == 2
    assert "$ ls" in buffer.getvalue()


async def test_make_approver_ask_always_allows_only_same_bash_command() -> None:
    console, _ = _console()
    answers = iter(["a", "n"])
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    approver = make_approver(console, "ask", input_fn=fake_input)
    assert approver is not None
    same = ApprovalRequest(tool_name="bash", arguments={"command": "ls"}, preview="$ ls")
    other = ApprovalRequest(tool_name="bash", arguments={"command": "rm x"}, preview="$ rm x")

    assert await approver(same) is True
    assert await approver(same) is True
    assert await approver(other) is False
    assert len(prompts) == 2


async def test_make_approver_non_interactive_denies_with_hint() -> None:
    console, buffer = _console()
    approver = make_approver(console, "ask", interactive=False)
    assert approver is not None

    assert await approver(ApprovalRequest(tool_name="write", arguments={})) is False
    output = buffer.getvalue()
    assert "denied" in output
    assert "--yolo" in output

    assert await approver(ApprovalRequest(tool_name="read", arguments={})) is True


async def test_make_before_tool_call_converts_approver(tmp_path: Path) -> None:
    assert make_before_tool_call(None, workspace=tmp_path) is None

    async def approve_all(request: ApprovalRequest) -> bool:
        return True

    async def deny_all(request: ApprovalRequest) -> bool:
        return False

    call = ToolCall(id="c1", name="write", arguments={"path": "a.txt", "content": "x"})

    allow_hook = make_before_tool_call(approve_all, workspace=tmp_path)
    assert allow_hook is not None
    assert await allow_hook(call) is None

    deny_hook = make_before_tool_call(deny_all, workspace=tmp_path)
    assert deny_hook is not None
    assert await deny_hook(call) == "Tool call rejected: write"


async def test_before_tool_call_policy_denies_even_in_auto_mode(tmp_path: Path) -> None:
    policy = CommandPolicy(deny_commands=(r"rm\s+-rf",))
    hook = make_before_tool_call(None, workspace=tmp_path, policy=policy, mode="auto")
    assert hook is not None

    denied = await hook(ToolCall(id="c1", name="bash", arguments={"command": "rm -rf /"}))
    allowed = await hook(ToolCall(id="c2", name="bash", arguments={"command": "ls"}))

    assert denied is not None
    assert "denied by policy" in denied
    assert allowed is None


async def test_before_tool_call_policy_allowlist_bypasses_prompt_in_ask_mode(
    tmp_path: Path,
) -> None:
    requests: list[ApprovalRequest] = []

    async def approve(request: ApprovalRequest) -> bool:
        requests.append(request)
        return False

    policy = CommandPolicy(allow_commands=(r"^pytest\b",))
    hook = make_before_tool_call(approve, workspace=tmp_path, policy=policy, mode="ask")
    assert hook is not None

    allowed = await hook(ToolCall(id="c1", name="bash", arguments={"command": "pytest -q"}))
    assert allowed is None
    assert requests == []

    denied = await hook(ToolCall(id="c2", name="bash", arguments={"command": "ls"}))
    assert denied == "Tool call rejected: bash"
    assert len(requests) == 1


async def test_before_tool_call_policy_allowlist_does_not_override_readonly(
    tmp_path: Path,
) -> None:
    console, _ = _console()
    approver = make_approver(console, "readonly")
    policy = CommandPolicy(allow_commands=(r"^pytest\b",))
    hook = make_before_tool_call(approver, workspace=tmp_path, policy=policy, mode="readonly")
    assert hook is not None

    result = await hook(ToolCall(id="c1", name="bash", arguments={"command": "pytest -q"}))

    assert result == "Tool call rejected: bash"


async def test_before_tool_call_records_audit_decisions(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    console, _ = _console()
    approver = make_approver(console, "readonly")
    policy = CommandPolicy(deny_commands=(r"rm\s+-rf",), allow_commands=(r"^pytest\b",))
    hook = make_before_tool_call(
        approver,
        workspace=tmp_path,
        policy=policy,
        audit=audit,
        mode="readonly",
    )
    assert hook is not None

    await hook(ToolCall(id="1", name="bash", arguments={"command": "rm -rf x"}))
    await hook(ToolCall(id="2", name="read", arguments={"path": "a.txt"}))
    await hook(ToolCall(id="3", name="bash", arguments={"command": "ls"}))

    lines = audit.path.read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines]
    assert [(entry["decision"], entry["reason"]) for entry in entries] == [
        ("deny", "policy_deny"),
        ("allow", "readonly_tool"),
        ("deny", "readonly_mode"),
    ]


async def test_before_tool_call_with_only_audit_records_auto_allow(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    hook = make_before_tool_call(None, workspace=tmp_path, audit=audit, mode="auto")
    assert hook is not None

    assert await hook(ToolCall(id="c1", name="bash", arguments={"command": "ls"})) is None

    entry = json.loads(audit.path.read_text(encoding="utf-8"))
    assert entry["decision"] == "allow"
    assert entry["reason"] == "auto"
