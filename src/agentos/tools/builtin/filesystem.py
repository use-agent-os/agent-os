# Filesystem built-in tools: read_file, write_file, edit_file, list_dir, glob_search, grep_search.

from __future__ import annotations

import asyncio
import bisect
import contextlib
import csv
import functools
import io
import itertools
import json
import os
import posixpath
import re
import threading
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path, PurePath
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

import structlog

from agentos.identity.workspace import BOOTSTRAP_FILENAMES
from agentos.lines import split_lines
from agentos.permission_modes import ActionClass, Verdict, decide
from agentos.redact import redact_file_output
from agentos.sandbox.integration import get_runtime, sandboxed
from agentos.tools.fuzzy_match import (
    AmbiguousMatchError,
    EscapeDriftError,
    FuzzyMatchError,
    FuzzyMatchResult,
    fuzzy_find_and_replace,
)
from agentos.tools.path_policy import reject_foreign_host_path
from agentos.tools.read_tracking import record_file_seen, staleness
from agentos.tools.registry import tool
from agentos.tools.search_process import run_search
from agentos.tools.types import (
    SafeToolError,
    ToolError,
    WorkspaceAccessError,
    current_tool_context,
)
from agentos.tools.write_tracking import record_workspace_file_write
from agentos.util.checked_open import PathChangedError, open_checked, write_checked

if TYPE_CHECKING:
    from agentos.sandbox.sensitive_paths import ProtectedPlaces

log = structlog.get_logger(__name__)

_SPREADSHEET_EXTENSIONS = {".csv", ".tsv", ".xlsx"}
_OFFICE_BINARY_EXTENSIONS = {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}
_BINARY_EXTENSIONS = {
    ".7z",
    ".bin",
    ".bz2",
    ".dmg",
    ".exe",
    ".gz",
    ".rar",
    ".tar",
    ".zip",
    *_OFFICE_BINARY_EXTENSIONS,
}
_XLSX_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XLSX_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XLSX_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XLSX_MAX_ROWS = 1_048_576
_XLSX_MAX_COLUMNS = 16_384
_BOOTSTRAP_SOURCE_FILENAMES = frozenset(BOOTSTRAP_FILENAMES)


def _workspace_root() -> Path | None:
    ctx = current_tool_context.get()
    if ctx is not None and ctx.workspace_dir:
        return Path(ctx.workspace_dir).expanduser().resolve()
    runtime = get_runtime()
    if runtime is not None and runtime.effective.sandbox_enabled:
        return runtime.workspace.expanduser().resolve()
    return None


def _memory_source_root() -> Path | None:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.memory_source_dir:
        return None
    return Path(ctx.memory_source_dir).expanduser().resolve()


def _memory_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for root in (_workspace_root(), _memory_source_root()):
        if root is None or root in roots:
            continue
        roots.append(root)
    return tuple(roots)


def _resolve_path(path: str) -> Path:
    """Resolve *path* against the active workspace when relative.

    Reads are always allowed; any workspace enforcement for writes happens in
    :func:`_gate_out_of_workspace_write` via the approval queue, not here.

    Sandbox-visible alias paths (``/workspace/...`` from ``execute_code``
    stdout, ``default_workspace_dir()/...`` from LLM training priors)
    are translated back to the active host workspace before any
    sensitive-path / workspace-strict enforcement runs. Without this,
    model-guessed default-workspace paths are hard-blocked by the
    sensitive_path check even though the same file written under the
    gateway-configured workspace would be valid. A path under a ``workspace``
    directory that exists on this host is not an alias and is returned as it
    was written: another agent's workspace is read where it is, or refused,
    never answered from this one.
    """
    from agentos.tools.path_aliases import resolve_workspace_alias

    raw = Path(path).expanduser()
    root = _workspace_root()
    reject_foreign_host_path(str(path), platform=os.name, workspace=root)
    alias = resolve_workspace_alias(raw, root)
    if alias is not None:
        return alias
    if root is not None and not raw.is_absolute():
        return (root / raw).resolve(strict=False)
    return raw.resolve(strict=False) if raw.is_absolute() else raw


def _resolve_base(path: str | None) -> Path:
    if path:
        return _resolve_path(path)
    root = _workspace_root()
    return root if root is not None else Path.cwd()


def _memory_source_rel_path(path: Path, roots: Iterable[Path] | None = None) -> str | None:
    """Return *path* relative to the memory root it is a source file of, or ``None``.

    This is the single definition of "which Markdown files feed the memory
    snapshot"; ``apply_patch`` delegates here rather than keeping its own
    copy, so the two tools cannot disagree about what counts as a source.
    *roots* defaults to :func:`_memory_roots`.
    """
    resolved = path.resolve(strict=False)
    for root in _memory_roots() if roots is None else roots:
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue

        # USER.md is a curated store in its own right -- CuratedMemoryStore
        # loads, sanitizes, and injects it alongside MEMORY.md. Editing it
        # through a filesystem tool must refresh the frozen snapshot the same
        # way, or the change stays invisible to the model until the session
        # ends. (It is also a bootstrap file, so it notifies both paths.)
        if rel.parts in {("MEMORY.md",), ("memory.md",), ("USER.md",)}:
            return rel.as_posix()
        if len(rel.parts) >= 2 and rel.parts[0] == "memory" and rel.suffix == ".md":
            return rel.as_posix()
    return None


def _bootstrap_source_rel_path(path: Path) -> str | None:
    root = _workspace_root()
    if root is None:
        return None
    resolved = path.resolve(strict=False)
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return None
    rel_path = rel.as_posix()
    if len(rel.parts) == 1 and rel_path in _BOOTSTRAP_SOURCE_FILENAMES:
        return rel_path
    return None


def _notify_memory_source_write(path: Path) -> None:
    ctx = current_tool_context.get()
    if ctx is None or ctx.on_memory_source_write is None:
        return
    rel = _memory_source_rel_path(path)
    if rel is None:
        return
    ctx.on_memory_source_write(ctx.agent_id or "main", rel)


def _notify_bootstrap_source_write(path: Path) -> None:
    ctx = current_tool_context.get()
    if ctx is None or ctx.on_bootstrap_source_write is None:
        return
    rel = _bootstrap_source_rel_path(path)
    if rel is None:
        return
    ctx.on_bootstrap_source_write(ctx.agent_id or "main", rel)


def _binary_file_error(path: str, p: Path, *, reason: str | None = None) -> ToolError:
    hint = ""
    if p.suffix.lower() in _SPREADSHEET_EXTENSIONS:
        hint = " Use read_spreadsheet(path=...) for CSV/TSV/Excel workbook data."
    detail = f" ({reason})" if reason else ""
    return ToolError(f"Cannot read binary file as text: {path}{detail}.{hint}")


def _looks_binary(raw: bytes, p: Path) -> str | None:
    ext = p.suffix.lower()
    if ext in _OFFICE_BINARY_EXTENSIONS:
        return f"{ext} Office document"
    if ext in _BINARY_EXTENSIONS:
        return f"{ext} binary/container file"
    sample = raw[:8192]
    if b"\x00" in sample:
        return "contains NUL bytes"
    return None


def _path_changed_error(tool_name: str, original_path: str) -> SafeToolError:
    return SafeToolError(
        f"{tool_name} blocked: {original_path} changed while it was being read; read it again"
    )


async def _write_checked(
    tool_name: str, source: Path, data: bytes, original_path: str, *, parents: bool = False
) -> None:
    """Write *source*, resolved before the checks: a link found on it now was not checked."""
    write = functools.partial(write_checked, source, data, parents=parents)
    try:
        await asyncio.get_running_loop().run_in_executor(None, write)
    except PathChangedError as exc:
        raise SafeToolError(
            f"{tool_name} blocked: a directory or link on {original_path} changed while it was"
            " being written; nothing was written. Check the path, then retry."
        ) from exc


def _read_binary_sample(p: Path, size: int = 8192) -> bytes:
    with os.fdopen(open_checked(p), "rb") as fh:
        return fh.read(size)


# A read with no ``limit`` stops here. One call on a 4,000-line module used to
# return all of it -- some 200,000 characters -- whether the model wanted the
# file or one function in it; the footer says how to ask for the rest.
READ_FILE_DEFAULT_LIMIT = 2000
# A single line longer than this (minified bundles, data blobs) is cut.
READ_FILE_MAX_LINE_CHARS = 2000


