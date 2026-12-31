"""A file is read from the path that was checked, whatever is swapped in later (#4427)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.tools.builtin import filesystem as fs
from agentos.tools.types import CallerKind, ToolContext, ToolError, current_tool_context
from agentos.util import checked_open
from agentos.util.checked_open import PathChangedError, open_checked


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path.resolve() / "workspace"
    (root / "docs" / "deep").mkdir(parents=True)
    (root / "docs" / "deep" / "a.txt").write_text("inside\n")
    outside = root.parent / "outside"
    (outside / "deep").mkdir(parents=True)
    (outside / "deep" / "a.txt").write_text("outside\n")
    try:
        (root.parent / "probe").symlink_to(outside)
    except OSError:
        pytest.skip("no symlinks here")
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            channel_kind="cli",
            channel_id="cli:test",
            workspace_dir=str(root),
            workspace_strict=True,
        )
    )
    yield root
    current_tool_context.reset(token)


def _swap_parent(workspace: Path) -> None:
    """``docs`` becomes a link to a directory with the same layout outside."""
    (workspace / "docs").rename(workspace / "moved")
    (workspace / "docs").symlink_to(workspace.parent / "outside", target_is_directory=True)


@pytest.fixture(params=["here", "compare"])
def way(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """This system's way to open, and the one of a system without ``dir_fd``."""
    if request.param == "compare":
        monkeypatch.setattr(checked_open, "_HAS_DIR_FD", False)
    return str(request.param)


@pytest.mark.parametrize("step", ["_read_binary_sample", "_stream_numbered_lines_from_file"])
async def test_read_file_refuses_a_directory_swapped_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, step: str, way: str
) -> None:
    real: Callable[..., Any] = getattr(fs, step)

    def swap_then_read(*args: Any, **kwargs: Any) -> Any:
        _swap_parent(workspace)
        return real(*args, **kwargs)

    monkeypatch.setattr(fs, step, swap_then_read)
    with pytest.raises(ToolError, match="docs/deep/a.txt changed while it was being read") as exc:
        await fs.read_file("docs/deep/a.txt")
    assert "outside" not in str(exc.value)


async def test_read_file_follows_links_that_were_there_before(workspace: Path, way: str) -> None:
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    (workspace / "file-link").symlink_to(workspace / "dir-link" / "deep" / "a.txt")
    for path in ("docs/deep/a.txt", "dir-link/deep/a.txt", "file-link", "docs/../file-link"):
        assert "inside" in await fs.read_file(path)


async def test_a_relative_path_with_no_workspace_may_go_through_a_link(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    monkeypatch.chdir(workspace)
    token = current_tool_context.set(None)
    try:
        assert "inside" in await fs.read_file("dir-link/deep/a.txt")
    finally:
        current_tool_context.reset(token)


@pytest.mark.skipif(not checked_open._HAS_DIR_FD, reason="no descriptor-relative opens")
def test_a_directory_swapped_during_the_walk_does_not_redirect_it(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = workspace / "docs" / "deep" / "a.txt"
    real_open = os.open

    def swap_after_docs(name: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if name == "deep":
            _swap_parent(workspace)
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_after_docs)
    with os.fdopen(open_checked(path), "rb") as handle:
        assert handle.read() == b"inside\n"  # the directory that was checked


@pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes"
)
def test_a_directory_that_cannot_be_listed_can_be_passed(workspace: Path) -> None:
    deep = workspace / "docs" / "deep"
    deep.chmod(0o111)
    try:
        os.close(open_checked(deep / "a.txt"))
    finally:
        deep.chmod(0o755)


def test_what_is_missing_or_not_a_file_keeps_its_error(workspace: Path, way: str) -> None:
    with pytest.raises(FileNotFoundError) as exc:
        open_checked(workspace / "docs" / "none.txt")
    assert exc.value.filename == str(workspace / "docs" / "none.txt")
    if hasattr(os, "mkfifo"):
        os.mkfifo(workspace / "pipe")
        with pytest.raises(PathChangedError):
            open_checked(workspace / "pipe")
