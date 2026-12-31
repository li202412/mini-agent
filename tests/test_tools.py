import sys
from pathlib import Path

from mini_agent.cancel import CancelToken
from mini_agent.tools import ToolContext
from mini_coding.tools import (
    BashTool,
    EditTool,
    ReadTool,
    WriteTool,
    create_coding_tools,
)


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, cancel=CancelToken())


def test_coding_tools_expose_expected_names() -> None:
    assert create_coding_tools().names() == ["read", "write", "edit", "bash"]


async def test_write_and_read_round_trip(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    write = await WriteTool().run({"path": "nested/hello.txt", "content": "a\nb\nc\n"}, ctx)
    assert not write.is_error

    read = await ReadTool().run({"path": "nested/hello.txt", "start_line": 2, "end_line": 3}, ctx)
    assert read.content == "b\nc"


async def test_read_rejects_path_outside_workspace(tmp_path: Path) -> None:
    result = await ReadTool().run({"path": "../secret.txt"}, _ctx(tmp_path))
    assert result.is_error
    assert "escapes" in result.content


async def test_read_truncates_long_files(tmp_path: Path) -> None:
    (tmp_path / "long.txt").write_text("\n".join(str(i) for i in range(500)), encoding="utf-8")
    result = await ReadTool().run({"path": "long.txt"}, _ctx(tmp_path))
    assert "output truncated" in result.content


async def test_edit_requires_unique_match_unless_replace_all(tmp_path: Path) -> None:
    path = tmp_path / "code.py"
    path.write_text("x = 1\nx = 1\n", encoding="utf-8")
    ctx = _ctx(tmp_path)

    ambiguous = await EditTool().run(
        {"path": "code.py", "old_string": "x = 1", "new_string": "x = 2"}, ctx
    )
    assert ambiguous.is_error
    assert "matched 2 times" in ambiguous.content

    missing = await EditTool().run(
        {"path": "code.py", "old_string": "y = 1", "new_string": "y = 2"}, ctx
    )
    assert missing.is_error
    assert "not found" in missing.content

    replaced = await EditTool().run(
        {"path": "code.py", "old_string": "x = 1", "new_string": "x = 2", "replace_all": True},
        ctx,
    )
    assert not replaced.is_error
    assert path.read_text(encoding="utf-8") == "x = 2\nx = 2\n"


async def test_bash_runs_command_and_reports_exit_code(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ok = await BashTool().run({"command": "echo hello"}, ctx)
    assert not ok.is_error
    assert "hello" in ok.content

    failing_command = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    failed = await BashTool().run({"command": failing_command}, ctx)
    assert failed.is_error
    assert "[exit code 3]" in failed.content


async def test_bash_respects_timeout(tmp_path: Path) -> None:
    command = f'"{sys.executable}" -c "import time; time.sleep(5)"'
    result = await BashTool().run({"command": command, "timeout_seconds": 1}, _ctx(tmp_path))
    assert result.is_error
    assert "timed out" in result.content


async def test_bash_returns_early_when_already_cancelled(tmp_path: Path) -> None:
    cancel = CancelToken()
    cancel.cancel()
    result = await BashTool().run(
        {"command": "echo never"}, ToolContext(workspace=tmp_path, cancel=cancel)
    )
    assert result.is_error
    assert "Cancelled" in result.content