def _stream_numbered_lines_from_file(
    p: Path,
    original_path: str,
    *,
    offset: int | None = None,
    limit: int | None = None,
) -> tuple[str, str]:
    """Read a numbered UTF-8 line window without loading the whole file.

    Returns ``(window, footer)``. The footer is empty when the window is the
    whole file; otherwise it names the lines shown, the total, and the offset
    that continues the read, so a partial view is never mistaken for the file.

    Counting offsets still requires decoding prior lines; invalid UTF-8 before
    the selected window therefore raises the same text/binary error style.
    Lines after the window are only counted, not decoded.
    """

    start_line = offset if offset and offset > 0 else 1
    max_lines = limit if limit is not None and limit >= 0 else READ_FILE_DEFAULT_LIMIT
    selected: list[str] = []
    total = 0
    cut_lines = 0
    try:
        with os.fdopen(open_checked(p), "rb") as fh:
            for lineno, raw_line in enumerate(fh, start=1):
                total = lineno
                if lineno >= start_line + max_lines:
                    continue
                line = raw_line.decode("utf-8")
                if lineno < start_line:
                    continue
                body = line.rstrip("\r\n")
                if len(body) > READ_FILE_MAX_LINE_CHARS:
                    cut_lines += 1
                    line = (
                        body[:READ_FILE_MAX_LINE_CHARS]
                        + f"… [line cut: {len(body)} chars]"
                        + line[len(body) :]
                    )
                selected.append(f"{lineno}\t{line}")
    except UnicodeDecodeError as exc:
        raise _binary_file_error(original_path, p, reason="not valid UTF-8") from exc

    notes: list[str] = []
    if not selected:
        if total and start_line > total:
            noun = "line" if total == 1 else "lines"
            notes.append(
                f"{original_path} has {total} {noun}; offset {start_line} is past the end."
            )
    else:
        last = start_line + len(selected) - 1
        if start_line > 1 or last < total:
            note = f"Showing lines {start_line}-{last} of {total}."
            if last < total:
                note += f" Use offset={last + 1} to continue."
            notes.append(note)
    if cut_lines:
        notes.append(
            f"{cut_lines} long line(s) cut at {READ_FILE_MAX_LINE_CHARS} chars;"
            " do not edit a cut line from this view."
        )
    footer = f"({' '.join(notes)})" if notes else ""
    return "".join(selected), footer


def _is_outside_workspace(resolved: Path) -> bool:
    """True when *resolved* is not contained in the active workspace.

    No workspace configured → writes aren't gated at all (no root to compare).
    """
    root = _workspace_root()
    if root is None:
        return False
    try:
        resolved.relative_to(root)
        return False
    except ValueError:
        return True


def _strict_read_workspace_root() -> Path | None:
    """Return the read-containment root when workspace-strict mode is active.

    Unlike :func:`_workspace_root`, strict read containment is intentionally
    opt-in through the entry-point ``ToolContext``. Runtime sandbox workspaces
    still provide relative-path resolution, but they do not by themselves turn
    every read into a strict containment check.
    """

    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_strict or not ctx.workspace_dir:
        return None
    return Path(ctx.workspace_dir).expanduser().resolve(strict=False)


def _strict_read_material_root() -> Path | None:
    ctx = current_tool_context.get()
    if (
        ctx is None
        or not ctx.workspace_strict
        or not ctx.artifact_media_root
        or not ctx.artifact_session_id
    ):
        return None

    from agentos.attachment_refs import transcript_material_dir

    return transcript_material_dir(
        Path(ctx.artifact_media_root).expanduser(),
        ctx.artifact_session_id,
    ).resolve(strict=False)


def _strict_read_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    workspace_root = _strict_read_workspace_root()
    if workspace_root is not None:
        roots.append(workspace_root)
    material_root = _strict_read_material_root()
    if material_root is not None:
        roots.append(material_root)
    return tuple(roots)


def _is_within_any_root(candidate: Path, roots: tuple[Path, ...]) -> bool:
    for root in roots:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _as_given(path: str) -> Path:
    """*path* made absolute by its text alone: what it says, not where it leads."""
    text = os.path.join(_workspace_root() or Path.cwd(), os.path.expanduser(path))
    text = os.path.normpath(text)
    # Two leading slashes are one directory here, and normpath keeps them.
    return Path("/" + text.lstrip("/") if os.name == "posix" else text)


#: Not files but views of the running system. A link in them leads wherever a
#: process works at the moment, the workspace included.
_SYSTEM_VIEWS = (Path("/proc"), Path("/sys"), Path("/dev"))


def _gate_workspace_strict_read(
    tool_name: str, resolved: Path, original_path: str, *, shown: str | None = None
) -> None:
    """Raise when a read target/base escapes the strict workspace.

    Call this after sensitive-path checks so sensitive hard-blocks keep higher
    priority, and before existence/metadata checks so strict mode does not
    become an existence oracle for outside paths. The refusal repeats the path
    as the caller wrote it (*shown*, when *original_path* was made from it) and
    never says where it leads: for a link, that is news to the caller.
    """
    roots = _strict_read_roots()
    if not roots:
        return
    given = _as_given(original_path)
    system_view = _is_within_any_root(given, _SYSTEM_VIEWS) and not _is_within_any_root(
        given, roots
    )
    if system_view or not _is_within_any_root(Path(os.path.realpath(resolved)), roots):
        root_labels = ", ".join(str(root) for root in roots)
        raise WorkspaceAccessError(
            f"{tool_name} blocked: {shown or original_path} is outside active read roots"
            f" ({root_labels})."
        )


def confined_read_path(tool_name: str, path: str | None, *, shown: str | None = None) -> Path:
    """*path* (default: the workspace) where the file tools read it, or a refusal.

    For a tool that reads by path without being a file tool. *shown* is the
    path as the caller gave it, when that is not *path*.
    """
    given = shown or path or "."
    resolved = _resolve_base(path)
    blocked = _sensitive_access_block(tool_name, resolved, given)
    if blocked is not None:
        raise SafeToolError(str(blocked["message"]))
    _gate_workspace_strict_read(tool_name, resolved, path or given, shown=given)
    return resolved


def _outside_marker(candidate: str, roots: tuple[Path, ...]) -> str:
    """The line a listing or search shows for a link that leads outside *roots*."""
    root_labels = ", ".join(str(root) for root in roots)
    return f"[blocked] {candidate}: outside active read roots ({root_labels})"


def _protected_path(
    resolved: Path, workspace: Path | None = None
) -> tuple[str | None, ActionClass | None, Verdict]:
    """The protected-path marker of *resolved*, its class and the mode's verdict.

    ``(None, None, ALLOW)`` for an ordinary path. AgentOS's own vault, operator
    proof and config are ``protected`` (refused in every mode); any other
    protected path is a ``secret`` (``agentos.permission_modes``). A hard link
    to a protected file counts as that file.
    """
    from agentos.sandbox.sensitive_paths import hard_link_marker, sensitive_path_marker
    from agentos.tools.builtin.shell import _permission_mode, secret_action

    root = workspace if workspace is not None else _workspace_root()
    marker, action = secret_action(
        lambda: sensitive_path_marker(str(resolved), workspace=root) or hard_link_marker(resolved)
    )
    if marker is None or action is None:
        return None, None, Verdict.ALLOW
    return marker, action, decide(action, _permission_mode())


def protected_places(roots: tuple[Path, ...]) -> ProtectedPlaces:
    """What :func:`_protected_path` does not allow in *roots*, for many paths at once."""
    from agentos.sandbox.sensitive_paths import ProtectedPlaces, floor_only
    from agentos.tools.builtin.shell import _permission_mode

    opened = decide(ActionClass.SECRET, _permission_mode()) is Verdict.ALLOW
    with floor_only() if opened else contextlib.nullcontext():
        return ProtectedPlaces.of(roots, workspace=_workspace_root())


def _protected_block(tool_name: str, resolved: Path, original_path: str, marker: str) -> dict:
    """The refusal of a protected path.

    It names the protected place only when the path as given does. A link into
    one is refused without saying where it leads.
    """
    from agentos.sandbox.sensitive_paths import build_block_envelope

    given = _as_given(original_path)
    if given != resolved and f"{os.path.expanduser(marker)}/" not in f"{given.as_posix()}/":
        marker = "where this link leads"
    return build_block_envelope(f"{tool_name} {original_path}", marker, tool_name=tool_name)


def _sensitive_access_block(tool_name: str, resolved: Path, original_path: str) -> dict | None:
    """Return a block envelope for a protected host path the mode does not open.

    ``read_file`` asks instead under Ask and Auto (:func:`_gate_secret_read`);
    the listing and search tools have no prompt of their own and refuse.
    """
    marker, _action, verdict = _protected_path(resolved)
    if marker is None or verdict is Verdict.ALLOW:
        return None
    return _protected_block(tool_name, resolved, original_path, marker)


