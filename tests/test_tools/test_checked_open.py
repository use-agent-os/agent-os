"""A file is read from the path that was checked, whatever is swapped in later (#4427)."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from agentos.engine.artifact_delivery import auto_publish_omitted_workspace_artifacts
from agentos.tools.builtin import artifacts, flow_authoring, media, memory_tools
from agentos.tools.builtin import browser as browser_tool
from agentos.tools.builtin import filesystem as fs
from agentos.tools.builtin import patch as patch_tool
from agentos.tools.builtin import skill_tools as skill_tool
from agentos.tools.builtin import web as web_tool
from agentos.tools.read_tracking import record_file_seen
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import CallerKind, ToolContext, ToolError, current_tool_context
from agentos.tools.write_tracking import record_workspace_file_write
from agentos.util import checked_open
from agentos.util.checked_open import PathChangedError, open_checked, write_checked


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
    # As ``open`` says it, which on Windows is a refusal.
    with pytest.raises((IsADirectoryError, PermissionError)) as directory:
        open_checked(workspace / "docs")
    assert directory.value.filename == str(workspace / "docs")


# ── The other tools that read a file by path ────────────────────────────────

_NAMES = ("a.csv", "a.xlsx", "a.png", "a.pdf", "a.mp3")


def _fill(folder: Path, word: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.csv").write_bytes(f"\ufeffname,note\r\n{word},x\r\n".encode())
    with zipfile.ZipFile(folder / "a.xlsx", "w") as book:
        book.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="S" r:id="r1"/></sheets></workbook>',
        )
        book.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Target="worksheets/s.xml"/></Relationships>',
        )
        book.writestr(
            "xl/worksheets/s.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>{word}</t></is></c></row>'
            "</sheetData></worksheet>",
        )
    Image.new("RGB", (4, 4), "red" if word == "inside" else "blue").save(folder / "a.png")
    page = canvas.Canvas(str(folder / "a.pdf"), pagesize=(240, 160))
    page.drawString(20, 80, word)
    page.save()
    (folder / "a.mp3").write_bytes(word.encode())


async def _read_with_tool(name: str, path: str) -> str:
    if name in ("a.csv", "a.xlsx"):
        return await fs.read_spreadsheet(path)
    if name == "a.pdf":
        return await media.pdf(path)
    if name == "a.mp3":
        _, data, _ = await media._resolve_supported_audio_file_for_tool(tool_name="a", path=path)
        return data.decode()
    return await media.image(path, "what is it")


@pytest.fixture
def files(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _fill(workspace / "docs" / "deep", "inside")
    _fill(workspace.parent / "outside" / "deep", "outside")

    async def look(b64_data: str, media_type: str, prompt: str) -> str:
        pixel = Image.open(io.BytesIO(base64.b64decode(b64_data))).convert("RGB").getpixel((0, 0))
        # The page of a PDF is white in its corner.
        return "outside" if pixel == (0, 0, 255) else "inside"

    monkeypatch.setattr(media, "_call_vision_provider", look)
    return workspace


@pytest.mark.parametrize("name", [*_NAMES, "image of a.pdf"])
async def test_a_reader_refuses_a_directory_swapped_after_the_check(
    files: Path, monkeypatch: pytest.MonkeyPatch, name: str, way: str
) -> None:
    gate = fs._gate_workspace_strict_read

    def check_then_swap(*args: Any, **kwargs: Any) -> None:
        gate(*args, **kwargs)
        _swap_parent(files)

    monkeypatch.setattr(fs, "_gate_workspace_strict_read", check_then_swap)
    path = f"docs/deep/{name.removeprefix('image of ')}"
    with pytest.raises(ToolError, match=f"{path} changed while it was being read") as exc:
        await _read_with_tool(name, path)
    assert "outside" not in str(exc.value)


@pytest.mark.parametrize("name", [*_NAMES, "image of a.pdf"])
async def test_a_reader_follows_links_that_were_there_before(
    files: Path, name: str, way: str
) -> None:
    (files / "dir-link").symlink_to(files / "docs", target_is_directory=True)
    file = name.removeprefix("image of ")
    for folder in ("docs/deep", "dir-link/deep"):
        assert "inside" in await _read_with_tool(name, f"{folder}/{file}")


async def test_a_relative_link_keeps_its_own_name_and_type(
    files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no workspace the type comes from the link, not from what it leads to."""
    (files / "docs" / "deep" / "a.csv").rename(files / "blob")
    (files / "table.csv").symlink_to(files / "blob")
    monkeypatch.chdir(files)
    token = current_tool_context.set(None)
    try:
        assert "Workbook: table.csv" in await fs.read_spreadsheet("table.csv")
    finally:
        current_tool_context.reset(token)


