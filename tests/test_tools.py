import os
import sys
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.tools import ToolContext
from mini_coding import tools as tools_module
from mini_coding.tools import (
    BashTool,
    EditTool,
    GlobTool,
    GrepTool,
    ReadTool,
    WriteTool,
    create_coding_tools,
)


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, cancel=CancelToken())


def test_coding_tools_expose_expected_names() -> None:
    assert create_coding_tools().names() == ["read", "write", "edit", "bash", "glob", "grep"]


async def test_write_and_read_round_trip(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    write = await WriteTool().run({"path": "nested/hello.txt", "content": "a\nb\nc\n"}, ctx)
    assert not write.is_error

    read = await ReadTool().run({"path": "nested/hello.txt", "start_line": 2, "end_line": 3}, ctx)
    assert read.content == "b\nc"


async def test_read_rejects_binary_file(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"abc\x00def")

    result = await ReadTool().run({"path": "blob.bin"}, _ctx(tmp_path))

    assert result.is_error
    assert "binary file not supported" in result.content


async def test_read_rejects_nul_after_first_chunk(tmp_path: Path) -> None:
    (tmp_path / "late.bin").write_text("a" * 9000 + "\x00" + "tail", encoding="utf-8")

    result = await ReadTool().run({"path": "late.bin"}, _ctx(tmp_path))

    assert result.is_error
    assert "binary file not supported" in result.content


async def test_write_and_edit_keep_original_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "file.txt"
    target.write_text("original", encoding="utf-8")
    original_replace = os.replace

    def failing_replace(src: Any, dst: Any) -> None:
        if Path(str(dst)) == target:
            raise OSError("replace failed")
        original_replace(src, dst)

    monkeypatch.setattr(os, "replace", failing_replace)
    ctx = _ctx(tmp_path)

    with pytest.raises(OSError, match="replace failed"):
        await WriteTool().run({"path": "file.txt", "content": "new"}, ctx)
    assert target.read_text(encoding="utf-8") == "original"
    assert [item.name for item in tmp_path.iterdir()] == ["file.txt"]

    with pytest.raises(OSError, match="replace failed"):
        await EditTool().run(
            {"path": "file.txt", "old_string": "original", "new_string": "changed"}, ctx
        )
    assert target.read_text(encoding="utf-8") == "original"
    assert [item.name for item in tmp_path.iterdir()] == ["file.txt"]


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


def test_resolve_shell_uses_sh_on_posix() -> None:
    shell = tools_module.resolve_shell("Linux")
    assert shell.executable == "/bin/sh"
    assert shell.args == ("-c",)
    assert not shell.powershell


def test_resolve_shell_prefers_pwsh_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tools_module.shutil,  # type: ignore[attr-defined]
        "which",
        lambda name: r"C:\pwsh.exe" if name == "pwsh" else None,
    )
    shell = tools_module.resolve_shell("Windows")
    assert shell.executable == r"C:\pwsh.exe"
    assert shell.powershell
    assert "-NoProfile" in shell.args
    assert "PowerShell" in shell.description


def test_resolve_shell_falls_back_to_windows_powershell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tools_module.shutil,  # type: ignore[attr-defined]
        "which",
        lambda name: r"C:\powershell.exe" if name == "powershell" else None,
    )
    shell = tools_module.resolve_shell("Windows")
    assert shell.executable == r"C:\powershell.exe"
    assert shell.powershell
    assert shell.description == "Windows PowerShell"


def test_resolve_shell_falls_back_to_cmd_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools_module.shutil, "which", lambda name: None)  # type: ignore[attr-defined]
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
    shell = tools_module.resolve_shell("Windows")
    assert shell.executable == r"C:\Windows\System32\cmd.exe"
    assert shell.args == ("/d", "/c")
    assert not shell.powershell


def test_build_shell_command_wraps_powershell_commands() -> None:
    shell = tools_module.ShellSpec("pwsh", ("-Command",), "PowerShell 7 (pwsh)", powershell=True)
    quoted = tools_module.build_shell_command('"python" -m pytest', shell)
    assert quoted.startswith(tools_module.POWERSHELL_PRELUDE)
    assert '\n& "python" -m pytest\n' in quoted
    assert quoted.endswith(tools_module.POWERSHELL_EPILOGUE)

    plain = tools_module.build_shell_command("echo hi", shell)
    assert "\necho hi\n" in plain


def test_build_shell_command_leaves_other_shells_untouched() -> None:
    shell = tools_module.resolve_shell("Linux")
    assert tools_module.build_shell_command("echo hi && echo bye", shell) == "echo hi && echo bye"


def test_bash_tool_description_names_resolved_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tools_module,
        "resolve_shell",
        lambda platform_name=None: tools_module.ShellSpec("x", (), "TestShell"),
    )
    assert "TestShell" in BashTool().description