async def _gate_secret_read(
    tool_name: str,
    resolved: Path,
    original_path: str,
    approval_id: str | None,
) -> dict | None:
    """Ask before reading a protected path; ``None`` to go on.

    Bypass reads a secret, Ask and Auto ask the owner, and a turn the owner
    did not start is refused. AgentOS's own vault and config are refused in
    every mode.
    """
    marker, _action, verdict = _protected_path(resolved)
    if marker is None or verdict is Verdict.ALLOW:
        return None
    if verdict is Verdict.DENY:
        return _protected_block(tool_name, resolved, original_path, marker)
    from agentos.tools.builtin.shell import (
        _approval_elevation_state,
        _check_exec_approval,
        _restore_approval_elevation,
    )

    prior_elevation = _approval_elevation_state()
    try:
        return await _check_exec_approval(
            tool_name=tool_name,
            command=f"{tool_name} {original_path}",
            workdir=None,
            warning=f"reads a protected path ({marker}): {resolved}",
            approval_id=approval_id,
            background=False,
            action=ActionClass.SECRET,
        )
    finally:
        _restore_approval_elevation(prior_elevation)


def _is_sensitive_access_path(resolved: Path, workspace: Path | None = None) -> bool:
    marker, _action, verdict = _protected_path(resolved, workspace)
    return marker is not None and verdict is not Verdict.ALLOW


def _workspace_lockdown_roots() -> list[Path]:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_lockdown:
        return []
    roots: list[Path] = []
    if ctx.workspace_dir:
        roots.append(Path(ctx.workspace_dir).expanduser().resolve(strict=False))
    if ctx.scratch_dir:
        roots.append(Path(ctx.scratch_dir).expanduser().resolve(strict=False))
    return roots


def _inside_any_root(candidate: Path, roots: list[Path]) -> bool:
    resolved = candidate.expanduser().resolve(strict=False)
    for root in roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _gate_workspace_lockdown_write(tool_name: str, resolved: Path, original_path: str) -> None:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_lockdown:
        return
    # Locked down with no workspace leaves nowhere to write.
    roots = _workspace_lockdown_roots()
    if _inside_any_root(resolved, roots):
        return
    allowed = ", ".join(str(root) for root in roots) or "none"
    raise ToolError(
        f"{tool_name} blocked by workspace lockdown: {original_path} is outside"
        f" allowed roots: {allowed}."
    )


def gate_confined_write(tool_name: str, resolved: Path, original_path: str) -> None:
    """Refuse a write this context's confinement forbids (raises ``ToolError``).

    The sandbox requirement work a sandboxed turn started carries, workspace
    lockdown (with no workspace there is nowhere to write) and the write-deny
    globs. Every tool that writes a file goes through here.
    """
    from agentos.tools.authority import sandbox_requirement_unmet
    from agentos.tools.write_policy import gate_workspace_write_deny

    unmet = sandbox_requirement_unmet(current_tool_context.get())
    if unmet is not None:
        raise ToolError(f"{tool_name} blocked: {unmet}")
    _gate_workspace_lockdown_write(tool_name, resolved, original_path)
    gate_workspace_write_deny(
        tool_name,
        resolved,
        original_path=original_path,
        workspace=_workspace_root(),
    )


async def _gate_out_of_workspace_write(
    tool_name: str,
    resolved: Path,
    original_path: str,
    approval_id: str | None,
) -> dict | None:
    """Return an approval-required/denied/blocked dict, or None to proceed.

    One lookup in the permission table (``agentos.permission_modes``): a write
    in the workspace is ``edit_project``, one elsewhere is ``edit_outside``,
    and one to a protected host path (SSH keys, a real ``.env``, ...) is
    ``secret``. What the mode does not allow outright goes to the approval
    queue the shell tool uses; a protected path is refused for a turn the
    owner did not start.
    """
    from agentos.tools.builtin.shell import ASK_MODE_WARNING, _permission_mode

    mode = _permission_mode()
    sensitive, _secret_class, secret_verdict = _protected_path(resolved)
    if sensitive is not None and secret_verdict is Verdict.DENY:
        return _protected_block(tool_name, resolved, original_path, sensitive)

    gate_confined_write(tool_name, resolved, original_path)

    workspace = _workspace_root()
    if sensitive is not None and secret_verdict is Verdict.ASK:
        action = ActionClass.SECRET
        warning = f"writes a protected path ({sensitive}): {resolved}"
    elif _is_outside_workspace(resolved) and _memory_source_rel_path(resolved) is None:
        action = ActionClass.EDIT_OUTSIDE
        warning = (
            f"writing outside active workspace ({workspace}): {resolved}"
            if workspace is not None
            else f"writing to absolute path: {resolved}"
        )
    else:
        action = ActionClass.EDIT_PROJECT
        warning = f"{ASK_MODE_WARNING}: {resolved}"
    if decide(action, mode) is Verdict.ALLOW:
        return None
    from agentos.tools.builtin.shell import (
        _approval_elevation_state,
        _check_exec_approval,
        _restore_approval_elevation,
    )

    prior_elevation = _approval_elevation_state()
    try:
        refusal = await _check_exec_approval(
            tool_name=tool_name,
            command=f"{tool_name} {original_path}",
            workdir=None,
            warning=warning,
            approval_id=approval_id,
            background=False,
            action=action,
        )
    finally:
        _restore_approval_elevation(prior_elevation)
    if refusal is not None and "warning" in refusal and _strict_read_roots():
        # The log says where the write would go. A confined turn hears only
        # what it wrote itself.
        refusal["warning"] = warning.replace(str(resolved), original_path)
    return refusal


