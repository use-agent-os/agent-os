"""``edit_file`` / ``write_file`` act on a file the session has actually seen.

An edit made from a search hit or a guess, or one applied after the user saved
the file in an editor, lands on content the model never read; an overwrite in
the same position silently discards it. A session therefore has to have read a
file -- as it is now -- before changing it. These tests pin that guard, the
``replace_all`` mode, and the edited lines shown back in the result.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from agentos.tools.builtin import filesystem as fs
from agentos.tools.builtin import patch as patch_tools
from agentos.tools.read_tracking import reset_read_tracking
from agentos.tools.types import CallerKind, SafeToolError, ToolContext, current_tool_context


def _original_async(fn: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    """Unwrap the @tool and @sandboxed decorators to reach the implementation."""

    return fn.__wrapped__.__wrapped__  # type: ignore[attr-defined, no-any-return]


edit_file = _original_async(fs.edit_file)
write_file = _original_async(fs.write_file)
apply_patch = _original_async(patch_tools.apply_patch)


@contextmanager
def _session(workspace: Path, session_key: str = "agent:main:cli:edit-safety") -> Iterator[None]:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            channel_kind="cli",
            channel_id="cli:test",
            session_key=session_key,
            workspace_dir=str(workspace),
        )
    )
    try:
        yield
    finally:
        current_tool_context.reset(token)


@pytest.fixture(autouse=True)
def _fresh_tracking() -> Iterator[None]:
    reset_read_tracking()
    yield
    reset_read_tracking()


def _touch_later(path: Path, content: str) -> None:
    """Rewrite *path* as an outside editor would, with a visibly newer mtime."""
    stat = path.stat()
    path.write_text(content, encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


# ── the read-before-write guard ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_edit_file_refuses_a_file_the_session_has_not_read(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    with _session(tmp_path):
        with pytest.raises(SafeToolError, match="has not been read in this session"):
            await edit_file(str(target), "x = 1", "x = 2")
        assert target.read_text() == "x = 1\n"

        await fs.read_file(str(target))
        result = await edit_file(str(target), "x = 1", "x = 2")
    assert result.startswith(f"Edited {target}:")
    assert target.read_text() == "x = 2\n"


@pytest.mark.asyncio
async def test_edit_file_refuses_a_file_changed_since_it_was_read(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    with _session(tmp_path):
        await fs.read_file(str(target))
        _touch_later(target, "x = 1\ny = 9\n")
        with pytest.raises(SafeToolError, match="changed on disk since it was last read"):
            await edit_file(str(target), "x = 1", "x = 2")
        assert target.read_text() == "x = 1\ny = 9\n"

        await fs.read_file(str(target))
        await edit_file(str(target), "x = 1", "x = 2")
    assert target.read_text() == "x = 2\ny = 9\n"


@pytest.mark.asyncio
async def test_consecutive_edits_do_not_need_a_reread(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\ny = 1\n")
    with _session(tmp_path):
        await fs.read_file(str(target))
        await edit_file(str(target), "x = 1", "x = 2")
        await edit_file(str(target), "y = 1", "y = 2")
    assert target.read_text() == "x = 2\ny = 2\n"


@pytest.mark.asyncio
async def test_write_file_creates_freely_but_guards_an_overwrite(tmp_path: Path) -> None:
    new = tmp_path / "new.py"
    existing = tmp_path / "existing.py"
    existing.write_text("keep me\n")
    with _session(tmp_path):
        await write_file(str(new), "a = 1\n")
        # A file this session wrote is one it knows: edit and rewrite at will.
        await edit_file(str(new), "a = 1", "a = 2")
        await write_file(str(new), "a = 3\n")

        with pytest.raises(SafeToolError, match="has not been read in this session"):
            await write_file(str(existing), "clobbered\n")
        assert existing.read_text() == "keep me\n"

        await fs.read_file(str(existing))
        _touch_later(existing, "keep me too\n")
        with pytest.raises(SafeToolError, match="changed on disk"):
            await write_file(str(existing), "clobbered\n")
        assert existing.read_text() == "keep me too\n"
    assert new.read_text() == "a = 3\n"


@pytest.mark.asyncio
async def test_a_read_in_one_session_does_not_cover_another(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    with _session(tmp_path, "agent:main:cli:first"):
        await fs.read_file(str(target))
    with _session(tmp_path, "agent:main:cli:second"):
        with pytest.raises(SafeToolError, match="has not been read"):
            await edit_file(str(target), "x = 1", "x = 2")


@pytest.mark.asyncio
async def test_apply_patch_leaves_its_files_known_to_the_session(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    with _session(tmp_path):
        await apply_patch(
            "*** Begin Patch\n*** Update File: a.py\n@@\n-x = 1\n+x = 2\n*** End Patch\n"
        )
        await edit_file(str(target), "x = 2", "x = 3")
    assert target.read_text() == "x = 3\n"


@pytest.mark.asyncio
async def test_no_session_means_no_guard(tmp_path: Path) -> None:
    # Library callers and direct tool invocations have no session to track.
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    await edit_file(str(target), "x = 1", "x = 2")
    await write_file(str(target), "x = 3\n")
    assert target.read_text() == "x = 3\n"


# ── replace_all ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_replace_all_changes_every_exact_occurrence(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("old_name = 1\nprint(old_name)\nother = old_name + 1\n")
    result = await edit_file(str(target), "old_name", "new_name", replace_all=True)
    assert target.read_text() == "new_name = 1\nprint(new_name)\nother = new_name + 1\n"
    assert "at 3 locations (first shown)" in result


@pytest.mark.asyncio
async def test_ambiguous_edit_points_at_replace_all(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("v = 1\nv = 1\n")
    with pytest.raises(SafeToolError, match="replace_all=true"):
        await edit_file(str(target), "v = 1", "v = 2")
    assert target.read_text() == "v = 1\nv = 1\n"


@pytest.mark.asyncio
async def test_replace_all_is_exact_only(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("    value = 1\n    value = 1\n")
    # Indentation drift is tolerated for one edit, never applied file-wide.
    with pytest.raises(SafeToolError, match="replace_all only matches the exact text"):
        await edit_file(str(target), "\tvalue = 1", "\tvalue = 2", replace_all=True)
    assert target.read_text() == "    value = 1\n    value = 1\n"


@pytest.mark.asyncio
async def test_replace_all_keeps_crlf_line_endings(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"a\r\nold\r\nb\r\nold\r\n")
    await edit_file(str(target), "old\n", "new\nextra\n", replace_all=True)
    assert target.read_bytes() == b"a\r\nnew\r\nextra\r\nb\r\nnew\r\nextra\r\n"


# ── the edited lines shown back ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_edit_result_shows_the_edited_lines_with_context(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("".join(f"line{n}\n" for n in range(1, 11)))
    result = await edit_file(str(target), "line5\n", "five\nfive-b\n")
    assert result == (
        f"Edited {target}: replaced 6 chars with 12 chars\n"
        "Lines 2-9 now read:\n"
        "2\tline2\n3\tline3\n4\tline4\n5\tfive\n6\tfive-b\n7\tline6\n8\tline7\n9\tline8"
    )


@pytest.mark.asyncio
async def test_edit_result_snippet_is_capped(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("start\nMARK\nend\n")
    replacement = "".join(f"n{n}\n" for n in range(200))
    result = await edit_file(str(target), "MARK\n", replacement)
    snippet = result.splitlines()[1:]
    assert snippet[0] == "Lines 1-40 now read (more changed lines follow):"
    assert len(snippet) == 41