async def test_bash_runs_command_and_reports_exit_code(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ok = await BashTool().run({"command": "echo hello"}, ctx)
    assert not ok.is_error
    assert "hello" in ok.content

    failing_command = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    failed = await BashTool().run({"command": failing_command}, ctx)
    assert failed.is_error
    assert "[exit code 3]" in failed.content


async def test_bash_keeps_head_and_tail_when_truncating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "MAX_OUTPUT_CHARS", 40)
    command = f"\"{sys.executable}\" -c \"print('A' * 200 + 'TAIL')\""

    result = await BashTool().run({"command": command}, _ctx(tmp_path))

    assert not result.is_error
    assert result.content.startswith("A")
    assert "chars truncated" in result.content
    assert result.content.rstrip().endswith("TAIL")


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


async def test_glob_finds_files_sorted(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "sub" / "c.py").write_text("c", encoding="utf-8")

    text_files = await GlobTool().run({"pattern": "**/*.txt"}, _ctx(tmp_path))
    assert text_files.content == "a.txt\nb.txt"

    python_files = await GlobTool().run({"pattern": "**/*.py"}, _ctx(tmp_path))
    assert python_files.content == "sub/c.py"


async def test_glob_rejects_patterns_outside_workspace(tmp_path: Path) -> None:
    outside = await GlobTool().run({"pattern": "../*"}, _ctx(tmp_path))
    assert outside.is_error
    assert "escapes" in outside.content

    absolute = await GlobTool().run({"pattern": str(tmp_path / "*")}, _ctx(tmp_path))
    assert absolute.is_error
    assert "escapes" in absolute.content


async def test_glob_truncates_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for index in range(4):
        (tmp_path / f"f{index}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(tools_module, "MAX_GLOB_RESULTS", 2)

    result = await GlobTool().run({"pattern": "*.txt"}, _ctx(tmp_path))

    assert "f0.txt\nf1.txt" in result.content
    assert "f2.txt" not in result.content
    assert "truncated at 2 results" in result.content


async def test_grep_finds_matches_with_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "alpha\nneedle here\nbeta\nneedle again\n", encoding="utf-8"
    )
    ctx = _ctx(tmp_path)

    result = await GrepTool().run({"pattern": "needle"}, ctx)
    assert result.content == "src/app.py:2: needle here\nsrc/app.py:4: needle again"

    single = await GrepTool().run({"pattern": "needle", "path": "src/app.py"}, ctx)
    assert single.content == "src/app.py:2: needle here\nsrc/app.py:4: needle again"

    missing = await GrepTool().run({"pattern": "needle", "path": "nope.py"}, ctx)
    assert missing.is_error
    assert "not found" in missing.content


async def test_grep_skips_ignored_directories(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.py").write_text("needle", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "mod.py").write_text("needle", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("needle", encoding="utf-8")

    result = await GrepTool().run({"pattern": "needle"}, _ctx(tmp_path))

    assert result.content == "src/main.py:1: needle"


async def test_grep_rejects_invalid_regex_and_escaping_path(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    invalid = await GrepTool().run({"pattern": "("}, ctx)
    assert invalid.is_error
    assert "invalid regular expression" in invalid.content

    escape = await GrepTool().run({"pattern": "x", "path": "../secret.txt"}, ctx)
    assert escape.is_error
    assert "escapes" in escape.content


async def test_grep_filters_by_glob(tmp_path: Path) -> None:
    (tmp_path / "top.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "src" / "nested").mkdir()
    (tmp_path / "src" / "nested" / "deep.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("needle\n", encoding="utf-8")
    ctx = _ctx(tmp_path)

    py_only = await GrepTool().run({"pattern": "needle", "glob": "*.py"}, ctx)
    assert "top.py" in py_only.content
    assert "notes.md" not in py_only.content

    recursive = await GrepTool().run({"pattern": "needle", "glob": "**/*.py"}, ctx)
    assert "top.py" in recursive.content
    assert "src/app.py" in recursive.content
    assert "src/nested/deep.py" in recursive.content

    direct = await GrepTool().run({"pattern": "needle", "glob": "src/*.py"}, ctx)
    assert "src/app.py" in direct.content
    assert "src/nested/deep.py" not in direct.content

    for bad_glob in (123, "", "   "):
        invalid = await GrepTool().run({"pattern": "needle", "glob": bad_glob}, ctx)
        assert invalid.is_error
        assert "glob must be a non-empty string" in invalid.content


async def test_grep_truncates_matches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "hits.txt").write_text("needle\nneedle\nneedle\n", encoding="utf-8")
    monkeypatch.setattr(tools_module, "MAX_GREP_MATCHES", 2)

    result = await GrepTool().run({"pattern": "needle"}, _ctx(tmp_path))

    assert result.content.count("hits.txt:") == 2
    assert "truncated at 2 matches" in result.content