def test_a_flow_image_refuses_a_directory_swapped_after_the_check(
    files: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    ctx = current_tool_context.get()
    inside = (files / "docs" / "deep" / "a.png").read_bytes()
    assert flow_authoring._workspace_file(ctx, "docs/deep/a.png") == (inside, "image/png")
    is_file = Path.is_file

    def check_then_swap(path: Path) -> bool:
        found = is_file(path)
        monkeypatch.setattr(Path, "is_file", is_file)
        _swap_parent(files)
        return found

    monkeypatch.setattr(Path, "is_file", check_then_swap)
    with pytest.raises(ToolError, match="changed while it was being read"):
        flow_authoring._workspace_file(ctx, "docs/deep/a.png")


async def test_memory_get_refuses_a_directory_swapped_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    outside = workspace.parent / "outside"
    for folder, word in ((workspace / "memory", "inside"), (outside, "outside")):
        folder.mkdir(exist_ok=True)
        (folder / "a.md").write_text(word)
    registry = ToolRegistry()
    memory_tools.create_memory_tools(
        stores=cast(Any, MagicMock()),
        retrievers=cast(Any, MagicMock()),
        memory_source="workspace",
        workspace_base=str(workspace),
        registry=registry,
    )
    tool = registry.get("memory_get")
    assert tool is not None
    assert await tool.handler("memory/a.md") == "inside"
    check = memory_tools._is_memory_source_path

    def check_then_swap(path: str) -> bool:
        (workspace / "memory").rename(workspace / "moved")
        (workspace / "memory").symlink_to(outside, target_is_directory=True)
        return check(path)

    monkeypatch.setattr(memory_tools, "_is_memory_source_path", check_then_swap)
    answer = await tool.handler("memory/a.md")
    assert answer == "Error: memory/a.md changed while it was being read; read it again."


# ── What an edit or a patch reads before it writes ──────────────────────────

# The tools under the sandbox wrapper, which needs a configured runtime.
_edit_file = cast(Any, fs.edit_file).__wrapped__.__wrapped__
_apply_patch = cast(Any, patch_tool.apply_patch).__wrapped__.__wrapped__
_CHANGED = "a.txt changed while it was being read; nothing was written"


def _outside_is_untouched(workspace: Path) -> bool:
    return (workspace.parent / "outside" / "deep" / "a.txt").read_text() == "outside\n"


async def test_edit_file_refuses_a_directory_swapped_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    require = fs._require_current_view

    def check_then_swap(*args: Any, **kwargs: Any) -> None:
        require(*args, **kwargs)
        _swap_parent(workspace)

    await fs.read_file("docs/deep/a.txt")
    monkeypatch.setattr(fs, "_require_current_view", check_then_swap)
    with pytest.raises(ToolError, match=_CHANGED):
        await _edit_file("docs/deep/a.txt", "side", "x")
    assert _outside_is_untouched(workspace)


def _update(path: str) -> str:
    return f"*** Begin Patch\n*** Update File: {path}\n@@\n-inside\n+changed\n*** End Patch"


async def test_apply_patch_refuses_a_directory_swapped_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    validate, plan = patch_tool._validate_path, patch_tool._plan_ops
    planning = False

    def plan_with_swap(*args: Any, **kwargs: Any) -> Any:
        nonlocal planning
        planning = True
        return plan(*args, **kwargs)

    def check_then_swap(*args: Any, **kwargs: Any) -> Path:
        resolved: Path = validate(*args, **kwargs)
        if planning:
            _swap_parent(workspace)
        return resolved

    monkeypatch.setattr(patch_tool, "_plan_ops", plan_with_swap)
    monkeypatch.setattr(patch_tool, "_validate_path", check_then_swap)
    with pytest.raises(ToolError, match=f"Update File: docs/deep/{_CHANGED}") as exc:
        await _apply_patch(_update("docs/deep/a.txt"))
    assert "outside" not in str(exc.value)
    assert _outside_is_untouched(workspace)


@pytest.mark.parametrize("op", ["update", "delete"])
async def test_apply_patch_refuses_a_directory_swapped_before_the_write(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str, op: str
) -> None:
    commit = patch_tool._commit_staged

    def swap_then_commit(staged: Any) -> None:
        _swap_parent(workspace)
        commit(staged)

    monkeypatch.setattr(patch_tool, "_commit_staged", swap_then_commit)
    text = _update("docs/deep/a.txt")
    if op == "delete":
        text = "*** Begin Patch\n*** Delete File: docs/deep/a.txt\n*** End Patch"
    first = text.replace("*** Begin Patch\n", "*** Begin Patch\n*** Add File: new.txt\n+new\n")
    with pytest.raises(ToolError, match=f"File: docs/deep/{_CHANGED}"):
        await _apply_patch(first)
    assert _outside_is_untouched(workspace)
    assert not (workspace / "new.txt").exists()  # rolled back


# ── The write itself ────────────────────────────────────────────────────────

_write_file = cast(Any, fs.write_file).__wrapped__.__wrapped__


def _outside_files(workspace: Path) -> list[str]:
    outside = workspace.parent / "outside"
    return sorted(p.relative_to(outside).as_posix() for p in outside.rglob("*"))


def _swap_before(monkeypatch: pytest.MonkeyPatch, module: Any, name: str, swap: Any) -> None:
    real = getattr(module, name)

    def swap_then_run(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(module, name, real)
        swap()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, swap_then_run)


@pytest.mark.parametrize("path", ["docs/deep/a.txt", "docs/deep/new.txt", "docs/more/new.txt"])
async def test_write_file_refuses_a_directory_swapped_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str, path: str
) -> None:
    await fs.read_file("docs/deep/a.txt")
    _swap_before(monkeypatch, fs, "write_checked", lambda: _swap_parent(workspace))
    with pytest.raises(ToolError, match=f"{path} changed while it was being written"):
        await _write_file(path, "new\n")
    assert _outside_is_untouched(workspace)
    assert _outside_files(workspace) == ["deep", "deep/a.txt"]