@tool(
    name="read_file",
    concurrency="parallel",
    read_only=True,
    description=(
        "Read a UTF-8 text file. Each line is returned as '<line number><TAB><text>'; "
        "the number and tab are not part of the file, so leave them out of edits. "
        f"Returns at most {READ_FILE_DEFAULT_LIMIT} lines per call unless limit says "
        "otherwise; when the file is longer a final '(Showing lines A-B of N ...)' line "
        "says so and gives the offset that continues. For a large file, find the part "
        "you need with grep_search, then read around it with offset and limit. Read a "
        "file before changing it with edit_file or write_file. "
        "For CSV/TSV/Excel workbook data, use read_spreadsheet."
    ),
    params={
        "path": {"type": "string", "description": "Absolute path to the file."},
        "offset": {
            "type": "integer",
            "description": "Line offset to start reading from (1-indexed).",
        },
        "limit": {
            "type": "integer",
            "description": f"Maximum number of lines to read (default {READ_FILE_DEFAULT_LIMIT}).",
        },
        "approval_id": {
            "type": "string",
            "description": (
                "Approval id from a previous approval_required response, when the "
                "file is on a protected path and the owner approved reading it."
            ),
        },
    },
    required=["path"],
)
async def read_file(
    path: str,
    offset: int | None = None,
    limit: int | None = None,
    approval_id: str | None = None,
) -> str:
    # Resolved before the checks: a link found on it later is not the one checked.
    p = _resolve_path(path).resolve()
    blocked = await _gate_secret_read("read_file", p, path, approval_id)
    if blocked is not None:
        return json.dumps(blocked)
    _gate_workspace_strict_read("read_file", p, path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not p.is_file():
        raise IsADirectoryError(f"Path is a directory: {path}")

    try:
        return await _read_checked_file(p, path, offset=offset, limit=limit)
    except PathChangedError as exc:
        raise _path_changed_error("read_file", path) from exc


async def _read_checked_file(p: Path, path: str, *, offset: int | None, limit: int | None) -> str:
    loop = asyncio.get_running_loop()
    sample: bytes = await loop.run_in_executor(None, _read_binary_sample, p)
    if not sample:
        record_file_seen(p)
        return ""

    binary_reason = _looks_binary(sample, p)
    if binary_reason:
        raise _binary_file_error(path, p, reason=binary_reason)

    def _read() -> str:
        window, footer = _stream_numbered_lines_from_file(p, path, offset=offset, limit=limit)
        shown = redact_file_output(window, path=p)
        if not footer:
            return shown
        if shown and not shown.endswith("\n"):
            shown += "\n"
        return shown + footer

    result = await loop.run_in_executor(None, _read)
    record_file_seen(p)
    return result


@tool(
    name="read_spreadsheet",
    concurrency="parallel",
    read_only=True,
    description=(
        "Read CSV, TSV, or Excel .xlsx files as structured text tables. "
        "When reading .xlsx, all sheets are returned by default; pass sheet as "
        "a sheet name or 1-based index to read one sheet."
    ),
    params={
        "path": {"type": "string", "description": "Path to a .csv, .tsv, or .xlsx file."},
        "sheet": {
            "type": "string",
            "description": "Optional sheet name or 1-based sheet index for .xlsx files.",
        },
        "offset": {
            "type": "integer",
            "description": "Row offset to start reading from (1-indexed, default 1).",
        },
        "limit": {
            "type": "integer",
            "description": "Maximum rows per sheet to return (default 200).",
        },
    },
    required=["path"],
)
async def read_spreadsheet(
    path: str,
    sheet: str | int | None = None,
    offset: int | None = None,
    limit: int | None = None,
) -> str:
    p = _resolve_path(path)
    # Checked and read where it leads; the name and type stay those of ``p``.
    source = p.resolve()
    blocked = _sensitive_access_block("read_spreadsheet", source, path)
    if blocked is not None:
        return json.dumps(blocked)
    _gate_workspace_strict_read("read_spreadsheet", source, path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not p.is_file():
        raise IsADirectoryError(f"Path is a directory: {path}")

    ext = p.suffix.lower()
    row_offset = offset if offset and offset > 0 else 1
    row_limit = limit if limit and limit > 0 else 200
    loop = asyncio.get_running_loop()

    try:
        if ext in {".csv", ".tsv"}:
            delimiter = "\t" if ext == ".tsv" else ","
            sheets = await loop.run_in_executor(None, _read_delimited_rows, p, delimiter, source)
        elif ext == ".xlsx":
            sheets = await loop.run_in_executor(None, _read_xlsx_sheets, p, source)
        else:
            raise ToolError(
                f"Unsupported spreadsheet format: {ext or '(none)'}. Use .csv, .tsv, or .xlsx."
            )
    except PathChangedError as exc:
        raise _path_changed_error("read_spreadsheet", path) from exc

    selected = _select_spreadsheet_sheets(sheets, sheet)
    return await loop.run_in_executor(
        None,
        lambda: redact_file_output(
            _format_spreadsheet(path=p, sheets=selected, offset=row_offset, limit=row_limit),
            path=p,
        ),
    )


#: csv.field_size_limit() is process-global state shared by every thread in
#: the executor pool _read_delimited_rows runs on. Guarding the read/raise/
#: restore excursion below with a lock stops one thread's temporarily-raised
#: limit from leaking into another thread's concurrent parse.
_CSV_FIELD_LIMIT_LOCK = threading.Lock()


def _read_delimited_rows(
    path: Path, delimiter: str, source: Path | None = None
) -> list[tuple[str, dict[int, list[str]], int]]:
    """*source* is where *path* was checked to lead (default: where it leads now)."""
    try:
        with os.fdopen(open_checked(source or path.resolve()), encoding="utf-8-sig") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise ToolError(f"Cannot read spreadsheet as UTF-8 text: {path}") from exc

    # A single field's raw length can never exceed the file's own length, so
    # raising the limit to len(text) is enough to parse any legitimate large
    # cell (an embedded JSON blob, log line, base64 column -- ordinary data,
    # not a crafted edge case) while staying bounded by memory already spent
    # reading the file. Never raise it to sys.maxsize: a malformed quote
    # would then let the parser treat the rest of an arbitrarily large file
    # as one field with no ceiling at all.
    with _CSV_FIELD_LIMIT_LOCK:
        previous_limit = csv.field_size_limit()
        csv.field_size_limit(max(previous_limit, len(text)))
        try:
            parsed = [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
        except csv.Error as exc:
            raise ToolError(f"Cannot parse {path.name} as delimited text: {exc}") from exc
        finally:
            csv.field_size_limit(previous_limit)

    rows = dict(enumerate(parsed, start=1))
    return [(path.name, rows, len(parsed))]


def _read_xlsx_sheets(
    path: Path, source: Path | None = None
) -> list[tuple[str, dict[int, list[str]], int]]:
    """*source* is as for :func:`_read_delimited_rows`."""
    try:
        with (
            os.fdopen(open_checked(source or path.resolve()), "rb") as handle,
            zipfile.ZipFile(handle) as zf,
        ):
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                raise ToolError(f"Invalid .xlsx workbook: missing xl/workbook.xml in {path}")
            shared_strings = _read_xlsx_shared_strings(zf, names)
            workbook = ET.fromstring(zf.read("xl/workbook.xml"))
            dates = _read_xlsx_date_styles(zf, names, workbook)
            rels = _read_xlsx_workbook_relationships(zf, names)
            sheets: list[tuple[str, dict[int, list[str]], int]] = []
            for sheet_el in workbook.findall(f".//{{{_XLSX_MAIN_NS}}}sheet"):
                sheet_name = sheet_el.attrib.get("name") or f"Sheet{len(sheets) + 1}"
                rel_id = sheet_el.attrib.get(f"{{{_XLSX_OFFICE_REL_NS}}}id")
                target = rels.get(rel_id or "")
                if not target:
                    continue
                worksheet_path = _normalize_xlsx_target(target)
                if worksheet_path not in names:
                    continue
                rows, total_rows = _read_xlsx_worksheet(
                    zf.read(worksheet_path), shared_strings, dates
                )
                sheets.append((sheet_name, rows, total_rows))
            if not sheets:
                raise ToolError(f"No readable worksheets found in {path}")
            return sheets
    except zipfile.BadZipFile as exc:
        raise ToolError(f"Invalid .xlsx workbook: {path}") from exc
    except ET.ParseError as exc:
        raise ToolError(f"Invalid .xlsx XML content in {path}: {exc}") from exc


def _xlsx_rich_text(element: ET.Element) -> str:
    """The displayed text of a shared-string or inline-string node.

    A rich string (``CT_Rst``) keeps its value in a direct ``<t>`` child or, when
    the cell mixes formatting, in the ``<t>`` of each direct ``<r>`` run. Its
    ``<rPh>`` siblings hold the phonetic guide instead -- the furigana Excel
    writes by itself whenever text is entered through a Japanese IME -- and are
    not part of the value the sheet displays.

    A descendant search over ``<t>`` cannot tell the two apart and appends the
    reading to the cell, so walk the runs the schema actually defines.
    """

    parts: list[str] = []
    for child in element:
        if child.tag == f"{{{_XLSX_MAIN_NS}}}t":
            parts.append(child.text or "")
        elif child.tag == f"{{{_XLSX_MAIN_NS}}}r":
            for run_text in child.findall(f"{{{_XLSX_MAIN_NS}}}t"):
                parts.append(run_text.text or "")
    return "".join(parts)


def _read_xlsx_shared_strings(zf: zipfile.ZipFile, names: set[str]) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return [_xlsx_rich_text(si) for si in root.findall(f".//{{{_XLSX_MAIN_NS}}}si")]


@dataclass(frozen=True)
class _XlsxDateStyles:
    """Which cell styles show a number as a date: style index -> what it shows."""

    kinds: dict[str, str]  # "date" | "time" | "datetime" | "elapsed"
    epoch_1904: bool = False


#: The number formats Excel knows by id alone (ECMA-376 18.8.30); 27 to 36 and
#: 50 to 58 are the dates and times of Chinese, Japanese and Korean editions.
_XLSX_BUILTIN_DATE_FORMATS: dict[int, str] = {
    **dict.fromkeys((14, 15, 16, 17, *range(27, 37), *range(50, 59)), "date"),
    **dict.fromkeys((18, 19, 20, 21, 32, 33, 45, 47), "time"),
    22: "datetime",
    46: "elapsed",
}

#: The parts of a format code that are text or colour, not a pattern.
_XLSX_FORMAT_LITERALS_RE = re.compile(r'"[^"]*"|\\.|_.|\*.|\[(?!(?:h+|m+|s+)\])[^\]]*\]', re.I)


def _xlsx_date_kind(code: str) -> str | None:
    """What a number format code shows, or ``None`` when it is no date."""
    pattern = _XLSX_FORMAT_LITERALS_RE.sub("", code).split(";", 1)[0].lower()
    if "[" in pattern:
        return "elapsed"
    if "general" in pattern:
        return None
    clock = "h" in pattern or "s" in pattern
    if "y" in pattern or "d" in pattern or ("m" in pattern and not clock):
        return "datetime" if clock else "date"
    return "time" if clock else None


def _read_xlsx_date_styles(
    zf: zipfile.ZipFile, names: set[str], workbook: ET.Element
) -> _XlsxDateStyles | None:
    if "xl/styles.xml" not in names:
        return None
    root = ET.fromstring(zf.read("xl/styles.xml"))
    formats: dict[str, str | None] = {
        str(number): kind for number, kind in _XLSX_BUILTIN_DATE_FORMATS.items()
    }
    for fmt in root.findall(f"{{{_XLSX_MAIN_NS}}}numFmts/{{{_XLSX_MAIN_NS}}}numFmt"):
        formats[fmt.attrib.get("numFmtId", "")] = _xlsx_date_kind(fmt.attrib.get("formatCode", ""))
    kinds: dict[str, str] = {}
    for index, xf in enumerate(root.findall(f"{{{_XLSX_MAIN_NS}}}cellXfs/{{{_XLSX_MAIN_NS}}}xf")):
        kind = formats.get(xf.attrib.get("numFmtId", ""))
        if kind is not None:
            kinds[str(index)] = kind
    props = workbook.find(f"{{{_XLSX_MAIN_NS}}}workbookPr")
    flag = props.attrib.get("date1904", "") if props is not None else ""
    return _XlsxDateStyles(kinds, epoch_1904=flag in ("1", "true"))


def _xlsx_date_text(raw: str, kind: str, *, epoch_1904: bool) -> str:
    """A date cell's serial number as ISO text; *raw* when it stands for no date.

    A part the format hides but the value has (the hour of a cell shown as a
    day) is kept: the reader sees the value, not the column width.
    """
    try:
        serial = float(raw)
        seconds = round(serial * 86_400)
    except (ValueError, OverflowError):
        return raw
    if seconds < 0:
        return raw
    days, rest = divmod(seconds, 86_400)
    clock = f"{rest // 3600:02d}:{rest // 60 % 60:02d}:{rest % 60:02d}"
    if kind == "elapsed":
        return f"{seconds // 3600:02d}:{clock[3:]}"
    if kind == "time" and days == 0:
        return clock
    if epoch_1904:
        epoch = date(1904, 1, 1)
    elif days in (0, 60):
        return raw  # Excel's "1900-01-00" and "1900-02-29" are no dates
    else:
        # Excel counts a 29 February 1900 that never was.
        epoch = date(1899, 12, 31) if days < 60 else date(1899, 12, 30)
    try:
        day = (epoch + timedelta(days=days)).isoformat()
    except OverflowError:
        return raw
    return day if kind == "date" and rest == 0 else f"{day} {clock}"


def _read_xlsx_workbook_relationships(
    zf: zipfile.ZipFile,
    names: set[str],
) -> dict[str, str]:
    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path not in names:
        return {}
    root = ET.fromstring(zf.read(rels_path))
    rels: dict[str, str] = {}
    for rel in root.findall(f".//{{{_XLSX_PACKAGE_REL_NS}}}Relationship"):
        rel_id = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        if rel_id and target:
            rels[rel_id] = target
    return rels


def _normalize_xlsx_target(target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join("xl", target))


def _read_xlsx_worksheet(
    raw_xml: bytes, shared_strings: list[str], dates: _XlsxDateStyles | None = None
) -> tuple[dict[int, list[str]], int]:
    """Parse a worksheet into a sparse row map (real row number -> cells).

    OpenXML omits empty rows from ``<sheetData>`` by default, giving each
    present ``<row>`` its real 1-indexed row number via the ``r`` attribute.
    Keying the result by that number directly -- instead of padding a list
    with an empty placeholder for every omitted row up to it -- costs memory
    proportional to how many ``<row>`` elements the XML actually contains,
    not to the largest declared row number. A padded-list design lets either
    a crafted/corrupt ``r`` or, combined with a large enough render window,
    an entirely ordinary sparse sheet cost memory and time proportional to
    that number instead of the file's real size (#1149 follow-ups).

    Returns ``(rows, total_row_count)``; a row missing from ``rows`` is
    exactly that sheet's real empty row, distinguishable from "out of
    range" only by comparing its number against ``total_row_count``.
    """
    root = ET.fromstring(raw_xml)
    rows: dict[int, list[str]] = {}
    total_rows = 0
    next_implicit = 1
    for row_el in root.findall(f".//{{{_XLSX_MAIN_NS}}}row"):
        row_r = row_el.attrib.get("r")
        if row_r and row_r.isdigit():
            row_num = int(row_r)
            if row_num < 1 or row_num > _XLSX_MAX_ROWS:
                continue
        else:
            row_num = next_implicit
        next_implicit = row_num + 1
        total_rows = max(total_rows, row_num)
        # Keyed by resolved column, not append order: a <c> with an explicit
        # r="..." can appear out of column order in the XML (#2717), and
        # appending on sight then displaces every cell after the first
        # out-of-order one. A <c> with no r inherits the column immediately
        # after the previous cell, per the OOXML spec -- correct even when
        # that previous cell's own column came from an out-of-order ref.
        cells: dict[int, str] = {}
        next_column = 0
        for cell_el in row_el.findall(f"{{{_XLSX_MAIN_NS}}}c"):
            cell_ref = cell_el.attrib.get("r")
            column_index = _xlsx_column_index(cell_ref) if cell_ref else next_column
            # A crafted or corrupt ref can name a column far past the format's
            # own ceiling. The dict above no longer grows with it, but the row
            # is materialised below over range(max(cells) + 1), so one such
            # cell still sizes the list by whatever the document claimed.
            # Drop it instead, leaving next_column where it was.
            if column_index >= _XLSX_MAX_COLUMNS:
                continue
            cells[column_index] = _xlsx_cell_value(cell_el, shared_strings, dates)
            next_column = column_index + 1
        row = [cells.get(i, "") for i in range(max(cells, default=-1) + 1)]
        while row and row[-1] == "":
            row.pop()
        rows[row_num] = row
    return rows, total_rows


def _xlsx_column_index(cell_ref: str) -> int:
    match = re.match(r"([A-Za-z]+)", cell_ref)
    if not match:
        return 0
    letters = match.group(1).upper()
    if len(letters) > 3:
        return _XLSX_MAX_COLUMNS
    index = 0
    for char in letters:
        index = index * 26 + (ord(char) - ord("A") + 1)
        if index > _XLSX_MAX_COLUMNS:
            return _XLSX_MAX_COLUMNS
    return max(0, index - 1)


def _xlsx_cell_value(
    cell_el: ET.Element, shared_strings: list[str], dates: _XlsxDateStyles | None = None
) -> str:
    cell_type = cell_el.attrib.get("t")
    if cell_type == "inlineStr":
        # The value lives in <is>; a writer that omits it and hangs <t> straight
        # off <c> still reads correctly, since _xlsx_rich_text takes direct
        # children either way.
        inline = cell_el.find(f"{{{_XLSX_MAIN_NS}}}is")
        return _xlsx_rich_text(cell_el if inline is None else inline)

    value_el = cell_el.find(f"{{{_XLSX_MAIN_NS}}}v")
    raw = value_el.text if value_el is not None else ""
    if cell_type == "s" and raw:
        try:
            return shared_strings[int(raw)]
        except (IndexError, ValueError):
            return ""
    if cell_type == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if raw and dates is not None and cell_type in (None, "n"):
        kind = dates.kinds.get(cell_el.attrib.get("s", "0"))
        if kind is not None:
            return _xlsx_date_text(raw, kind, epoch_1904=dates.epoch_1904)
    return raw or ""


def _select_spreadsheet_sheets(
    sheets: list[tuple[str, dict[int, list[str]], int]],
    requested: str | int | None,
) -> list[tuple[str, dict[int, list[str]], int]]:
    if requested is None or requested == "":
        return sheets

    requested_name = str(requested)
    # A sheet literally named "1" has to win over the positional reading of
    # "1". Testing the index first made every numeric sheet name unreachable
    # and silently returned whichever sheet sat at that 1-based position.
    for name, rows, total_rows in sheets:
        if name == requested_name:
            return [(name, rows, total_rows)]

    if isinstance(requested, int) or (isinstance(requested, str) and requested.isdigit()):
        index = int(requested) - 1
        if 0 <= index < len(sheets):
            return [sheets[index]]

    for name, rows, total_rows in sheets:
        if name.lower() == requested_name.lower():
            return [(name, rows, total_rows)]

    available = ", ".join(name for name, _, _ in sheets)
    raise ToolError(f"Sheet not found: {requested_name}. Available sheets: {available}")


def _format_spreadsheet(
    *,
    path: Path,
    sheets: list[tuple[str, dict[int, list[str]], int]],
    offset: int,
    limit: int,
) -> str:
    parts = [f"Workbook: {path.name}"]
    # Normalise once so a non-positive offset can't leak into the
    # continuation message below: the slice already floors at row 1, but a
    # raw offset=0 used to print "Showing rows 0-10" instead of "1-10".
    offset = max(1, offset)
    start = offset - 1
    multi_sheet = len(sheets) > 1
    for sheet_name, rows, total_rows in sheets:
        width = max((len(row) for row in rows.values()), default=0)
        parts.append("")
        parts.append(f"Sheet: {sheet_name} ({total_rows} rows x {width} columns)")
        if multi_sheet and total_rows and start >= total_rows:
            # One offset is shared across every sheet in a multi-sheet read,
            # so a sheet smaller than the requested offset would otherwise
            # render as a silent, unexplained empty table.
            parts.append(
                f"(Offset {offset} exceeds this sheet's {total_rows} rows; no rows shown.)"
            )
            continue
        # Window applied here, at render time, against the sparse map --
        # not by slicing a materialised prefix. A gap between real rows
        # wider than `limit` must not stall the continuation offset the
        # way a materialised-prefix length would (#1149 follow-ups).
        end = min(start + limit, total_rows)
        for idx in range(start + 1, end + 1):
            parts.append(f"{idx}\t" + "\t".join(rows.get(idx, [])))
        if end < total_rows:
            parts.append(
                f"(Showing rows {offset}-{end} of {total_rows}. Use offset={end + 1} to continue.)"
            )
    return "\n".join(parts)


@tool(
    name="write_file",
    description=(
        "Create a file, or replace the whole content of an existing one; parent "
        "directories are created as needed. Use it for new files and full rewrites. "
        "To change part of an existing file use edit_file (or apply_patch for several "
        "files at once) instead of resending the whole file. An existing file must "
        "have been read with read_file in this session first, and is refused if it "
        "changed on disk since, so an overwrite never discards content you have not seen."
    ),
    params={
        "path": {"type": "string", "description": "Absolute path to write to."},
        "content": {"type": "string", "description": "File content to write."},
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for writes outside the workspace.",
        },
    },
    required=["path", "content"],
)
@sandboxed(
    kind="fs.write",
    argv_factory=lambda a: ("fs.write", str(a.get("path", ""))),
    record_payload=False,
)
async def write_file(path: str, content: str, approval_id: str | None = None) -> str:
    p = _resolve_path(path)
    source = p.resolve()
    approval = await _gate_out_of_workspace_write("write_file", p, path, approval_id)
    if approval is not None:
        return json.dumps(approval)
    if p.is_file():
        _require_current_view("write_file", p, path)

    # Encode once and write the bytes: no newline translation (the content
    # is the sole authority on line endings, where write_text() would stamp
    # os.linesep onto every line), and the count reported is exactly what
    # reached the disk. len(content) was code points, which under-reported
    # every multibyte character -- 10 emoji as "10 bytes" for a 40-byte
    # file -- to callers comparing against byte budgets and limits.
    data = content.encode("utf-8")
    await _write_checked("write_file", source, data, path, parents=True)
    record_file_seen(p)
    record_workspace_file_write(p)
    _notify_memory_source_write(p)
    _notify_bootstrap_source_write(p)
    return f"Written {len(data)} bytes to {p}"


def _require_current_view(tool_name: str, p: Path, path: str) -> None:
    """Refuse to change a file the session has not read as it is now.

    ``SafeToolError`` so the instruction reaches the model: the remedy is one
    ``read_file`` call, and a generic failure would not say so.
    """
    state = staleness(p)
    if state == "unread":
        raise SafeToolError(
            f"{path} has not been read in this session; nothing was written. Read it with"
            f" read_file first, then retry {tool_name}."
        )
    if state == "changed":
        raise SafeToolError(
            f"{path} changed on disk since it was last read; nothing was written. Read it"
            f" again with read_file, then retry {tool_name} against the current content."
        )


def _read_raw_text(p: Path) -> str:
    """Read *p* with universal-newline translation off, so CRLF survives."""
    with os.fdopen(open_checked(p), encoding="utf-8", newline="") as handle:
        return handle.read()


_NEWLINE_RE = re.compile(r"\r\n|\r|\n")


def _dominant_newline(text: str) -> str:
    """Return the line ending a line inserted into *text* should use.

    Majority convention, first ending seen breaking a tie, ``"\n"`` when the
    text has no line ending at all — the same rule ``patch._detect_newline``
    applies to an added hunk line, extended to a lone ``"\r"`` because this
    tool also has to leave a CR-only file the way it found it.
    """
    crlf = text.count("\r\n")
    counts = {"\r\n": crlf, "\n": text.count("\n") - crlf, "\r": text.count("\r") - crlf}
    best = max(counts.values())
    if best == 0:
        return "\n"
    for found in _NEWLINE_RE.finditer(text):
        if counts[found.group()] == best:
            return found.group()
    return "\n"  # pragma: no cover — a leader exists, so the loop returns


def _normalise_newlines(raw: str) -> str:
    """Fold CRLF and lone CR to LF — what universal-newline mode showed before."""
    return raw.replace("\r\n", "\n").replace("\r", "\n")


def _splice_edit(
    raw: str, normalised: str, match: FuzzyMatchResult, new_text: str
) -> tuple[str, int, int]:
    """Apply *match* (found in *normalised*) to *raw*, keeping untouched endings.

    The matcher sees LF-only text because the model writes LF-separated
    old_text; its offsets are mapped back onto the raw text, so every line the
    edit did not name keeps its own ending byte-for-byte. The replacement
    takes the file's dominant convention.

    Returns the new raw text and the raw offsets, in it, of the first region
    written -- what the result shows back to the model.
    """
    newline = _dominant_newline(raw)
    if len(match.spans) == 1:
        ((start, end),) = match.spans
        # Read the replacement out of the matcher's result rather than using
        # new_text: a fuzzy strategy may have re-indented it to fit the file.
        replacement = match.updated[start : len(match.updated) - (len(normalised) - end)]
        pieces = [(start, end, replacement)]
    else:
        # Several regions only happen under replace_all, which matches exactly.
        pieces = [(start, end, new_text) for start, end in sorted(match.spans)]

    # Folding CRLF to LF drops one character per CRLF (a lone CR folds in
    # place), so a normalised offset is behind the raw one by the number of
    # CRLFs that precede it. Record the normalised index of each folded CRLF
    # and count them with bisect.
    folded = [m.start() - k for k, m in enumerate(re.finditer("\r\n", raw))]

    def to_raw(offset: int) -> int:
        return offset + bisect.bisect_left(folded, offset)

    out: list[str] = []
    cursor = 0
    written = 0
    first: tuple[int, int] | None = None
    for start, end, replacement in pieces:
        raw_start = to_raw(start)
        text = _NEWLINE_RE.sub(newline, replacement)
        out.append(raw[cursor:raw_start])
        written += raw_start - cursor
        if first is None:
            first = (written, written + len(text))
        out.append(text)
        written += len(text)
        cursor = to_raw(end)
    out.append(raw[cursor:])
    assert first is not None  # a match always has at least one span
    return "".join(out), first[0], first[1]


# Lines of the edited file shown back around the change, and the most of them.
_EDIT_SNIPPET_CONTEXT = 3
_EDIT_SNIPPET_MAX_LINES = 40


def _edit_snippet(updated: str, start: int, end: int, p: Path) -> str:
    """The edited region as ``read_file`` would number it, with a little context.

    Showing the result is what lets the model check an edit -- indentation, a
    fuzzy match that landed somewhere unexpected -- and chain the next one
    without re-reading the file.
    """
    lines = split_lines(updated)
    if not lines:
        return ""
    first = updated.count("\n", 0, start) + updated.count("\r", 0, start)
    first -= updated.count("\r\n", 0, start)
    span = updated[start:end]
    breaks = span.count("\n") + span.count("\r") - span.count("\r\n")
    # A span ending on a line break stops before the next line, not on it.
    touched = max(1, breaks if span.endswith(("\n", "\r")) else breaks + 1)
    lo = max(0, first - _EDIT_SNIPPET_CONTEXT)
    hi = min(len(lines), first + touched + _EDIT_SNIPPET_CONTEXT)
    cut = hi - lo > _EDIT_SNIPPET_MAX_LINES
    if cut:
        hi = lo + _EDIT_SNIPPET_MAX_LINES
    body = "".join(
        f"{number}\t{line.rstrip(chr(13) + chr(10))}\n"
        for number, line in enumerate(lines[lo:hi], start=lo + 1)
    )
    shown = redact_file_output(body, path=p).rstrip("\n")
    more = " (more changed lines follow)" if cut else ""
    return f"Lines {lo + 1}-{hi} now read{more}:\n{shown}"


def _locate_edit(
    original: str,
    old_text: str,
    new_text: str,
    *,
    path: str,
    replace_all: bool = False,
) -> FuzzyMatchResult:
    """Find *old_text* in *original*, tolerating whitespace and quote drift.

    Exact equality is tried first and costs nothing extra. The fallback chain
    only runs once exact has missed, so the common case is unchanged. Both
    failure modes keep the wording the model already knows, enriched with
    whatever the matcher learned -- and raise ``SafeToolError`` so that
    wording reaches the model: the failure envelope forwards only
    ``SafeToolUserMessage`` subclasses, and a plain ``ValueError`` arrived as
    "The tool received an invalid argument" with the line numbers and the
    closest-match hint discarded (#2888).
    """

    if replace_all:
        # Every occurrence is only safe to rewrite when each one is the text
        # the model sent: a similarity match applied file-wide is a guess
        # repeated. So replace_all matches exactly, or not at all.
        try:
            return fuzzy_find_and_replace(
                original, old_text, new_text, replace_all=True, strategies=("exact",)
            )
        except FuzzyMatchError as exc:
            raise SafeToolError(
                f"old_text not found in {path}. replace_all only matches the exact text;"
                " copy it from read_file output, or drop replace_all to edit one place."
            ) from exc

    try:
        return fuzzy_find_and_replace(original, old_text, new_text)
    except AmbiguousMatchError as exc:
        lines = ", ".join(str(line) for line in exc.lines)
        raise SafeToolError(
            f"old_text matches {exc.match_count} locations in {path} (lines {lines});"
            " add surrounding lines to old_text to pick one, or set replace_all=true"
            " to change every occurrence"
        ) from exc
    except EscapeDriftError as exc:
        literals = ", ".join(exc.literals)
        raise SafeToolError(
            f"old_text and new_text contain literal escape sequences ({literals}) that {path}"
            " does not; nothing was written. Resend both with real line breaks and quotes,"
            " exactly as the file holds them."
        ) from exc
    except FuzzyMatchError as exc:
        # The hint quotes real file lines back at the model, so it is a file-read
        # channel like any other and gets the same mask.
        hint = redact_file_output(exc.hint, path=path) if exc.hint else ""
        detail = f" Closest match: {hint}" if hint else ""
        raise SafeToolError(f"old_text not found in {path}.{detail}") from exc


@tool(
    name="edit_file",
    description=(
        "Change part of a file by replacing old_text with new_text. The preferred way"
        " to modify an existing file: send only the lines that change plus enough"
        " surrounding lines to make old_text unique. Read the file with read_file"
        " first -- an unread file, or one that changed on disk since it was read, is"
        " refused -- and copy old_text from it without the line-number prefix,"
        " keeping the file's indentation. Matching tolerates indentation, whitespace"
        " and smart-quote drift; text appearing more than once is rejected rather"
        " than guessed, unless replace_all is true (exact matches only, e.g. to"
        " rename a symbol within the file). The result shows the edited lines."
    ),
    params={
        "path": {"type": "string", "description": "Absolute path to the file to edit."},
        "old_text": {"type": "string", "description": "Text to find and replace."},
        "new_text": {"type": "string", "description": "Replacement text."},
        "replace_all": {
            "type": "boolean",
            "description": "Replace every exact occurrence of old_text (default false).",
        },
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for edits outside the workspace.",
        },
    },
    required=["path", "old_text", "new_text"],
)
@sandboxed(
    kind="fs.edit",
    argv_factory=lambda a: ("fs.edit", str(a.get("path", ""))),
    record_payload=False,
)
async def edit_file(
    path: str,
    old_text: str,
    new_text: str,
    approval_id: str | None = None,
    replace_all: bool = False,
) -> str:
    p = _resolve_path(path)
    # Resolved before the checks: a link found on it later is not the one checked.
    source = p.resolve()
    approval = await _gate_out_of_workspace_write("edit_file", p, path, approval_id)
    if approval is not None:
        return json.dumps(approval)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    _require_current_view("edit_file", p, path)

    loop = asyncio.get_running_loop()
    try:
        raw = await loop.run_in_executor(None, _read_raw_text, source)
    except PathChangedError as exc:
        raise SafeToolError(
            f"edit_file blocked: {path} changed while it was being read; nothing was written."
            " Read it again with read_file, then retry."
        ) from exc
    except UnicodeDecodeError as exc:
        raise SafeToolError(
            f"Cannot edit {path}: it is not valid UTF-8 text. Nothing was written."
        ) from exc
    # Match against LF-only text — old_text from a model is LF-separated and
    # would miss every multi-line edit on a CRLF file — then splice the result
    # back into the raw text so the file's own endings survive.
    original = _normalise_newlines(raw)

    # The matcher is the CPU-bound part of an edit, not the read or the write:
    # a miss on a large file sweeps every window in it. Run it in the same
    # executor so a slow match costs a worker thread, never the event loop.
    match = await loop.run_in_executor(
        None,
        functools.partial(
            _locate_edit, original, old_text, new_text, path=path, replace_all=replace_all
        ),
    )
    updated, shown_start, shown_end = _splice_edit(raw, original, match, new_text)

    await _write_checked("edit_file", source, updated.encode("utf-8"), path)
    record_file_seen(p)
    # Same bookkeeping as write_file / apply_patch: an edited deliverable is
    # still a workspace write, and artifact delivery only sees the ones recorded.
    record_workspace_file_write(p)
    _notify_memory_source_write(p)
    _notify_bootstrap_source_write(p)
    summary = f"replaced {len(old_text)} chars with {len(new_text)} chars"
    if len(match.spans) > 1:
        summary += f" at {len(match.spans)} locations (first shown)"
    snippet = _edit_snippet(updated, shown_start, shown_end, p)
    if snippet:
        summary += "\n" + snippet
    if match.strategy == "exact":
        return f"Edited {p}: {summary}"
    # Surface the fallback: an edit that landed via similarity deserves a
    # second look, and the operator log needs to show how often this happens.
    log.info(
        "tools.edit_file.fuzzy_match",
        strategy=match.strategy,
        path=str(p),
        match_count=match.match_count,
    )
    return f"Edited {p} [match={match.strategy}]: {summary}"


# The protected-path check costs about a millisecond an entry, so a folder of
# 30,000 files kept a thread busy for over half a minute.
LIST_DIR_MAX_ENTRIES = 5000


@tool(
    name="list_dir",
    concurrency="parallel",
    read_only=True,
    description="List directory contents with type and size.",
    params={
        "path": {"type": "string", "description": "Directory path to list."},
    },
    required=["path"],
)
async def list_dir(path: str) -> str:
    p = _resolve_path(path)
    blocked = _sensitive_access_block("list_dir", p, path)
    if blocked is not None:
        return json.dumps(blocked)
    _gate_workspace_strict_read("list_dir", p, path)
    if not p.exists():
        raise FileNotFoundError(f"Path not found: {path}")
    if not p.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")

    loop = asyncio.get_running_loop()
    strict_roots = _strict_read_roots()
    workspace_root = _workspace_root()

    def _list() -> list[str]:
        dirs: list[str] = []
        files: list[str] = []
        blocked_entries: list[str] = []
        with os.scandir(p) as found:
            # Folders first, so that one is not cut off behind thousands of files.
            by_kind = sorted(found, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name))
        for entry in map(Path, by_kind[:LIST_DIR_MAX_ENTRIES]):
            resolved = Path(os.path.realpath(entry))
            if strict_roots and not _is_within_any_root(resolved, strict_roots):
                blocked_entries.append(_outside_marker(str(entry), strict_roots))
                continue
            if _is_sensitive_access_path(resolved, workspace=workspace_root):
                continue
            if entry.is_dir():
                dirs.append(f"[dir]  {entry.name}/")
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    try:
                        size = entry.lstat().st_size
                    except OSError:
                        size = 0
                files.append(f"[file] {entry.name} ({size} bytes)")
        notes = []
        if len(by_kind) > LIST_DIR_MAX_ENTRIES:
            notes.append(
                f"(Looked at the first {LIST_DIR_MAX_ENTRIES} entries, folders and then files by"
                " name; there are more. Use glob_search with a part of the name, such as"
                " 'report*', to find one.)"
            )
        return dirs + files + blocked_entries + notes

    lines = await loop.run_in_executor(None, _list)
    if not lines:
        return f"{path}: (empty directory)"
    return "\n".join(lines)


