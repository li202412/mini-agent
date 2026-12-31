"""Workspace boundary regression tests for symlink escapes.

A path that lives inside the workspace but resolves outside of it must be
treated exactly like ``../`` traversal by every tool that touches the file
system. These tests pin the symlink half of the boundary; the ``../`` half
is covered in ``test_tools.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cancel import CancelToken
from mini_agent.tools import ToolContext
from mini_coding import tools as tools_module
from mini_coding.tools import EditTool, GlobTool, GrepTool, ReadTool, WriteTool


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, cancel=CancelToken())


def _symlink_or_skip(target: Path, link: Path, *, is_dir: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - platform dependent
        pytest.skip(f"symlinks not available on this platform: {exc}")


@pytest.fixture
def boundary(tmp_path: Path) -> tuple[Path, Path]:
    """Return (workspace, outside) with a secret file outside the workspace."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET-NEEDLE\n", encoding="utf-8")
    return workspace, outside


async def test_read_rejects_symlink_pointing_outside_workspace(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await ReadTool().run({"path": "leak.txt"}, _ctx(workspace))

    assert result.is_error
    assert "escapes" in result.content
    assert "TOP-SECRET" not in result.content


async def test_write_rejects_symlink_pointing_outside_workspace(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await WriteTool().run({"path": "leak.txt", "content": "overwritten"}, _ctx(workspace))

    assert result.is_error
    assert "escapes" in result.content
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "TOP-SECRET-NEEDLE\n"


async def test_edit_rejects_symlink_pointing_outside_workspace(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await EditTool().run(
        {"path": "leak.txt", "old_string": "TOP-SECRET", "new_string": "pwned"},
        _ctx(workspace),
    )

    assert result.is_error
    assert "escapes" in result.content
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "TOP-SECRET-NEEDLE\n"


async def test_write_rejects_new_file_under_symlinked_directory(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside, workspace / "linked", is_dir=True)

    result = await WriteTool().run({"path": "linked/new.txt", "content": "x"}, _ctx(workspace))

    assert result.is_error
    assert "escapes" in result.content
    assert not (outside / "new.txt").exists()


async def test_grep_skips_symlink_file_pointing_outside_workspace(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    (workspace / "app.py").write_text("needle in workspace\n", encoding="utf-8")
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await GrepTool().run({"pattern": "needle|TOP-SECRET"}, _ctx(workspace))

    assert not result.is_error
    assert result.content == "app.py:1: needle in workspace"
    assert "TOP-SECRET" not in result.content


async def test_grep_does_not_descend_symlinked_directory_outside_workspace(
    boundary: tuple[Path, Path],
) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside, workspace / "linked", is_dir=True)

    result = await GrepTool().run({"pattern": "TOP-SECRET"}, _ctx(workspace))

    assert not result.is_error
    assert result.content == "(no matches)"


async def test_grep_rejects_symlink_target_outside_workspace(boundary: tuple[Path, Path]) -> None:
    workspace, outside = boundary
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await GrepTool().run({"pattern": "TOP-SECRET", "path": "leak.txt"}, _ctx(workspace))

    assert result.is_error
    assert "escapes" in result.content


async def test_glob_skips_symlink_pointing_outside_workspace(boundary: tuple[Path, Path]) -> None:
    workspace, outside = boundary
    (workspace / "real.txt").write_text("ok", encoding="utf-8")
    _symlink_or_skip(outside / "secret.txt", workspace / "leak.txt")

    result = await GlobTool().run({"pattern": "**/*.txt"}, _ctx(workspace))

    assert not result.is_error
    assert result.content == "real.txt"


def test_iter_files_drops_entries_resolving_outside_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Platform-independent guard: walk entries escaping the root are filtered.

    Symlink creation needs extra privileges on some Windows setups, so this
    pins the containment check itself by feeding ``os.walk`` an escaping entry.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "keep.txt").write_text("ok", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")

    def fake_walk(root: str | Path) -> Any:
        return [(str(root), [], ["keep.txt", "../outside/secret.txt"])]

    monkeypatch.setattr(os, "walk", fake_walk)

    files = list(tools_module._iter_files(workspace.resolve()))

    assert files == [workspace.resolve() / "keep.txt"]