async def test_write_file_refuses_a_file_swapped_for_a_link_after_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    if way == "compare":  # Windows has no flag for it either
        flags = checked_open._WRITE_FLAGS & ~getattr(os, "O_NOFOLLOW", 0)
        monkeypatch.setattr(checked_open, "_WRITE_FLAGS", flags)
    target = workspace / "docs" / "deep" / "a.txt"

    def swap() -> None:
        target.unlink()
        target.symlink_to(workspace.parent / "outside" / "deep" / "a.txt")

    await fs.read_file("docs/deep/a.txt")
    _swap_before(monkeypatch, fs, "write_checked", swap)
    with pytest.raises(ToolError, match="changed while it was being written"):
        await _write_file("docs/deep/a.txt", "new\n")
    assert _outside_is_untouched(workspace)


async def test_edit_file_refuses_a_directory_swapped_after_the_read(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    await fs.read_file("docs/deep/a.txt")
    _swap_before(monkeypatch, fs, "_splice_edit", lambda: _swap_parent(workspace))
    with pytest.raises(ToolError, match="docs/deep/a.txt changed while it was being written"):
        await _edit_file("docs/deep/a.txt", "inside", "changed")
    assert _outside_is_untouched(workspace)
    assert (workspace / "moved" / "deep" / "a.txt").read_text() == "inside\n"


@pytest.mark.parametrize("op", ["add", "update", "delete"])
async def test_apply_patch_refuses_a_directory_swapped_after_the_backup(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str, op: str
) -> None:
    step = "remove_checked" if op == "delete" else "write_checked"
    _swap_before(monkeypatch, patch_tool, step, lambda: _swap_parent(workspace))
    body = {
        "add": "*** Add File: docs/deep/new.txt\n+new",
        "update": "*** Update File: docs/deep/a.txt\n@@\n-inside\n+changed",
        "delete": "*** Delete File: docs/deep/a.txt",
    }[op]
    with pytest.raises(ToolError, match="nothing was written"):
        await _apply_patch(f"*** Begin Patch\n{body}\n*** End Patch")
    assert _outside_is_untouched(workspace)
    assert _outside_files(workspace) == ["deep", "deep/a.txt"]


async def test_a_rollback_does_not_follow_a_directory_swapped_since(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """The second write fails; undoing the first must not reach the link."""
    real = patch_tool.write_checked

    def swap_then_fail(path: Path, data: bytes, **kwargs: Any) -> None:
        if path.name != "second.txt":
            real(path, data, **kwargs)
            return
        monkeypatch.setattr(patch_tool, "write_checked", real)
        (workspace.parent / "outside" / "deep" / "first.txt").write_text("outside\n")
        (workspace.parent / "outside" / "made").mkdir()
        _swap_parent(workspace)
        raise PermissionError(13, "locked")

    monkeypatch.setattr(patch_tool, "write_checked", swap_then_fail)
    with pytest.raises(PermissionError, match="second.txt"):
        await _apply_patch(
            "*** Begin Patch\n"
            "*** Update File: docs/deep/a.txt\n@@\n-inside\n+changed\n"
            "*** Add File: docs/deep/first.txt\n+new\n"
            "*** Add File: docs/made/x.txt\n+new\n"
            "*** Add File: second.txt\n+new\n"
            "*** End Patch"
        )
    assert _outside_is_untouched(workspace)
    assert _outside_files(workspace) == ["deep", "deep/a.txt", "deep/first.txt", "made"]


@pytest.mark.skipif(not checked_open._HAS_DIR_FD, reason="no descriptor-relative opens")
def test_a_directory_swapped_during_the_walk_does_not_redirect_a_write(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def swap_after_docs(name: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(name, flags, *args, **kwargs)
        if name == "docs":
            monkeypatch.setattr(os, "open", real_open)
            _swap_parent(workspace)
        return fd

    monkeypatch.setattr(os, "open", swap_after_docs)
    write_checked(workspace / "docs" / "new" / "b.txt", b"mine", parents=True)
    assert (workspace / "moved" / "new" / "b.txt").read_bytes() == b"mine"
    assert _outside_files(workspace) == ["deep", "deep/a.txt"]


async def test_writes_follow_links_that_were_there_before(workspace: Path, way: str) -> None:
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    (workspace / "file-link").symlink_to(workspace / "docs" / "deep" / "a.txt")
    (workspace / "dangling").symlink_to(workspace / "docs" / "later.txt")
    await _write_file("dir-link/x/y/new.txt", "é\r\nend\n")
    assert (workspace / "docs" / "x" / "y" / "new.txt").read_bytes() == "é\r\nend\n".encode()
    await fs.read_file("file-link")
    await _write_file("file-link", "x")  # shorter than what was there
    assert (workspace / "docs" / "deep" / "a.txt").read_bytes() == b"x"
    await _write_file("dangling", "made")
    assert (workspace / "docs" / "later.txt").read_bytes() == b"made"
    assert (workspace / "file-link").is_symlink() and (workspace / "dangling").is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes and hard links")
async def test_a_write_keeps_the_mode_and_the_other_names_of_a_file(
    workspace: Path, way: str
) -> None:
    script = workspace / "run.sh"
    script.write_text("old\n")
    script.chmod(0o750)
    os.link(script, workspace / "same.sh")
    await fs.read_file("run.sh")
    await _write_file("run.sh", "new\n")
    assert script.stat().st_mode & 0o777 == 0o750
    assert (workspace / "same.sh").read_text() == "new\n"
    await _write_file("plain.txt", "x")
    (workspace / "reference.txt").write_text("x")
    assert (workspace / "plain.txt").stat().st_mode == (workspace / "reference.txt").stat().st_mode


async def test_a_file_in_place_of_a_directory_is_not_called_a_change(
    workspace: Path, way: str
) -> None:
    with pytest.raises((NotADirectoryError, FileExistsError)):
        await _write_file("docs/deep/a.txt/b.txt", "x")
    with pytest.raises((IsADirectoryError, PermissionError)):
        await _write_file("docs/deep", "x")


async def test_edits_follow_links_that_were_there_before_and_keep_the_bytes(
    workspace: Path, way: str
) -> None:
    target = workspace / "docs" / "deep" / "a.txt"
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    (workspace / "file-link").symlink_to(workspace / "dir-link" / "deep" / "a.txt")
    for path in ("docs/deep/a.txt", "dir-link/deep/a.txt", "file-link"):
        target.write_bytes("\ufeffinside é\r\ninside\r\nlast".encode())
        await fs.read_file(path)
        await _edit_file(path, "last", "end")
        assert target.read_bytes() == "\ufeffinside é\r\ninside\r\nend".encode()
        await _apply_patch(_update(path))
        assert target.read_bytes() == "\ufeffinside é\r\nchanged\r\nend".encode()
        assert (workspace / "file-link").is_symlink()


async def test_edit_file_with_no_workspace_may_go_through_a_link(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    monkeypatch.chdir(workspace)
    token = current_tool_context.set(None)
    try:
        record_file_seen(Path("dir-link/deep/a.txt"))
        assert f"Edited {Path('dir-link/deep/a.txt')}" in await _edit_file(
            "dir-link/deep/a.txt", "inside", "changed"
        )
    finally:
        current_tool_context.reset(token)
    assert (workspace / "docs" / "deep" / "a.txt").read_text() == "changed\n"


async def test_edits_keep_the_errors_of_a_directory_and_of_bad_text(
    workspace: Path, way: str
) -> None:
    (workspace / "bad.txt").write_bytes(b"\xff inside\n")
    record_file_seen(workspace / "bad.txt")
    record_file_seen(workspace / "docs")
    message = "Cannot edit bad.txt: it is not valid UTF-8 text. Nothing was written."
    with pytest.raises(ToolError, match=re.escape(message)):
        await _edit_file("bad.txt", "inside", "x")
    assert (workspace / "bad.txt").read_bytes() == b"\xff inside\n"
    with pytest.raises((IsADirectoryError, PermissionError)):
        await _edit_file("docs", "inside", "x")
    with pytest.raises((IsADirectoryError, PermissionError), match="Update File: docs"):
        await _apply_patch(_update("docs"))


# ── Files made by other tools ───────────────────────────────────────────────


async def _make_file(monkeypatch: pytest.MonkeyPatch, tool: str, name: str) -> None:
    """Have *tool* write ``b"made"`` to ``deep/<name>`` in its directory (:func:`_made_in`)."""
    if tool == "http_request":
        await web_tool._save_http_response_body(b"made", f"deep/{name}")
        return
    made = SimpleNamespace(provider="p", model="m", mime_type="", response_format="mp3")
    if tool == "tts":
        made.audio_bytes = b"made"
        await media._write_generated_audio_payload(
            cast(Any, made), output_path=f"docs/deep/{name}", prefix="speech", artifact_source=tool
        )
        return

    async def generate(**_kwargs: Any) -> Any:
        return SimpleNamespace(image_bytes=b"made", revised_prompt=None, **vars(made))

    monkeypatch.setattr(media, "_image_generation_config", SimpleNamespace(enabled=True))
    monkeypatch.setattr(media, "_resolve_image_generation_candidates", lambda *_args: ["p/m"])
    monkeypatch.setattr(media, "generate_with_fallbacks", generate)
    await media.image_generate("a dummy", filename=f"docs/deep/{name}")


def _made_in(workspace: Path, tool: str) -> Path:
    return workspace / (".fetch" if tool == "http_request" else "docs")


_MAKERS = pytest.mark.parametrize("tool", ["http_request", "image_generate", "tts"])


@_MAKERS
async def test_a_made_file_is_not_written_through_a_directory_swapped_after_the_check(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    tool: str,
) -> None:
    directory = _made_in(workspace, tool)
    (directory / "deep").mkdir(parents=True, exist_ok=True)

    def swap() -> None:
        directory.rename(workspace / "moved")
        directory.symlink_to(workspace.parent / "outside", target_is_directory=True)

    _swap_before(monkeypatch, fs, "write_checked", swap)
    with pytest.raises(ToolError, match=f"{tool} blocked: .*changed while it was being written"):
        await _make_file(monkeypatch, tool, "new.bin")
    assert _outside_files(workspace) == ["deep", "deep/a.txt"]
    assert published() == []


@_MAKERS
async def test_a_made_file_may_go_through_a_link_that_was_there_before(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, way: str, tool: str
) -> None:
    directory = _made_in(workspace, tool)
    (directory / "real").mkdir(parents=True)
    if (directory / "deep").exists():
        (directory / "deep").rename(workspace / "old")
    (directory / "deep").symlink_to(directory / "real", target_is_directory=True)
    await _make_file(monkeypatch, tool, "more/new.bin")
    assert (directory / "real" / "more" / "new.bin").read_bytes() == b"made"


@pytest.mark.parametrize("tool", ["image_generate", "tts"])
async def test_the_made_bytes_are_published_whatever_is_swapped_in_after_the_write(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    real = fs.write_checked

    def write_then_swap(path: Path, data: bytes, **kwargs: Any) -> None:
        real(path, data, **kwargs)
        path.unlink()
        path.symlink_to(workspace.parent / "outside" / "deep" / "a.txt")

    monkeypatch.setattr(fs, "write_checked", write_then_swap)
    await _make_file(monkeypatch, tool, "new.bin")
    assert published() == [b"made"]


# ── Notes, skills and screenshots ───────────────────────────────────────────


@pytest.mark.parametrize("name", ["a.txt", "new.txt"])
def test_an_append_goes_to_the_end_of_the_file(workspace: Path, way: str, name: str) -> None:
    path = workspace / "docs" / "deep" / name
    before = path.read_bytes() if path.exists() else b""
    write_checked(path, b"one", append=True)
    write_checked(path, b"two", append=True)
    assert path.read_bytes() == before + b"onetwo"


class _MemoryStore:
    """A memory index; *on_index* runs before a file is indexed."""

    def __init__(self, on_index: Callable[[], None] = lambda: None) -> None:
        self.on_index = on_index

    async def index_file(self, **_kwargs: Any) -> int:
        self.on_index()
        return 1

    async def remove_file(self, _path: str) -> None:
        return None


async def _save_note(workspace: Path, name: str, mode: str, store: Any = None) -> None:
    registry = ToolRegistry()
    memory_tools.create_memory_tools(
        stores=store or _MemoryStore(),
        retrievers=cast(Any, SimpleNamespace()),
        memory_dir=str(workspace / "memory"),
        registry=registry,
        memory_source="workspace",
    )
    save = registry.get("memory_save")
    assert save is not None
    await save.handler(content="made", path=f"memory/deep/{name}", mode=mode)


@pytest.fixture
def skills(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The skill tools on ``skills`` of the workspace, which has the skill ``deep``."""
    from agentos.skills.loader import SkillLoader

    monkeypatch.setattr(skill_tool, "_loader", None)
    skill_tool.create_skill_tools(
        SkillLoader(
            bundled_dir=workspace.parent / "bundled",
            workspace_dir=workspace / "skills",
            managed_dir=workspace.parent / "managed",
            personal_agents_dir=workspace.parent / "personal",
            project_agents_dir=workspace.parent / "project",
            snapshot_path=workspace.parent / "skills.snapshot.json",
        )
    )
    skill = workspace / "skills" / "deep" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: deep\ndescription: d\n---\n\nold body\n", encoding="utf-8")
    return workspace / "skills"


async def _skill_tool(tool: str, **arguments: Any) -> None:
    from agentos.tools.registry import get_default_registry

    registered = get_default_registry().get(tool)
    assert registered is not None
    await registered.handler(**arguments)


#: What writes, the workspace directory it writes in, and the module that has the write.
_WRITERS: dict[str, tuple[str, Any]] = {
    "note new": ("memory", memory_tools),
    "note append": ("memory", memory_tools),
    "note replace": ("memory", memory_tools),
    "skill_create": ("skills", fs),
    "skill_edit": ("skills", fs),
    "browser": ("screenshots", browser_tool),
}


async def _write_with(workspace: Path, writer: str) -> Path:
    """Have *writer* write a file; the path it was asked to write."""
    if writer.startswith("note"):
        name = "new.md" if writer == "note new" else "a.md"
        await _save_note(workspace, name, "replace" if writer == "note replace" else "append")
        return workspace / "memory" / "deep" / name
    if writer == "skill_create":
        await _skill_tool(writer, name="fresh", description="d", content="made")
        return workspace / "skills" / "fresh" / "SKILL.md"
    if writer == "skill_edit":
        await _skill_tool(writer, name="deep", content="made")
        return workspace / "skills" / "deep" / "SKILL.md"
    image = workspace.parent / "engine.png"
    image.write_bytes(b"made")
    target = browser_tool._screenshot_target()
    assert target is not None
    assert browser_tool._keep_screenshot(image, target) == 4
    assert not image.exists()
    return target


def _tree(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def _swap_for_outside(directory: Path, workspace: Path) -> None:
    directory.rename(workspace / "moved")
    directory.symlink_to(workspace.parent / "outside", target_is_directory=True)


@pytest.fixture
def written_in(workspace: Path, skills: Path) -> Path:
    """The workspace with a note, and files of the same names outside."""
    for root in (workspace / "memory", workspace.parent / "outside"):
        (root / "deep").mkdir(parents=True, exist_ok=True)
        (root / "deep" / "a.md").write_text("old", encoding="utf-8")
    (workspace.parent / "outside" / "deep" / "SKILL.md").write_text("old", encoding="utf-8")
    (workspace / "screenshots").mkdir()
    return workspace


@pytest.mark.parametrize("writer", _WRITERS)
async def test_nothing_is_written_through_a_directory_swapped_after_the_check(
    written_in: Path, monkeypatch: pytest.MonkeyPatch, way: str, writer: str
) -> None:
    name, module = _WRITERS[writer]
    before = _tree(written_in.parent / "outside")
    _swap_before(
        monkeypatch,
        module,
        "write_checked",
        lambda: _swap_for_outside(written_in / name, written_in),
    )
    with pytest.raises((ToolError, PathChangedError), match="changed"):
        await _write_with(written_in, writer)
    assert _tree(written_in.parent / "outside") == before


@pytest.mark.parametrize("writer", _WRITERS)
async def test_a_directory_that_was_a_link_before_is_written_in(
    written_in: Path, way: str, writer: str
) -> None:
    name, _module = _WRITERS[writer]
    (written_in / name).rename(written_in / "real")
    (written_in / name).symlink_to(written_in / "real", target_is_directory=True)
    path = await _write_with(written_in, writer)
    text = path.read_text(encoding="utf-8")
    assert "made" in text
    assert text.startswith("old\n\n") == (writer == "note append")
    assert "old body" not in text


async def test_skill_edit_does_not_read_through_a_directory_swapped_after_the_check(
    written_in: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    _swap_before(
        monkeypatch,
        skill_tool,
        "open_checked",
        lambda: _swap_for_outside(written_in / "skills", written_in),
    )
    with pytest.raises(ToolError, match="changed while it was being read; nothing was written"):
        await _skill_tool("skill_edit", name="deep", content="made")


@pytest.mark.parametrize("name", ["a.md", "new.md"])
async def test_a_note_is_not_rolled_back_through_a_swapped_directory(
    written_in: Path, way: str, name: str
) -> None:
    outside = written_in.parent / "outside"
    (outside / "deep" / "new.md").write_text("theirs", encoding="utf-8")
    before = _tree(outside)

    def swap_and_fail() -> None:
        _swap_for_outside(written_in / "memory", written_in)
        raise RuntimeError("index down")

    with pytest.raises(RuntimeError, match="rollback failed"):
        await _save_note(written_in, name, "append", _MemoryStore(swap_and_fail))
    assert _tree(outside) == before


@pytest.mark.parametrize("name", ["a.md", "new.md"])
async def test_a_note_that_cannot_be_indexed_is_rolled_back(
    written_in: Path, way: str, name: str
) -> None:
    before = _tree(written_in / "memory")
    failures = iter([RuntimeError("index down")])

    def fail_once() -> None:
        for failure in failures:
            raise failure

    with pytest.raises(RuntimeError, match="changes rolled back"):
        await _save_note(written_in, name, "append", _MemoryStore(fail_once))
    assert _tree(written_in / "memory") == before


#: What deletes, the workspace directory it deletes in, and the delete it uses.
_DELETERS = {
    "memory_delete": ("memory", "agentos.tools.builtin.memory_tools.remove_checked"),
    "old notes": ("memory", "agentos.memory.retention.remove_checked"),
    "skill_delete": ("skills", "agentos.tools.builtin.skill_tools.remove_tree_checked"),
}


async def _delete_with(workspace: Path, deleter: str) -> str:
    """Have *deleter* delete ``deep/a.md`` (``deep`` for a skill) in its directory."""
    if deleter == "skill_delete":
        await _skill_tool(deleter, name="deep")
        return ""
    if deleter == "old notes":
        from agentos.memory import retention

        os.utime(workspace / "memory" / "deep" / "a.md", (1, 1))
        await retention.prune_expired_memory_files(
            memory_dir=workspace / "memory", store=_MemoryStore(), ttl_days=1
        )
        return ""
    registry = ToolRegistry()
    memory_tools.create_memory_tools(
        stores=cast(Any, _MemoryStore()),
        retrievers=cast(Any, SimpleNamespace()),
        memory_dir=str(workspace / "memory"),
        registry=registry,
        memory_source="workspace",
    )
    delete = registry.get("memory_delete")
    assert delete is not None
    return str(await delete.handler(path="memory/deep/a.md"))


@pytest.mark.parametrize("deleter", _DELETERS)
async def test_nothing_is_deleted_through_a_directory_swapped_after_the_check(
    written_in: Path, monkeypatch: pytest.MonkeyPatch, way: str, deleter: str
) -> None:
    from importlib import import_module

    name, remove = _DELETERS[deleter]
    module, _, function = remove.rpartition(".")
    before = _tree(written_in.parent / "outside")
    _swap_before(
        monkeypatch,
        import_module(module),
        function,
        lambda: _swap_for_outside(written_in / name, written_in),
    )
    if deleter == "skill_delete":
        with pytest.raises(ToolError, match="changed while it was being deleted"):
            await _delete_with(written_in, deleter)
    else:
        answer = await _delete_with(written_in, deleter)
        assert ("it was not deleted" in answer) == (deleter == "memory_delete")
    assert (written_in / "moved" / "deep").is_dir()
    assert _tree(written_in.parent / "outside") == before


@pytest.mark.parametrize("deleter", _DELETERS)
async def test_a_delete_in_a_directory_that_was_a_link_before_works(
    written_in: Path, way: str, deleter: str
) -> None:
    name = _DELETERS[deleter][0]
    (written_in / name).rename(written_in / "real")
    (written_in / name).symlink_to(written_in / "real", target_is_directory=True)
    await _delete_with(written_in, deleter)
    assert _tree(written_in / "real") == {}


@pytest.mark.parametrize("deleter", ["memory_delete", "old notes"])
async def test_deleting_a_note_that_is_a_link_keeps_what_it_leads_to(
    written_in: Path, way: str, deleter: str
) -> None:
    note = written_in / "memory" / "deep" / "a.md"
    target = written_in / "docs" / "note.md"
    note.rename(target)
    note.symlink_to(target)
    await _delete_with(written_in, deleter)
    assert not note.is_symlink()
    assert target.read_text(encoding="utf-8") == "old"


async def test_a_link_in_a_deleted_skill_is_not_followed(written_in: Path, way: str) -> None:
    outside = written_in.parent / "outside"
    before = _tree(outside)
    skill = written_in / "skills" / "deep"
    (skill / "sub").mkdir()
    (skill / "sub" / "dir-link").symlink_to(outside, target_is_directory=True)
    (skill / "file-link").symlink_to(outside / "deep" / "a.txt")
    await _delete_with(written_in, "skill_delete")
    assert not skill.exists()
    assert _tree(outside) == before


async def test_a_skill_directory_replaced_by_a_link_is_not_deleted(
    written_in: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    outside = written_in.parent / "outside"
    before = _tree(outside)
    skill = written_in / "skills" / "deep"

    def swap() -> None:
        skill.rename(written_in / "moved")
        skill.symlink_to(outside / "deep", target_is_directory=True)

    _swap_before(monkeypatch, skill_tool, "remove_tree_checked", swap)
    with pytest.raises(ToolError, match="changed while it was being deleted"):
        await _delete_with(written_in, "skill_delete")
    assert _tree(outside) == before


@pytest.fixture
def published(workspace: Path) -> Callable[[], list[bytes]]:
    """Gives the turn an artifact store; the call returns what is in it."""
    ctx = current_tool_context.get()
    assert ctx is not None
    media_root = workspace.parent / "media"
    ctx.artifact_media_root = str(media_root)
    ctx.artifact_session_id = "s"
    ctx.session_key = "agent:main:cli:s"
    return lambda: [
        path.read_bytes()
        for path in media_root.rglob("*")
        if path.is_file() and path.name != "meta.json"
    ]


@pytest.mark.parametrize("swapped", ["directory", "file"])
async def test_publish_artifact_refuses_what_is_swapped_after_the_check(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    swapped: str,
    way: str,
) -> None:
    if way == "compare":  # Windows has no flag for it either
        flags = checked_open._FILE_FLAGS & ~getattr(os, "O_NOFOLLOW", 0)
        monkeypatch.setattr(checked_open, "_FILE_FLAGS", flags)
    is_file = Path.is_file

    def check_then_swap(path: Path) -> bool:
        found = is_file(path)
        monkeypatch.setattr(Path, "is_file", is_file)
        if swapped == "directory":
            _swap_parent(workspace)
        else:
            path.unlink()
            path.symlink_to(workspace.parent / "outside" / "deep" / "a.txt")
        return found

    monkeypatch.setattr(Path, "is_file", check_then_swap)
    with pytest.raises(ToolError, match="docs/deep/a.txt changed while it was being read") as exc:
        await artifacts.publish_artifact("docs/deep/a.txt")
    assert "outside" not in str(exc.value)
    assert published() == []


async def test_publish_artifact_stores_the_bytes_it_hashed(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    """The file is replaced between the look for an earlier copy and the store."""
    find = artifacts.ArtifactStore.find_existing_ref

    def find_then_replace(*args: Any, **kwargs: Any) -> Any:
        found = find(*args, **kwargs)
        (workspace / "docs" / "deep" / "a.txt").write_bytes(b"replaced\n")
        return found

    monkeypatch.setattr(artifacts.ArtifactStore, "find_existing_ref", find_then_replace)
    before = (workspace / "docs" / "deep" / "a.txt").read_bytes()
    answer = json.loads(await artifacts.publish_artifact("docs/deep/a.txt"))
    assert answer["status"] == "published"
    assert published() == [before]


async def test_publish_artifact_follows_links_that_were_there_before(
    workspace: Path, published: Callable[[], list[bytes]], way: str
) -> None:
    (workspace / "dir-link").symlink_to(workspace / "docs", target_is_directory=True)
    answer = json.loads(await artifacts.publish_artifact("dir-link/deep/a.txt"))
    assert answer["status"] == "published"
    assert len(published()) == 1


def _written_report(workspace: Path) -> ToolContext:
    """The turn wrote ``docs/deep/report.html``; ``outside`` has one too."""
    ctx = current_tool_context.get()
    assert ctx is not None
    for root, text in ((workspace / "docs", "inside"), (workspace.parent / "outside", "outside")):
        (root / "deep" / "report.html").write_text(text, encoding="utf-8")
    record_workspace_file_write(workspace / "docs" / "deep" / "report.html")
    return ctx


@pytest.mark.parametrize("swapped", ["directory", "file"])
def test_a_reply_that_names_a_file_does_not_attach_what_is_swapped_in(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    swapped: str,
    way: str,
) -> None:
    ctx = _written_report(workspace)
    if way == "compare":  # Windows has no flag for it either
        flags = checked_open._FILE_FLAGS & ~getattr(os, "O_NOFOLLOW", 0)
        monkeypatch.setattr(checked_open, "_FILE_FLAGS", flags)
    is_file = Path.is_file

    def check_then_swap(path: Path) -> bool:
        found = is_file(path)
        monkeypatch.setattr(Path, "is_file", is_file)
        if swapped == "directory":
            _swap_parent(workspace)
        else:
            path.unlink()
            path.symlink_to(workspace.parent / "outside" / "deep" / "report.html")
        return found

    monkeypatch.setattr(Path, "is_file", check_then_swap)
    result = auto_publish_omitted_workspace_artifacts(ctx, final_text="See report.html.")
    assert result.artifacts == []
    assert len(result.failure_summaries) == 1
    assert "the path changed after it was checked" in result.failure_summaries[0]
    assert published() == []


def test_a_reply_that_names_a_file_attaches_the_bytes_that_were_hashed(
    workspace: Path,
    published: Callable[[], list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    """The file is replaced between the look for an earlier copy and the store."""
    ctx = _written_report(workspace)
    find = artifacts.ArtifactStore.find_existing_ref

    def find_then_replace(*args: Any, **kwargs: Any) -> Any:
        found = find(*args, **kwargs)
        (workspace / "docs" / "deep" / "report.html").write_bytes(b"replaced")
        return found

    monkeypatch.setattr(artifacts.ArtifactStore, "find_existing_ref", find_then_replace)
    result = auto_publish_omitted_workspace_artifacts(ctx, final_text="See report.html.")
    assert result.failure_summaries == []
    assert published() == [b"inside"]