GLOB_SEARCH_DEFAULT_MAX_RESULTS = 200
_GREP_OUTPUT_MODES = ("content", "files", "count")
_IGNORED_HINT = (
    " (version-control, dependency, cache and .gitignore'd paths were skipped;"
    " pass include_ignored=true to search them too)"
)


def _is_plain(part: str) -> bool:
    """Whether a component of a glob pattern names one entry, without a wildcard."""
    return not any(char in part for char in "*?[")


def _pattern_names_skipped_dir(pattern: str) -> bool:
    """True when a glob spells out a directory the search would otherwise skip."""
    from agentos.tools.search_ignore import ALWAYS_SKIPPED_DIRS

    return any(part in ALWAYS_SKIPPED_DIRS for part in re.split(r"[\\/]", pattern))


@tool(
    name="glob_search",
    concurrency="parallel",
    read_only=True,
    description=(
        "Find files by name with a glob pattern (e.g. '**/*.py', 'src/**/test_*.ts'). "
        "Use it to locate files when you know part of the name; use grep_search to "
        "find files by what they contain. Version-control, dependency and cache "
        "directories (.git, node_modules, virtualenvs, ...) and .gitignore'd paths "
        "are skipped unless include_ignored is true. Returns absolute paths, sorted."
    ),
    params={
        "pattern": {"type": "string", "description": "Glob pattern (e.g. '**/*.py')."},
        "path": {"type": "string", "description": "Base directory to search from (default: cwd)."},
        "max_results": {
            "type": "integer",
            "description": (
                f"Maximum number of paths to return (default {GLOB_SEARCH_DEFAULT_MAX_RESULTS})."
            ),
        },
        "include_ignored": {
            "type": "boolean",
            "description": "Also return paths in skipped and .gitignore'd directories.",
        },
    },
    required=["pattern"],
)
async def glob_search(
    pattern: str,
    path: str | None = None,
    max_results: int = GLOB_SEARCH_DEFAULT_MAX_RESULTS,
    include_ignored: bool = False,
) -> str:
    base = _resolve_base(path)
    blocked = _sensitive_access_block("glob_search", base, path or str(base))
    if blocked is not None:
        return json.dumps(blocked)
    _gate_workspace_strict_read("glob_search", base, path or str(base))
    # After the access gates, never before: a blocked path must report as
    # blocked rather than leak its existence through this error. "No matches"
    # for a path that is not there is not self-correcting -- the model reads
    # it as "the symbol does not exist" and stops looking.
    if not base.exists():
        raise FileNotFoundError(f"Path not found: {path or base}")

    strict_roots = _strict_read_roots()
    workspace_root = _workspace_root()

    normalized_pattern = pattern.lstrip("/\\") or "*"
    if strict_roots:
        # What a pattern names before its first wildcard is a path like any
        # other: refused outside the workspace, whether or not it exists.
        aimed = base.joinpath(*itertools.takewhile(_is_plain, PurePath(normalized_pattern).parts))
        _gate_workspace_strict_read("glob_search", aimed, str(aimed), shown=pattern)
    cap = max(1, max_results)
    matches: list[str] = []
    total = 0
    skipped = 0

    def take(found: list[tuple[str, bool]]) -> None:
        nonlocal total
        for name, blocked in found:
            if not blocked and _is_sensitive_access_path(
                Path(name).resolve(strict=False), workspace=workspace_root
            ):
                continue
            total += 1
            if total <= cap:
                matches.append(_outside_marker(name, strict_roots) if blocked else name)

    request = {
        "tool": "glob",
        "base": str(base),
        "pattern": normalized_pattern,
        # A pattern that names a skipped directory ('node_modules/foo/*.js') was
        # aimed there; filtering its own target out would answer "no files".
        "filtered": not include_ignored and not _pattern_names_skipped_dir(normalized_pattern),
        "roots": [str(root) for root in strict_roots],
    }
    loop = asyncio.get_running_loop()
    async with contextlib.aclosing(run_search(request)) as messages:
        async for message in messages:
            await loop.run_in_executor(None, take, message["paths"])
            skipped = message.get("skipped", 0)
    if not matches:
        hint = _IGNORED_HINT if skipped else ""
        return f"No files matched pattern '{pattern}' in {base}{hint}"
    if total > cap:
        matches.append(
            f"(Showing {cap} of {total} paths. Narrow the pattern or path, or raise max_results.)"
        )
    return "\n".join(matches)


