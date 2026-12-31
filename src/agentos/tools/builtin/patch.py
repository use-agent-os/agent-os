"""apply_patch built-in tool: applies structured patches to files."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import structlog

from agentos.gateway.approval_queue import approval_gate_refusal, denial_message
from agentos.identity.workspace import BOOTSTRAP_FILENAMES
from agentos.lines import split_lines, split_lines_keepends
from agentos.permission_modes import ActionClass, Verdict, decide
from agentos.redact import redact_file_output
from agentos.sandbox.integration import sandboxed
from agentos.tools.authority import approval_reaches_owner, mark_answer_offers, mark_owner_turn
from agentos.tools.path_aliases import resolve_workspace_alias
from agentos.tools.path_policy import reject_foreign_host_path
from agentos.tools.read_tracking import record_file_seen
from agentos.tools.registry import tool
from agentos.tools.types import (
    InteractionMode,
    SafeToolError,
    ToolError,
    UnsupportedSurfaceError,
    current_tool_context,
)
from agentos.tools.write_tracking import record_workspace_file_write
from agentos.util.checked_open import PathChangedError, open_checked

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class Hunk:
    old_start: int  # 1-indexed
    old_count: int
    new_start: int
    new_count: int
    lines: list[str] = field(default_factory=list)  # each line keeps its +/-/space prefix
    # False for a context-anchored hunk (``@@`` / ``@@ <anchor>``): it carries
    # no line numbers, and ``_locate_hunks`` fills them in from the file.
    located: bool = True
    anchor: str | None = None  # the text after ``@@``, a line to search past
    eof: bool = False  # followed by ``*** End of File``: must match at the end


@dataclass
class AddFile:
    path: str
    content: str  # final content (+ prefixes already stripped)


@dataclass
class UpdateFile:
    path: str
    hunks: list[Hunk] = field(default_factory=list)


@dataclass
class DeleteFile:
    path: str


PatchOp = AddFile | UpdateFile | DeleteFile


class PatchError(SafeToolError, ValueError):
    """A patch that cannot be parsed or applied, in words the model can act on.

    ``SafeToolError`` is what lets the text through: the failure envelope
    forwards a message only for ``SafeToolUserMessage`` subclasses, and every
    diagnostic here used to be a plain ``ValueError`` that reached the model as
    "The tool received an invalid argument" -- the marker, the offending line,
    the mismatched context all discarded, so the retry had nothing to correct
    against (#2977). Still a ``ValueError`` so callers that distinguish it from
    ``FileNotFoundError`` keep doing so.

    A message is either an authored literal, the model's own patch text, or --
    for a context mismatch, which quotes a line of the target file -- text that
    ``_plan_ops`` has passed through ``redact_file_output``.
    """


_BOOTSTRAP_SOURCE_FILENAMES = frozenset(BOOTSTRAP_FILENAMES)
_APPLY_PATCH_APPROVAL_TOOL = "apply_patch"
_APPLY_PATCH_APPROVAL_NAMESPACE = "exec"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _leading_ws(line: str) -> str:
    """The indentation *line* carries, as text."""
    return line[: len(line) - len(line.lstrip())]


def _marker_span(lines: list[str]) -> tuple[int, int]:
    """Indices of the ``*** Begin Patch`` / ``*** End Patch`` lines that delimit the body.

    Both markers used to be located by an independent scan from index 0, which
    picked the wrong line in two ways, each of them silent:

    * An ``*** End Patch`` quoted in a preamble -- a transcript the model echoed
      back, say -- came *before* the begin marker, so the body slice was empty
      and every operation in the real patch was dropped while the tool still
      reported success.
    * A patch that edits a line reading ``*** End Patch`` carries it as a hunk
      context line, ``" *** End Patch"``. Stripped, that equals the marker, so
      the body was cut mid-hunk and the rest of the patch went missing.

    So the end marker is searched for after the begin marker, and a line
    indented past it does not count. Every line of patch *content* carries a
    diff prefix -- ``" "``/``"+"``/``"-"`` in a hunk, ``"+"`` under
    ``*** Add File`` -- which puts it at least one column past the directive
    lines, so a marker that closes the block can never be mistaken for one
    quoted inside it.
    """
    start_idx = next(
        (i for i, ln in enumerate(lines) if ln.strip() == "*** Begin Patch"),
        None,
    )
    if start_idx is None:
        raise PatchError("Missing '*** Begin Patch' marker")

    indent = _leading_ws(lines[start_idx])
    end_idx = next(
        (
            i
            for i in range(start_idx + 1, len(lines))
            if lines[i].strip() == "*** End Patch" and len(_leading_ws(lines[i])) <= len(indent)
        ),
        None,
    )
    if end_idx is None:
        raise PatchError("Missing '*** End Patch' marker")
    return start_idx, end_idx


_SECTION_DIRECTIVES = ("*** Add File: ", "*** Update File: ", "*** Delete File: ")
_END_OF_FILE = "*** End of File"
_HUNK_FORMS = (
    "Open each hunk with '@@' (or '@@ <an existing line to search past>') and "
    "give the ' '/'-' lines exactly as the file has them, or with a numbered "
    "'@@@ -old_start,count +new_start,count @@@' header."
)


def _dedent_body(body: list[str]) -> list[str]:
    """Shift a patch body that sits indented as a block back to column 0.

    A patch quoted inside a Markdown list, blockquote or indented block carries
    the same indentation on every line, so no ``*** Add File:`` / ``*** Update
    File:`` / ``*** Delete File:`` directive matched and every operation was
    skipped. The block's column is the indentation of its first section
    directive -- every valid body opens with one, and every content line sits
    at least one column further right, behind its ``+``/``-``/``" "`` prefix.

    It is deliberately not the ``*** Begin Patch`` line's indentation: an
    opening marker that drifted right in front of a flush body still parses
    (see ``_marker_span``). Lines carrying the block indentation lose exactly
    that much, so indentation inside the patched code is kept. A
    whitespace-only line shorter than the block becomes a bare blank, which
    the parser already reads as an empty line. Any other line is left alone so
    the parser can still reject it rather than have it guessed into shape.
    """
    indent = next(
        (_leading_ws(line) for line in body if line.lstrip().startswith(_SECTION_DIRECTIVES)),
        "",
    )
    if not indent:
        return body
    return [
        line[len(indent) :] if line.startswith(indent) else ("" if not line.strip() else line)
        for line in body
    ]


def _parse_patch(patch_text: str) -> list[PatchOp]:
    """Parse patch text into a list of PatchOp objects.

    Newlines only, the same rule ``_updated_text`` applies to the file being
    patched. ``str.splitlines()`` also breaks on a form feed, a vertical tab,
    a lone ``\r``, NEL and U+2028/9, and a ``+`` line whose *content* carries
    one of those was cut in two here: the tail did not start with ``+``, so
    the block was rejected with "expected a '+' prefix" quoting a line the
    caller had in fact prefixed. The characters are invisible, so the error
    pointed nowhere and the same patch would be retried (#3570).

    A form feed is the conventional page break in a Python source, and a lone
    ``\r`` arrives in captured progress output and CSV exports -- content an
    agent writes through ``apply_patch`` routinely.
    """
    lines = split_lines(patch_text)

    # Trim to content between markers
    start_idx, end_idx = _marker_span(lines)
    body = _dedent_body(lines[start_idx + 1 : end_idx])

    ops: list[PatchOp] = []
    i = 0

    while i < len(body):
        line = body[i]

        if line.startswith("*** Add File: "):
            path = line[len("*** Add File: ") :].strip()
            i += 1
            content_lines: list[str] = []
            trailing_bare_blanks = 0
            while i < len(body) and not body[i].startswith("*** "):
                raw = body[i]
                if raw.startswith("+"):
                    content_lines.append(raw[1:])
                    trailing_bare_blanks = 0
                elif raw.strip() == "":
                    # Editors, log pipelines and most model output strip the
                    # lone "+" from an empty line, so a bare blank inside the
                    # block is an empty content line, not a line to skip.
                    content_lines.append("")
                    trailing_bare_blanks += 1
                else:
                    raise PatchError(
                        f"Invalid line in '*** Add File: {path}' block "
                        f"(expected a '+' prefix): {raw!r}"
                    )
                i += 1
            # Bare blanks that only separate the block from the next marker
            # are formatting, not content; an explicit "+" line is kept.
            if trailing_bare_blanks:
                del content_lines[-trailing_bare_blanks:]
            ops.append(AddFile(path=path, content="\n".join(content_lines)))

        elif line.startswith("*** Update File: "):
            path = line[len("*** Update File: ") :].strip()
            i += 1
            hunks: list[Hunk] = []
            while i < len(body) and (
                not body[i].startswith("*** ") or body[i].rstrip() == _END_OF_FILE
            ):
                hunk_line = body[i]
                if hunk_line.rstrip() == _END_OF_FILE:
                    if not hunks:
                        raise PatchError(
                            f"'{_END_OF_FILE}' in '*** Update File: {path}' block before any hunk"
                        )
                    hunks[-1].eof = True
                    i += 1
                    continue
                # The first hunk may open without a header, the way the
                # context-anchored format allows; any later one needs its '@@'.
                headerless = (
                    not hunks and hunk_line[:1] in (" ", "-", "+") and bool(hunk_line.strip())
                )
                if hunk_line.startswith("@@") or headerless:
                    if headerless:
                        hunk = Hunk(old_start=0, old_count=0, new_start=0, new_count=0)
                        hunk.located = False
                    else:
                        hunk = _parse_hunk_header(hunk_line)
                        i += 1
                    while (
                        i < len(body)
                        and not body[i].startswith("@@")
                        and not body[i].startswith("*** ")
                    ):
                        raw = body[i]
                        if raw and raw[0] not in (" ", "-", "+"):
                            # Same contract as the '*** Add File' block above:
                            # a line that doesn't start with a recognized
                            # hunk-line prefix is rejected here, not silently
                            # excluded from both the context check and the
                            # rebuilt content further down in _apply_hunk.
                            raise PatchError(
                                f"Invalid line in '*** Update File: {path}' hunk "
                                f"(expected a ' ', '-', or '+' prefix): {raw!r}"
                            )
                        hunk.lines.append(raw)
                        i += 1
                    _trim_trailing_separators(hunk)
                    hunks.append(hunk)
                elif hunk_line.strip() == "":
                    # A bare blank between the directive and its first hunk is
                    # formatting; blanks after a hunk belong to that hunk and
                    # were consumed above.
                    i += 1
                else:
                    # Skipping this line used to leave an update with no hunks,
                    # which was then "applied" by rewriting the file unchanged
                    # and reported as modified (#2837).
                    raise PatchError(
                        f"Invalid line in '*** Update File: {path}' block "
                        f"(expected an '@@' hunk header): {hunk_line!r}"
                    )
            if not hunks:
                raise PatchError(
                    f"No hunks found in '*** Update File: {path}' block: expected at "
                    f"least one hunk. {_HUNK_FORMS}"
                )
            ops.append(UpdateFile(path=path, hunks=hunks))

        elif line.startswith("*** Delete File: "):
            path = line[len("*** Delete File: ") :].strip()
            ops.append(DeleteFile(path=path))
            i += 1

        else:
            i += 1

    if not ops:
        # Loud, not "Applied patch: no changes": a patch that fails is retried,
        # one that reports success while dropping every operation is believed.
        raise PatchError(
            "No operations found between '*** Begin Patch' and '*** End Patch': "
            "expected a '*** Add File: <path>', '*** Update File: <path>' or "
            "'*** Delete File: <path>' line. Nothing was applied."
        )
    return ops


def _split_hunk_line(raw: str) -> tuple[str, str]:
    """Return ``(prefix, content)`` for one hunk line.

    Unified diffs write an empty context line as a bare ``""`` at least as
    often as ``" "`` -- editors, terminals, CI log pipelines and most model
    output strip the trailing space -- so an empty line is a context line
    whose content is empty, not a line to skip.
    """
    if not raw:
        return " ", ""
    return raw[0], raw[1:]


def _old_side_line_count(lines: list[str]) -> int:
    """Number of hunk lines that consume a line of the original file."""
    return sum(1 for raw in lines if _split_hunk_line(raw)[0] in (" ", "-"))


def _trim_trailing_separators(hunk: Hunk) -> None:
    """Drop blank lines that trail the hunk body but are not part of it.

    A bare ``""`` inside a hunk is a blank context line (see
    ``_split_hunk_line``), but a blank line that merely separates the hunk
    from the next ``@@@`` / ``***`` marker is formatting, not context. The
    header's old-side count tells the two apart: a trailing blank the count
    does not account for is a separator. A context-anchored hunk has no
    count, so every trailing bare blank is taken as a separator -- dropping
    one only trims context, keeping a spurious one fails the match.
    """
    if not hunk.located:
        while hunk.lines and hunk.lines[-1] == "":
            hunk.lines.pop()
        return
    while hunk.lines and hunk.lines[-1] == "" and _old_side_line_count(hunk.lines) > hunk.old_count:
        hunk.lines.pop()


# '@@@ -10,3 +10,4 @@@', and the unified-diff '@@ -10,3 +10,4 @@' (optionally
# followed by the section text git appends). The closing run must match the
# opening one.
_NUMBERED_HUNK_HEADER = re.compile(r"(@@@?)\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+\1(?!@)")


def _parse_hunk_header(header: str) -> Hunk:
    """Parse one hunk header.

    Two families are accepted:

    * numbered -- ``@@@ -old_start[,old_count] +new_start[,new_count] @@@``,
      or the same with ``@@`` as a unified diff writes it;
    * context-anchored -- a bare ``@@``, or ``@@ <line>`` naming an existing
      line to search past. This is the ``*** Begin Patch`` format as OpenAI's
      models write it, with no line numbers; ``_locate_hunks`` finds the hunk
      by its context and removed lines. Every patch a GPT model sent used to
      be refused on this line.
    """
    stripped = header.strip()
    m = _NUMBERED_HUNK_HEADER.match(stripped)
    if not m:
        if stripped == "@@@" or (stripped.startswith("@@") and not stripped.startswith("@@@")):
            anchor = "" if stripped == "@@@" else stripped[2:].strip()
            hunk = Hunk(old_start=0, old_count=0, new_start=0, new_count=0)
            hunk.located = False
            hunk.anchor = anchor or None
            return hunk
        raise PatchError(f"Invalid hunk header: {header!r}")
    old_start = int(m.group(2))
    old_count = int(m.group(3)) if m.group(3) is not None else (0 if old_start == 0 else 1)
    new_start = int(m.group(4))
    new_count = int(m.group(5)) if m.group(5) is not None else (0 if new_start == 0 else 1)
    return Hunk(
        old_start=old_start,
        old_count=old_count,
        new_start=new_start,
        new_count=new_count,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _default_patch_root() -> Path:
    ctx = current_tool_context.get()
    if ctx and ctx.workspace_dir:
        return Path(ctx.workspace_dir).expanduser().resolve()
    return Path.cwd().resolve()


#: Directories a patch may reach besides the patch root, for this call
#: (:func:`_chain_patch_roots`). Set by ``apply_patch``; empty everywhere else.
_extra_patch_roots: contextvars.ContextVar[tuple[Path, ...]] = contextvars.ContextVar(
    "apply_patch_extra_roots", default=()
)


def _chain_patch_roots() -> tuple[Path, ...]:
    """The project of the chain this turn belongs to (``tools.chain_workspace``).

    A team member's own workspace is its role folder; the files it was asked to
    patch are in the workspace of the agent that started the chain. A path
    there is outside this turn's workspace, so the gates below treat it as
    ``write_file`` does: it runs under ``bypass``, and asks or is refused
    otherwise.
    """
    from agentos.tools.chain_workspace import chain_workspace

    project = chain_workspace(current_tool_context.get())
    return (project,) if project is not None else ()


def _validate_path(path: str, root: Path | None = None) -> Path:
    """Resolve path and ensure it stays within the active patch root."""
    root = root if root is not None else _default_patch_root()
    reject_foreign_host_path(path, platform=os.name, workspace=root)
    raw = Path(path).expanduser()
    alias = resolve_workspace_alias(raw, root)
    if alias is not None:
        resolved = alias.resolve()
    else:
        resolved = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if (
        not resolved.is_relative_to(root)
        and not any(resolved.is_relative_to(extra) for extra in _extra_patch_roots.get())
        and not _owner_may_patch_outside()
    ):
        raise PatchError(f"Path traversal detected: {path!r} resolves outside patch root")
    return resolved


def _owner_may_patch_outside() -> bool:
    """Whether this turn may patch a file outside its patch root at all.

    A turn under the owner's permission mode may, like ``write_file``: the
    permission table then decides whether it asks. A turn the owner did not
    start stays confined to its root.
    """
    from agentos.tools.builtin.shell import _permission_mode

    return _permission_mode() is not None


def _memory_roots(root: Path) -> tuple[Path, ...]:
    """The patch root plus every memory root the filesystem tools know about."""
    from agentos.tools.builtin import filesystem

    roots = [root]
    for candidate in filesystem._memory_roots():
        if candidate not in roots:
            roots.append(candidate)
    return tuple(roots)


def _memory_source_rel_path(path: str, root: Path) -> str | None:
    # Delegate to the filesystem tool's classifier so USER.md, memory.md and a
    # memory_source_dir nested under the workspace refresh the snapshot the
    # same way they do through write_file / edit_file.
    from agentos.tools.builtin import filesystem

    resolved = _validate_path(path, root)
    return filesystem._memory_source_rel_path(resolved, roots=_memory_roots(root))


def _bootstrap_source_rel_path(path: str, root: Path) -> str | None:
    resolved = _validate_path(path, root)
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return None
    rel_path = rel.as_posix()
    if len(rel.parts) == 1 and rel_path in _BOOTSTRAP_SOURCE_FILENAMES:
        return rel_path
    return None


def _notify_memory_source_writes(ops: list[PatchOp], root: Path) -> None:
    ctx = current_tool_context.get()
    if ctx is None or ctx.on_memory_source_write is None:
        return

    seen: set[str] = set()
    for op in ops:
        rel = _memory_source_rel_path(op.path, root)
        if rel is None or rel in seen:
            continue
        seen.add(rel)
        ctx.on_memory_source_write(ctx.agent_id or "main", rel)


def _notify_bootstrap_source_writes(ops: list[PatchOp], root: Path) -> None:
    ctx = current_tool_context.get()
    if ctx is None or ctx.on_bootstrap_source_write is None:
        return

    seen: set[str] = set()
    for op in ops:
        rel = _bootstrap_source_rel_path(op.path, root)
        if rel is None or rel in seen:
            continue
        seen.add(rel)
        ctx.on_bootstrap_source_write(ctx.agent_id or "main", rel)


def _record_workspace_file_writes(ops: list[PatchOp], root: Path) -> None:
    for op in ops:
        if isinstance(op, (AddFile, UpdateFile)):
            record_workspace_file_write(_validate_path(op.path, root))


@dataclass(frozen=True)
class _PatchApprovalPlan:
    command: str
    args: dict[str, object]
    params: dict[str, object]
    warning: str


def _normalize_patch_text(patch: str) -> str:
    return patch.replace("\r\n", "\n").replace("\r", "\n")


def _patch_fingerprint(patch: str) -> str:
    normalized = _normalize_patch_text(patch)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _op_name(op: PatchOp) -> str:
    if isinstance(op, AddFile):
        return "add"
    if isinstance(op, UpdateFile):
        return "update"
    return "delete"


def _patch_approval_plan(
    patch: str,
    ops: list[PatchOp],
    root: Path,
) -> tuple[dict[str, object] | None, _PatchApprovalPlan | None]:
    """Return a hard block or a patch-level approval plan when one is needed."""

    from agentos.tools.authority import sandbox_requirement_unmet
    from agentos.tools.builtin import filesystem
    from agentos.tools.builtin.shell import _permission_mode
    from agentos.tools.write_policy import (
        match_workspace_write_deny,
        workspace_write_deny_block,
    )

    unmet = sandbox_requirement_unmet(current_tool_context.get())
    if unmet is not None:
        return {
            "status": "blocked",
            "reason": "sandbox_required",
            "tool": "apply_patch",
            "message": f"apply_patch blocked: {unmet}",
        }, None

    mode = _permission_mode()
    op_summary: list[dict[str, str]] = []
    # Paths the permission table says to ask about, with why.
    outside_paths: list[str] = []
    secret_paths: list[str] = []
    project_paths: list[str] = []
    workspace = filesystem._workspace_root()

    for op in ops:
        resolved = _validate_path(op.path, root)
        op_summary.append(
            {
                "op": _op_name(op),
                "path": op.path,
                "resolved_path": str(resolved),
            }
        )
        sensitive, _secret_class, secret_verdict = filesystem._protected_path(resolved, workspace)
        if sensitive is not None and secret_verdict is Verdict.DENY:
            return filesystem._protected_block("apply_patch", resolved, op.path, sensitive), None
        if secret_verdict is Verdict.ALLOW:
            sensitive = None

        try:
            filesystem._gate_workspace_lockdown_write("apply_patch", resolved, op.path)
        except ToolError as exc:
            return {
                "status": "blocked",
                "reason": "workspace_lockdown",
                "tool": "apply_patch",
                "path": op.path,
                "message": str(exc),
            }, None

        deny_match = match_workspace_write_deny(
            resolved,
            original_path=op.path,
            workspace=workspace,
        )
        if deny_match is not None:
            return workspace_write_deny_block("apply_patch", deny_match), None

        outside_workspace = filesystem._is_outside_workspace(resolved)
        memory_source_path = filesystem._memory_source_rel_path(resolved)
        if sensitive is not None:
            secret_paths.append(str(resolved))
        elif outside_workspace and memory_source_path is None:
            if decide(ActionClass.EDIT_OUTSIDE, mode) is not Verdict.ALLOW:
                outside_paths.append(str(resolved))
        elif decide(ActionClass.EDIT_PROJECT, mode) is not Verdict.ALLOW:
            project_paths.append(str(resolved))

    if not (outside_paths or secret_paths or project_paths):
        return None, None

    fingerprint = _patch_fingerprint(patch)
    command = f"apply_patch {fingerprint}"
    # Name the files, not just the workspace: the approval prompt shows this
    # line and a patch fingerprint, so without the targets the user is asked
    # to approve a hash. Mirrors the write_file gate's "(workspace): path".
    if secret_paths:
        warning = "apply_patch writes protected paths: " + ", ".join(secret_paths)
    elif outside_paths:
        targets = ", ".join(outside_paths)
        warning = (
            f"apply_patch writes outside active workspace ({workspace}): {targets}"
            if workspace is not None
            else f"apply_patch writes to absolute paths outside the active workspace: {targets}"
        )
    else:
        warning = "Ask mode: apply_patch changes " + ", ".join(project_paths)
    outside_paths = [*secret_paths, *outside_paths]
    args: dict[str, object] = {
        "fingerprint": fingerprint,
        "ops": op_summary,
        "outside_paths": outside_paths,
        "workspace": str(workspace) if workspace is not None else None,
        "patch_root": str(root),
        "patch_length": len(patch),
    }
    ctx = current_tool_context.get()
    params: dict[str, object] = {
        "toolName": _APPLY_PATCH_APPROVAL_TOOL,
        "command": command,
        "args": args,
        "warning": warning,
        "sessionKey": ctx.session_key if ctx is not None and ctx.session_key else "",
        "agent": ctx.agent_id if ctx is not None else "",
        "mode": "patch",
    }
    if mode is not None:
        # The mode the prompt was raised under (see shell's approval params).
        params["permissionMode"] = mode.value
    mark_owner_turn(params, ctx)
    # apply_patch reads no remembered intent back: every patch is asked about.
    mark_answer_offers(params, ctx, remembers=False)
    return None, _PatchApprovalPlan(command=command, args=args, params=params, warning=warning)


def _approval_payload(
    status: str,
    approval_id: str,
    plan: _PatchApprovalPlan,
    message: str,
) -> dict[str, object]:
    return {
        "status": status,
        "approval_id": approval_id,
        "command": plan.command,
        "warning": plan.warning,
        "outside_paths": plan.args.get("outside_paths", []),
        "ops": plan.args.get("ops", []),
        "workspace": plan.args.get("workspace"),
        "patch_root": plan.args.get("patch_root"),
        "message": message,
    }


def _validate_patch_approval(
    approval_id: str,
    plan: _PatchApprovalPlan,
) -> dict[str, object] | None:
    from agentos.gateway.approval_queue import get_approval_queue

    queue = get_approval_queue()
    try:
        entry = queue.get(approval_id)
    except KeyError as exc:
        raise ToolError(str(exc)) from exc
    if entry.namespace != _APPLY_PATCH_APPROVAL_NAMESPACE:
        raise ToolError(f"Approval does not belong to exec namespace: {approval_id}")
    if entry.params.get("toolName") != _APPLY_PATCH_APPROVAL_TOOL:
        raise ToolError(f"Approval does not belong to apply_patch: {approval_id}")
    if entry.params.get("command") != plan.command or entry.params.get("args") != plan.args:
        raise ToolError("Approval does not match the requested patch")
    refusal = approval_gate_refusal(entry.params)
    if refusal is not None:
        raise ToolError(refusal)
    if entry.consumed:
        raise ToolError(f"Approval already consumed: {approval_id}")
    if not entry.resolved:
        return _approval_payload(
            "approval_pending",
            approval_id,
            plan,
            "Approval is still pending. Ask the user to approve.",
        )
    if not entry.approved:
        return _approval_payload(
            "approval_denied",
            approval_id,
            plan,
            denial_message(entry.params, "Approval was denied."),
        )
    try:
        queue.consume(approval_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return None


def _request_patch_approval(plan: _PatchApprovalPlan) -> dict[str, object] | None:
    from agentos.gateway.approval_queue import get_approval_queue

    queue = get_approval_queue()
    settings = queue.get_settings()
    ctx = current_tool_context.get()
    if (
        settings.mode not in {"auto-approve", "auto-deny"}
        and ctx is not None
        and ctx.interaction_mode is InteractionMode.UNATTENDED
        and not approval_reaches_owner(ctx)
    ):
        # Like shell and write_file: an unattended run has no human to ask, and a
        # prompt it raised could be answered by whoever the run's chat lets press.
        # A subagent in a chain you started asks you (``approval_reaches_owner``).
        raise UnsupportedSurfaceError(
            "Tool 'apply_patch' requires human approval for this patch "
            f"({plan.warning}), but this run is unattended. Keep the patch inside "
            "the workspace, or apply it from an interactive surface."
        )
    approval_id = queue.request(
        namespace=_APPLY_PATCH_APPROVAL_NAMESPACE,
        params=plan.params,
    )
    if settings.mode == "auto-approve":
        queue.resolve(approval_id, True, resolved_by="policy")
        queue.consume(approval_id)
        return None
    if settings.mode == "auto-deny":
        queue.resolve(approval_id, False, resolved_by="policy")
        return _approval_payload(
            "approval_denied",
            approval_id,
            plan,
            "This patch was denied by the active approval policy.",
        )
    return _approval_payload(
        "approval_required",
        approval_id,
        plan,
        "Resolve this approval via exec.approval.resolve and retry with the returned approval_id.",
    )


def _gate_patch_ops(
    patch: str,
    ops: list[PatchOp],
    root: Path,
    approval_id: str | None,
) -> dict[str, object] | None:
    blocked, approval_plan = _patch_approval_plan(patch, ops, root)
    if blocked is not None:
        return blocked
    if approval_plan is None:
        return None
    if approval_id is not None:
        return _validate_patch_approval(approval_id, approval_plan)
    return _request_patch_approval(approval_plan)


# ---------------------------------------------------------------------------
# Apply operations
# ---------------------------------------------------------------------------


# A line is terminated by a newline, and by nothing else. This used to list
# every character str.splitlines() breaks on, which disagreed with the
# splitter below once that moved to newlines only: a last line ending in a
# form feed counted as terminated, so a hunk appending after it produced a
# file whose line count differed from read_file's. One rule, one place.
_LINE_BOUNDARIES = ("\n",)


def _detect_newline(file_lines: list[str]) -> str:
    """Return the line ending an added line should use for this file.

    Picks the majority convention and breaks a tie with the first ending seen,
    so a mixed-ending file keeps whichever style already dominates it. A file
    with no line ending at all falls back to ``"\n"``.
    """
    crlf = sum(1 for line in file_lines if line.endswith("\r\n"))
    lf = sum(1 for line in file_lines if line.endswith("\n") and not line.endswith("\r\n"))
    if crlf == lf:
        for line in file_lines:
            if line.endswith("\r\n"):
                return "\r\n"
            if line.endswith("\n"):
                return "\n"
        return "\n"
    return "\r\n" if crlf > lf else "\n"


def _apply_hunk(file_lines: list[str], hunk: Hunk, newline: str = "\n") -> list[str]:
    """Apply a single hunk to file_lines (0-indexed list of lines with newlines).

    ``newline`` is the line ending given to added lines; context and untouched
    lines are copied verbatim so their own endings survive.

    Returns the new list of lines.
    """
    # old_start is 1-indexed; convert to 0-indexed. A hunk that prepends to
    # the file is spelled ``@@@ -0,0 +1,N @@@`` — a shape _parse_hunk_header
    # explicitly accepts — and 0 - 1 = -1 would splice against the *end* of
    # the list, inserting the new lines before the last one instead of the
    # first. Clamp so a zero start means "before line 1".
    pos = max(hunk.old_start - 1, 0)
    result = list(file_lines)

    # The context check below only bounds a hunk that has context or deleted
    # lines; a pure-addition hunk starting past the end was spliced at EOF and
    # reported as applied (#2632). ``len + 1`` -- right after the last line --
    # is the last valid start, and ``0``/``1`` on an empty file stay valid.
    if pos > len(result):
        raise PatchError(
            f"Hunk start line {hunk.old_start} exceeds file length ({len(result)} lines)"
        )

    # Verify context and deleted lines match
    check_pos = pos
    for raw in hunk.lines:
        prefix, content = _split_hunk_line(raw)
        if prefix in (" ", "-"):
            if check_pos >= len(result):
                raise PatchError(f"Hunk context/delete at line {check_pos + 1} exceeds file length")
            actual = result[check_pos].rstrip("\r\n")
            expected = content.rstrip("\r\n")
            if actual != expected:
                # ``actual`` is a line of the target file; _plan_ops masks the
                # message before it can leave as a PatchError.
                raise PatchError(
                    f"Context mismatch at line {check_pos + 1}: "
                    f"expected {expected!r}, got {actual!r}"
                )
            check_pos += 1

    # Now build new lines
    new_lines: list[str] = []
    src_pos = pos
    for raw in hunk.lines:
        prefix, content = _split_hunk_line(raw)
        if prefix == " ":
            new_lines.append(result[src_pos])
            src_pos += 1
        elif prefix == "-":
            src_pos += 1  # skip (delete)
        elif prefix == "+":
            # Added lines take the file's own line ending, not a hardcoded \n.
            new_lines.append(content.rstrip("\r\n") + newline)

    # Splice by what the body actually consumed, not by the header's count.
    #
    # ``src_pos`` has just walked the body one old-side line at a time, and
    # every one of those lines was context-matched against the file above. The
    # header's ``old_count`` is a second, unverified opinion about the same
    # number, and the format lets a writer omit it (``@@@ -2 +2 @@@`` defaults
    # to 1) or simply miscount it. When the two disagreed the splice replaced a
    # different span than the body described, silently: too small a count wrote
    # the tail back a second time, too large a one deleted lines the hunk never
    # mentioned -- and either way the tool reported success (Issue #2224).
    #
    # Reusing ``src_pos`` rather than recounting keeps the splice and the
    # rebuild reading from one traversal, so they cannot drift apart if the
    # body ever grows another line prefix.
    return result[:pos] + new_lines + result[src_pos:]


def _find_block(text: list[str], block: list[str], start: int) -> int | None:
    """First index at or after *start* where *block* occurs in *text*."""
    first = block[0]
    for pos in range(start, len(text) - len(block) + 1):
        if text[pos] == first and text[pos : pos + len(block)] == block:
            return pos
    return None


def _locate_hunks(file_lines: list[str], hunks: list[Hunk]) -> list[Hunk]:
    """Give every context-anchored hunk the line numbers ``_apply_hunk`` needs.

    Hunks are located in patch order against the original file, each search
    starting where the previous hunk ended, so repeated snippets resolve to
    successive occurrences. An ``@@ <anchor>`` hunk first finds the anchor line
    (compared stripped, since it only steers the search) and matches after it.
    The context and removed lines themselves must match the file exactly --
    ``_apply_hunk`` checks them again against the resolved position.

    A hunk with nothing to match -- only ``+`` lines -- goes right after its
    anchor line, or at the end of the file when it has none.
    """
    text = [line.rstrip("\r\n") for line in file_lines]
    cursor = 0
    located: list[Hunk] = []
    for hunk in hunks:
        old = [
            content.rstrip("\r\n")
            for prefix, content in map(_split_hunk_line, hunk.lines)
            if prefix in (" ", "-")
        ]
        if hunk.located:
            located.append(hunk)
            cursor = max(cursor, hunk.old_start - 1 + len(old))
            continue
        start = cursor
        if hunk.anchor is not None:
            anchor = hunk.anchor.strip()
            found = next(
                (n for n in range(cursor, len(text)) if text[n].strip() == anchor),
                None,
            )
            if found is None:
                raise PatchError(f"Anchor line not found: '@@ {hunk.anchor}'")
            start = found + 1
        if not old:
            pos = start if hunk.anchor is not None and not hunk.eof else len(text)
        elif hunk.eof:
            tail = len(text) - len(old)
            pos = tail if tail >= start and text[tail:] == old else -1
            if pos < 0:
                raise PatchError(
                    f"Hunk marked '{_END_OF_FILE}' does not match the last "
                    f"{len(old)} line(s) of the file; its first line is {old[0]!r}"
                )
        else:
            match = _find_block(text, old, start)
            if match is None:
                where = f" after '@@ {hunk.anchor}'" if hunk.anchor is not None else ""
                raise PatchError(
                    f"Hunk context not found{where}: no run of {len(old)} line(s) "
                    f"starting with {old[0]!r} matches the file exactly. Re-read the "
                    "file and copy the ' ' and '-' lines verbatim."
                )
            pos = match
        cursor = pos + len(old)
        new_count = sum(1 for raw in hunk.lines if _split_hunk_line(raw)[0] in (" ", "+"))
        located.append(
            replace(
                hunk,
                old_start=pos + 1,
                old_count=len(old),
                new_start=pos + 1,
                new_count=new_count,
                located=True,
            )
        )
    return located


def _updated_text(text: str, hunks: list[Hunk]) -> str:
    """Return *text* with every hunk applied, without touching the filesystem."""
    # Newlines only. `str.splitlines()` also breaks on \f, a lone \r, \x85 and
    # the rest of _LINE_BOUNDARIES, but a hunk header counts the lines `git
    # diff` counted -- newline-terminated ones. Splitting on the wider set
    # shifted every line after the first such character against the header, so
    # a correct patch was rejected with a context mismatch, or spliced at the
    # wrong offset when the shifted context happened to match.
    lines = split_lines_keepends(text)
    newline = _detect_newline(lines)
    hunks = _locate_hunks(lines, hunks)
    # Apply hunks in reverse order so earlier line numbers stay valid. Two
    # hunks can share a start -- a pure addition after an anchor line, then a
    # hunk whose context begins right there -- and the later one must go first
    # or it would be matched against the lines the earlier one inserted.
    order = sorted(range(len(hunks)), key=lambda n: (hunks[n].old_start, n), reverse=True)
    for n in order:
        lines = _apply_hunk(lines, hunks[n], newline)
    # Only the last line may go without a terminator. Context lines are copied
    # verbatim, so a file whose last line had none keeps it that way even once
    # a hunk has appended after it — and the next line lands on the same line.
    # Terminate any such line that is no longer last; one that still is stays
    # as it was, since the format has no "\ No newline at end of file" marker
    # to say otherwise.
    for index in range(len(lines) - 1):
        if not lines[index].endswith(_LINE_BOUNDARIES):
            lines[index] += newline
    return "".join(lines)


@dataclass
class _StagedOp:
    """One fully resolved operation, ready to be written verbatim."""

    label: str  # "Add File: path" — names the op in any failure message
    path: Path
    content: str | None  # None means "delete this path"


def _op_label(op: PatchOp) -> str:
    if isinstance(op, AddFile):
        return f"Add File: {op.path}"
    if isinstance(op, UpdateFile):
        return f"Update File: {op.path}"
    return f"Delete File: {op.path}"


def _path_changed_error(label: str) -> SafeToolError:
    return SafeToolError(
        f"{label} changed while it was being read; nothing was written."
        " Read it again with read_file, then retry the patch."
    )


def _plan_ops(
    ops: list[PatchOp], root: Path | None = None
) -> tuple[list[_StagedOp], tuple[int, int, int]]:
    """Resolve and dry-run every operation in memory.

    Nothing is written here, so a patch whose third op has a bad context is
    rejected before its first op reaches disk. ``pending`` carries the state
    an earlier op in the same patch would have produced, so an ``Add`` followed
    by an ``Update`` of the same file still composes the way sequential
    application did.
    """
    staged: list[_StagedOp] = []
    pending: dict[Path, str | None] = {}
    added = modified = deleted = 0

    def _will_exist(resolved: Path) -> bool:
        """Whether the path exists once the ops before this one have run."""
        if resolved in pending:
            return pending[resolved] is not None
        return resolved.exists()

    for op in ops:
        label = _op_label(op)
        try:
            resolved = _validate_path(op.path, root)
            content: str | None
            if isinstance(op, AddFile):
                if _will_exist(resolved):
                    raise FileExistsError(f"File already exists: {op.path}")
                content = op.content
                added += 1
            elif isinstance(op, UpdateFile):
                if not _will_exist(resolved):
                    raise FileNotFoundError(f"File not found for update: {op.path}")
                # Only an update needs the text; an add/delete of a file this
                # tool never decodes must not start failing on bad UTF-8.
                current = pending.get(resolved) if resolved in pending else None
                if current is None:
                    # newline="" disables universal-newline translation so a
                    # CRLF file arrives with its \r intact; read_text() would
                    # fold every ending to \n and the write below would then
                    # re-emit os.linesep on every line of the file.
                    with os.fdopen(open_checked(resolved), encoding="utf-8", newline="") as handle:
                        current = handle.read()
                content = _updated_text(current, op.hunks)
                modified += 1
            else:
                if not _will_exist(resolved):
                    raise FileNotFoundError(f"File not found for deletion: {op.path}")
                content = None
                deleted += 1
        except UnicodeDecodeError as exc:
            raise PatchError(
                f"{label}: Cannot patch the file: it is not valid UTF-8 text. Nothing was written."
            ) from exc
        except PatchError as exc:
            # Say which op failed, and mask the message the way every file-read
            # surface is masked: a context mismatch quotes the line the file
            # actually holds, and that line can be a credential.
            raise PatchError(f"{label}: {redact_file_output(str(exc), path=op.path)}") from exc
        except ToolError:
            raise
        except PathChangedError as exc:
            raise _path_changed_error(label) from exc
        except (OSError, ValueError) as exc:
            # Keep the exception type — callers and tests distinguish
            # FileNotFoundError from ValueError — but say which op failed.
            raise type(exc)(f"{label}: {exc}") from exc

        staged.append(_StagedOp(label=label, path=resolved, content=content))
        pending[resolved] = content

    return staged, (added, modified, deleted)


def _missing_ancestors(path: Path) -> list[Path]:
    """Directories that would have to be created for *path* to be writable."""
    created: list[Path] = []
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        created.append(parent)
        parent = parent.parent
    return created


def _read_backup(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    with os.fdopen(open_checked(path), "rb") as handle:
        return handle.read()


def _commit_staged(staged: list[_StagedOp]) -> None:
    """Write every staged op, restoring the originals if any write fails.

    Planning has already ruled out the predictable failures; this rollback
    covers what it cannot see — a permission change, a full disk, a path that
    became a directory between plan and commit.
    """
    backups: dict[Path, bytes | None] = {}
    new_dirs: list[Path] = []
    current: _StagedOp | None = None
    try:
        for item in staged:
            current = item
            if item.path not in backups:
                backups[item.path] = _read_backup(item.path)
            if item.content is None:
                item.path.unlink()
                continue
            new_dirs.extend(reversed(_missing_ancestors(item.path)))
            item.path.parent.mkdir(parents=True, exist_ok=True)
            # newline="" so the staged text is the sole authority on line
            # endings: an update keeps the file's own convention and an add
            # keeps the patch's, instead of both being rewritten to os.linesep.
            with item.path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(item.content)
    except OSError as exc:
        _restore(backups, new_dirs)
        label = current.label if current is not None else "patch"
        if isinstance(exc, PathChangedError):
            raise _path_changed_error(label) from exc
        raise type(exc)(f"{label}: {exc}") from exc


def _restore(backups: dict[Path, bytes | None], new_dirs: list[Path]) -> None:
    """Best-effort undo of a partially committed batch."""
    for path, original in backups.items():
        try:
            if original is None:
                if path.is_file():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(original)
        except OSError:  # pragma: no cover - rollback is best effort
            log.warning("patch.rollback_failed", path=str(path))
    for directory in reversed(new_dirs):
        try:
            directory.rmdir()
        except OSError:  # non-empty or already gone — leave it
            break


def _apply_ops(ops: list[PatchOp], root: Path | None = None) -> tuple[int, int, int]:
    """Execute all patch operations atomically.

    Every operation is resolved and dry-run first, so a failure anywhere in
    the batch leaves the workspace untouched — and, because the exception is
    raised before ``apply_patch``'s post-write hooks are skipped, the runtime's
    view of the filesystem cannot drift from what is actually on disk.

    Returns (added, modified, deleted) counts.
    """
    staged, counts = _plan_ops(ops, root)
    _commit_staged(staged)
    return counts


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------


@tool(
    name="apply_patch",
    description=(
        "Apply a structured patch to files. Supports adding, modifying, and deleting files "
        "using Begin Patch / End Patch markers. Use it for a change that spans several "
        "files or several places in one file: the whole patch applies or none of it does. "
        "For one small change in one file, edit_file is simpler."
    ),
    params={
        "patch": {
            "type": "string",
            "description": (
                "Patch text in Begin Patch format. "
                "Use '*** Begin Patch' / '*** End Patch' markers. "
                "Sections: '*** Add File: path' (every line prefixed '+'), "
                "'*** Update File: path' with hunks, '*** Delete File: path'. "
                "A hunk opens with '@@' (or '@@ <an existing line to search past>') "
                "and holds ' ' context, '-' removed and '+' added lines; context and "
                "removed lines must match the file exactly. A numbered "
                "'@@@ -old_start,count +new_start,count @@@' header also works."
            ),
        },
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for patch writes outside the workspace.",
        },
    },
    required=["patch"],
)
@sandboxed(
    kind="patch.apply",
    argv_factory=lambda a: ("patch.apply", str(len(a.get("patch", "") or ""))),
    record_payload=False,
)
async def apply_patch(patch: str, approval_id: str | None = None) -> str:
    loop = asyncio.get_running_loop()
    root = _default_patch_root()
    ops = _parse_patch(patch)
    _extra_patch_roots.set(_chain_patch_roots())
    blocked = _gate_patch_ops(patch, ops, root, approval_id)
    if blocked is not None:
        return json.dumps(blocked, ensure_ascii=False)

    def _run() -> tuple[int, int, int]:
        return _apply_ops(ops, root)

    # The worker thread sees this call's extra roots through a copy of its context.
    added, modified, deleted = await loop.run_in_executor(
        None, contextvars.copy_context().run, _run
    )
    _record_workspace_file_writes(ops, root)
    # A patched file is one the session now knows the content of, so a
    # follow-up edit_file does not have to re-read it.
    for op in ops:
        if isinstance(op, (AddFile, UpdateFile)):
            record_file_seen(_validate_path(op.path, root))
    _notify_memory_source_writes(ops, root)
    _notify_bootstrap_source_writes(ops, root)
    parts = []
    if added:
        parts.append(f"{added} file(s) added")
    if modified:
        parts.append(f"{modified} file(s) modified")
    if deleted:
        parts.append(f"{deleted} file(s) deleted")
    summary = ", ".join(parts) if parts else "no changes"
    return f"Applied patch: {summary}"