@tool(
    name="grep_search",
    concurrency="parallel",
    read_only=True,
    description=(
        "Search file contents with a regular expression (Python 're' syntax), line by "
        "line. This is the way to find where something is defined or used: search for "
        "the symbol, then read_file around the reported line numbers. Version-control, "
        "dependency and cache directories (.git, node_modules, virtualenvs, ...) and "
        ".gitignore'd paths are skipped unless include_ignored is true. output_mode "
        "'content' (default) returns '<path>:<line>: <text>' per match, 'files' returns "
        "only the paths of files that match, 'count' returns '<path>: <matches>'. "
        "Start broad questions with 'files', then narrow with path or include."
    ),
    params={
        "pattern": {"type": "string", "description": "Regex pattern to search for."},
        "path": {"type": "string", "description": "File or directory to search (default: cwd)."},
        "include": {
            "type": "string",
            "description": (
                "Glob pattern to filter files, matched against the filename or the "
                "path relative to the search directory (e.g. '*.py', 'tests/*.py')."
            ),
        },
        "max_results": {
            "type": "integer",
            "description": (
                "Maximum number of matches (or files, in 'files' and 'count' modes) "
                "to return (default 100)."
            ),
        },
        "ignore_case": {"type": "boolean", "description": "Match case-insensitively."},
        "context": {
            "type": "integer",
            "description": (
                "Lines of context to show before and after each match, as "
                "'<path>-<line>- <text>' (content mode only, default 0)."
            ),
        },
        "output_mode": {
            "type": "string",
            "enum": list(_GREP_OUTPUT_MODES),
            "description": "What to return: 'content' (default), 'files' or 'count'.",
        },
        "include_ignored": {
            "type": "boolean",
            "description": "Also search skipped and .gitignore'd directories.",
        },
    },
    required=["pattern"],
)
async def grep_search(
    pattern: str,
    path: str | None = None,
    include: str | None = None,
    max_results: int = 100,
    ignore_case: bool = False,
    context: int = 0,
    output_mode: str = "content",
    include_ignored: bool = False,
) -> str:
    base = _resolve_base(path)
    blocked = _sensitive_access_block("grep_search", base, path or str(base))
    if blocked is not None:
        return json.dumps(blocked)
    _gate_workspace_strict_read("grep_search", base, path or str(base))
    # After the access gates, never before: a blocked path must report as
    # blocked rather than leak its existence through this error. "No matches"
    # for a path that is not there is not self-correcting -- the model reads
    # it as "the symbol does not exist" and stops looking.
    if not base.exists():
        raise FileNotFoundError(f"Path not found: {path or base}")
    if output_mode not in _GREP_OUTPUT_MODES:
        raise SafeToolError(
            f"Invalid output_mode '{output_mode}'; use one of: {', '.join(_GREP_OUTPUT_MODES)}"
        )

    strict_roots = _strict_read_roots()
    workspace_root = _workspace_root()
    cap = max(1, max_results)
    around = max(0, context) if output_mode == "content" else 0

    matches: list[str] = []
    # Entries that count against the cap: matches in content mode, files
    # otherwise. One past the cap is enough to know the list was cut.
    counted = 0
    skipped = 0

    def take(name: str, count: int, hits: list[int], lines: dict[int, str]) -> None:
        nonlocal counted
        fp = Path(name)
        # The protected-path check costs milliseconds per file (it resolves
        # every listed prefix), which over a whole tree was most of a
        # search's time. It gates what is disclosed, so it runs before
        # anything about this file -- a line, its name, a count -- is
        # reported, and only for the files that would report something.
        if _is_sensitive_access_path(fp.resolve(strict=False), workspace=workspace_root):
            return
        if output_mode != "content":
            counted += 1
            if counted <= cap:
                matches.append(name if output_mode == "files" else f"{name}: {count}")
            return

        def shown(index: int) -> str:
            return redact_file_output(lines[index], path=fp)

        last_printed = -1
        hit_set = set(hits)
        for hit in hits:
            counted += 1
            if counted > cap:
                return
            if not around:
                matches.append(f"{name}:{hit + 1}: {shown(hit)}")
                continue
            start = max(hit - around, last_printed + 1)
            end = hit + around
            if matches and start > last_printed + 1:
                matches.append("--")
            for index in range(start, end + 1):
                if index not in lines or (index in hit_set and index > hit):
                    # Past the last line, or a later match inside this one's
                    # trailing context, which is printed, and counted, on its
                    # own turn.
                    end = index - 1
                    break
                separator = ":" if index in hit_set else "-"
                matches.append(f"{name}{separator}{index + 1}{separator} {shown(index)}")
            last_printed = max(last_printed, end)

    request = {
        "tool": "grep",
        "base": str(base),
        "pattern": pattern,
        "ignore_case": bool(ignore_case),
        "include": include,
        "include_ignored": bool(include_ignored),
        "content": output_mode == "content",
        "wanted": cap,
        "around": around,
        "binary_suffixes": sorted(_BINARY_EXTENSIONS),
        "roots": [str(root) for root in strict_roots],
    }
    loop = asyncio.get_running_loop()
    async with contextlib.aclosing(run_search(request)) as messages:
        async for message in messages:
            if "blocked" in message:
                matches.append(_outside_marker(message["blocked"], strict_roots))
            elif "file" in message:
                found = (message["count"], message["hits"], dict(message["lines"]))
                await loop.run_in_executor(None, take, message["file"], *found)
                if counted > cap:
                    break
            else:
                skipped = message["skipped"]
    if not matches:
        hint = _IGNORED_HINT if skipped else ""
        return f"No matches for '{pattern}'{hint}"
    if counted > cap:
        unit = "matches" if output_mode == "content" else "files"
        matches.append(
            f"(Showing the first {cap} {unit}; there are more. Narrow the pattern, path or"
            " include, or raise max_results.)"
        )
    return "\n".join(matches)
