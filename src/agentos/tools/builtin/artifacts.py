"""Explicit generated-artifact publication tool."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
from difflib import SequenceMatcher
from pathlib import Path

from agentos.artifacts import (
    DEFAULT_ARTIFACT_DISK_BUDGET_BYTES,
    DEFAULT_ARTIFACT_MAX_BYTES,
    ArtifactBudgetError,
    ArtifactStore,
    artifact_payload,
)
from agentos.tools.path_aliases import resolve_workspace_alias
from agentos.tools.path_policy import reject_foreign_host_path
from agentos.tools.registry import tool
from agentos.tools.types import (
    CallerKind,
    SafeToolError,
    ToolContext,
    ToolError,
    current_tool_context,
)
from agentos.util.checked_open import PathChangedError, open_checked

_MAX_MISSING_FILE_CANDIDATES = 5
_MAX_MISSING_FILE_SCAN = 2000


def _normalized_filename(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _artifact_candidate_paths(
    workspace: Path,
    requested: Path,
    *,
    limit: int = _MAX_MISSING_FILE_CANDIDATES,
    max_scan: int = _MAX_MISSING_FILE_SCAN,
) -> list[str]:
    requested_name = requested.name
    if not requested_name:
        return []
    requested_norm = _normalized_filename(requested_name)
    requested_suffix = requested.suffix.lower()
    scored: list[tuple[float, str]] = []
    scanned = 0
    for candidate in workspace.rglob("*"):
        scanned += 1
        if scanned > max_scan:
            break
        if not candidate.is_file():
            continue
        candidate_name = candidate.name
        candidate_norm = _normalized_filename(candidate_name)
        score = 0.0
        if candidate_name == requested_name:
            score = 1.0
        elif candidate_name.lower() == requested_name.lower():
            score = 0.95
        elif requested_norm and candidate_norm == requested_norm:
            score = 0.9
        elif requested_suffix and candidate.suffix.lower() == requested_suffix:
            score = SequenceMatcher(None, requested_norm, candidate_norm).ratio()
        if score < 0.55:
            continue
        rel = candidate.relative_to(workspace).as_posix()
        scored.append((score, rel))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [path for _, path in scored[:limit]]


def _missing_artifact_error(path: str, workspace: Path, target: Path) -> ToolError:
    candidates = _artifact_candidate_paths(workspace, Path(path))
    details = [
        f"artifact file not found: {path}",
        f"active workspace: {workspace}",
        f"resolved path: {target}",
    ]
    if candidates:
        details.append("candidate files: " + ", ".join(candidates))
    else:
        details.append("candidate files: none found")
    return ToolError(". ".join(details))


def _read_artifact_file(target: Path, max_bytes: int) -> bytes:
    """The bytes of the checked *target*, refused by its size before it is read.

    Read once, so the bytes that are hashed are the ones that are stored.
    """
    with os.fdopen(open_checked(target), "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        # One byte more, so a file that grows meanwhile is refused, not cut.
        payload = b"" if size > max_bytes else handle.read(max_bytes + 1)
    size = max(size, len(payload))
    if size > max_bytes:
        raise ArtifactBudgetError(f"artifact exceeds per-file budget ({size} > {max_bytes})")
    return payload


def _should_expose_local_path(ctx: ToolContext) -> bool:
    return ctx.caller_kind in {CallerKind.CLI, CallerKind.WEB}


def _llm_artifact_payload(
    payload: dict[str, object],
    *,
    ctx: ToolContext,
    workspace: Path,
    target: Path,
) -> dict[str, object]:
    llm_artifact = {k: v for k, v in payload.items() if k != "download_url"}
    if _should_expose_local_path(ctx):
        workspace_path = target.relative_to(workspace).as_posix()
        llm_artifact["workspace_path"] = workspace_path
        llm_artifact["local_path"] = str(target)
    return llm_artifact


def _publish_note(ctx: ToolContext, *, already_published: bool = False) -> str:
    final_response = (
        "Do not run more tools for this deliverable unless the user explicitly "
        "asked for another file or a specific verification step. Send the final response now."
    )
    if _should_expose_local_path(ctx):
        prefix = (
            "This file is already registered for the current surface in this turn. "
            if already_published
            else "The user already sees a clickable download button rendered by the UI. "
        )
        return (
            prefix
            + "Do not include any artifact URL in your reply. "
            + "Mention the local_path as the local entry path when the user needs to open "
            + f"the generated file on this machine. {final_response}"
        )
    if already_published:
        return (
            "This file is already registered for the current surface in this turn. "
            "Do not call publish_artifact again for the same file; just confirm it is ready. "
            + final_response
        )
    return (
        "The active surface handles artifact download or native channel delivery. "
        f"Do not include any URL in your reply. {final_response}"
    )


def _publish_artifact_metadata(
    *,
    target: Path,
    name: str | None,
    mime: str | None,
) -> tuple[str, str]:
    artifact_name = (name or target.name).strip() or target.name
    if name and not Path(artifact_name).suffix and target.suffix:
        artifact_name = f"{artifact_name}{target.suffix}"

    if mime:
        artifact_mime = mime.strip()
    else:
        target_mime = mimetypes.guess_type(target.name)[0]
        artifact_name_mime = mimetypes.guess_type(artifact_name)[0]
        artifact_mime = target_mime or artifact_name_mime or ""
        if target_mime == "application/octet-stream" and artifact_name_mime:
            artifact_mime = artifact_name_mime
    if not artifact_mime:
        artifact_mime = "application/octet-stream"
    return artifact_name, artifact_mime


@tool(
    name="publish_artifact",
    description=(
        "Register an existing workspace file as a generated artifact for the current surface. "
        "Only files inside the active workspace are allowed. "
        "The active surface handles download chips or native channel delivery; do not include "
        "any URL in your reply — just confirm the file is ready."
    ),
    params={
        "path": {
            "type": "string",
            "description": "Workspace-relative or in-workspace absolute path to publish.",
        },
        "name": {
            "type": "string",
            "description": "Optional download filename. Defaults to the source filename.",
        },
        "mime": {
            "type": "string",
            "description": "Optional MIME type. Defaults to a filename guess.",
        },
    },
    required=["path"],
)
async def publish_artifact(
    path: str,
    name: str | None = None,
    mime: str | None = None,
) -> str:
    ctx = current_tool_context.get()
    if ctx is None:
        raise ToolError("publish_artifact requires tool context")
    if not ctx.workspace_dir:
        raise ToolError("publish_artifact requires an active workspace")
    if not ctx.artifact_media_root:
        raise ToolError("artifact storage is not configured for this turn")
    if not ctx.artifact_session_id or not ctx.session_key:
        raise ToolError("artifact session scope is not configured for this turn")

    workspace = Path(ctx.workspace_dir).resolve()
    reject_foreign_host_path(path, platform=os.name, workspace=workspace)
    raw_path = Path(path)
    alias_target = resolve_workspace_alias(raw_path, workspace)
    target = (
        alias_target or (raw_path if raw_path.is_absolute() else workspace / raw_path)
    ).resolve()
    try:
        target.relative_to(workspace)
    except ValueError as exc:
        raise ToolError(f"artifact path is outside workspace: {path}") from exc
    from agentos.tools.builtin.filesystem import _path_changed_error, _sensitive_access_block

    # This tool has no prompt of its own, so like the media tools it refuses
    # what read_file would ask about. Raised, so a command's marker reports it.
    blocked = _sensitive_access_block("publish_artifact", target, path)
    if blocked is not None:
        raise SafeToolError(str(blocked["message"]))
    if not target.exists():
        raise _missing_artifact_error(path, workspace, target)
    if not target.is_file():
        raise ToolError(f"artifact path is not a file: {path}")

    max_bytes = (
        ctx.artifact_max_bytes if ctx.artifact_max_bytes is not None else DEFAULT_ARTIFACT_MAX_BYTES
    )
    try:
        content = _read_artifact_file(target, max_bytes)
    except ArtifactBudgetError as exc:
        raise ToolError(str(exc)) from exc
    except PathChangedError as exc:
        raise _path_changed_error("publish_artifact", path) from exc
    target_sha256 = hashlib.sha256(content).hexdigest()
    artifact_name, artifact_mime = _publish_artifact_metadata(
        target=target,
        name=name,
        mime=mime,
    )
    for published in reversed(ctx.published_artifacts):
        # A deliverable is identified by what it *is*, not by its bytes. On
        # sha256 alone, two distinct files with identical content — a template
        # and the copy made from it, three stub reports from one generator —
        # collapsed into one: the second publish returned already_published
        # carrying the *first* file's id and name, and was never registered,
        # so nothing downstream could deliver it (#1793).
        #
        # ArtifactStore.find_existing_ref, one layer down, keys on
        # (sha256, name, mime). The entry cached here carries no record of the
        # file it came from, so the name is matched against either the name
        # this call asks for or the source file's own basename: re-publishing
        # the *same* file under a friendlier display name is one deliverable,
        # which test_publish_artifact_tool_is_idempotent_for_existing_turn_artifact
        # pins. Two different files can still both be published.
        #
        # A miss here is cheap: find_existing_ref below is authoritative and
        # still answers already_published, so this check stays conservative.
        if published.get("sha256") != target_sha256:
            continue
        if published.get("name") not in {artifact_name, target.name}:
            continue
        if published.get("mime") != artifact_mime:
            continue
        llm_artifact = _llm_artifact_payload(
            published,
            ctx=ctx,
            workspace=workspace,
            target=target,
        )
        return json.dumps(
            {
                "status": "already_published",
                "artifact": llm_artifact,
                "note": _publish_note(ctx, already_published=True),
            },
            ensure_ascii=False,
        )

    store = ArtifactStore(ctx.artifact_media_root)
    existing = store.find_existing_ref(
        session_id=ctx.artifact_session_id,
        session_key=ctx.session_key,
        sha256=target_sha256,
        name=artifact_name,
        mime=artifact_mime,
    )
    if existing is not None:
        payload = artifact_payload(existing)
        if not any(item.get("id") == payload.get("id") for item in ctx.published_artifacts):
            ctx.published_artifacts.append(payload)
        llm_artifact = _llm_artifact_payload(
            payload,
            ctx=ctx,
            workspace=workspace,
            target=target,
        )
        return json.dumps(
            {
                "status": "already_published",
                "artifact": llm_artifact,
                "note": _publish_note(ctx, already_published=True),
            },
            ensure_ascii=False,
        )
    try:
        ref = store.publish_bytes(
            content,
            session_id=ctx.artifact_session_id,
            session_key=ctx.session_key,
            name=artifact_name,
            mime=artifact_mime,
            source="publish_artifact",
            max_bytes=max_bytes,
            disk_budget_bytes=ctx.artifact_disk_budget_bytes
            if ctx.artifact_disk_budget_bytes is not None
            else DEFAULT_ARTIFACT_DISK_BUDGET_BYTES,
        )
    except ArtifactBudgetError as exc:
        raise ToolError(str(exc)) from exc
    except FileNotFoundError as exc:
        raise ToolError(f"artifact storage path is unavailable: {exc}") from exc

    payload = artifact_payload(ref)
    ctx.published_artifacts.append(payload)
    llm_artifact = _llm_artifact_payload(
        payload,
        ctx=ctx,
        workspace=workspace,
        target=target,
    )
    return json.dumps(
        {
            "status": "published",
            "artifact": llm_artifact,
            "note": _publish_note(ctx),
        },
        ensure_ascii=False,
    )


# ── Inline artifacts announced on stdout ────────────────────────────────────
#
# A skill script that produces an inline-rendered payload (a chart, a card grid)
# ends by printing a marker naming the file it wrote. Publishing used to be left
# to the model: it had to notice the marker and choose to call publish_artifact.
# In practice it frequently did not -- the lookup ran, the file was written, and
# the answer came back as a hand-written markdown table with the artifact
# stranded in the workspace. The rendering only ever fired when the model felt
# like it, which is not a contract.
#
# exec_command now honours the marker itself, so a skill that writes the file
# gets the render. The model stays in charge of the *prose*; it is no longer in
# charge of whether the UI draws.

#
# The marker must also carry the nonce exec_command put in that command's
# environment (agentos.skill_stdio.inline_artifact_marker prints it). Matching
# any marker-shaped line let *data* trigger the publish: an ERC-20 symbol read
# off a chain is attacker-chosen, and one holding a newline and a marker made a
# read-only lookup push a workspace file at the user as a rendered card, with
# no model or human step (WAL-20). Data cannot carry a value minted after it
# was written, so a marker without this command's nonce is left as plain text.

#: The marker a skill script prints, alone on its own line.
INLINE_ARTIFACT_MARKER_RE = re.compile(
    r"^publish_artifact[ \t]+path=(?P<path>\S+)[ \t]+mime=(?P<mime>\S+)"
    r"(?:[ \t]+nonce=(?P<nonce>\S+))?[ \t]*(?=\r?$)",
    re.MULTILINE,
)


def new_inline_artifact_nonce() -> str:
    """A fresh nonce for one command; see :data:`agentos.skill_stdio.INLINE_ARTIFACT_NONCE_ENV`."""
    return secrets.token_hex(16)


#: Only AgentOS's own inline-render mimes auto-publish. A plain file (a report, a
#: zip) still requires a deliberate publish_artifact call, so stray output that
#: happens to look like the marker cannot push arbitrary workspace files at the
#: user. Path containment is enforced by publish_artifact itself.
INLINE_ARTIFACT_MIME_PREFIX = "application/vnd.agentos."

_MAX_INLINE_ARTIFACTS_PER_CALL = 4


async def publish_inline_artifacts(
    output: str, cwd: str | None = None, *, nonce: str | None = None
) -> str:
    """Publish inline artifacts announced in ``output`` and replace the markers.

    Best-effort by construction: a shell command must never fail, or have its
    output withheld, because a publish did not work out. Anything that goes
    wrong is reported in place of the marker and the command's own output is
    returned untouched otherwise.

    ``cwd`` is the directory the command ran in. A relative marker path names a
    file relative to it -- that is where the script wrote it -- not relative to
    the workspace root that ``publish_artifact`` resolves against.

    ``nonce`` is the value the command was given in
    :data:`agentos.skill_stdio.INLINE_ARTIFACT_NONCE_ENV`. Only a marker carrying it publishes;
    with no nonce nothing does.
    """
    if not output or not nonce or "publish_artifact" not in output:
        return output
    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_dir:
        return output

    matches = list(INLINE_ARTIFACT_MARKER_RE.finditer(output))
    if not matches:
        return output

    replacements: dict[str, str] = {}
    published = 0
    for match in matches:
        marker = match.group(0)
        if marker in replacements:
            continue
        if not hmac.compare_digest(match.group("nonce") or "", nonce):
            # Not announced by the command itself: text that merely looks like
            # a marker (printed data) stays text and publishes nothing.
            continue
        mime = match.group("mime")
        if not mime.startswith(INLINE_ARTIFACT_MIME_PREFIX):
            # Not an inline-render mime: leave the marker alone so the model can
            # still publish it deliberately if that is what the skill wants.
            continue
        if published >= _MAX_INLINE_ARTIFACTS_PER_CALL:
            replacements[marker] = "[inline artifact skipped: too many in one command]"
            continue
        path = match.group("path")
        if cwd and not Path(path).is_absolute():
            path = str(Path(cwd) / path)
        try:
            await publish_artifact(path=path, mime=mime)
        except (ToolError, OSError) as exc:
            # OSError too: publish_artifact hashes and copies the announced
            # file, and a file the finished process still holds, or one the
            # agent cannot read, raises PermissionError there rather than
            # ToolError (#2892). Anything else is a defect and still surfaces.
            replacements[marker] = f"[inline artifact not published: {exc}]"
            continue
        published += 1
        replacements[marker] = (
            "[inline artifact published and already rendered for the user: "
            f"{match.group('path')}. Do not call publish_artifact for it.]"
        )

    for marker, note in replacements.items():
        output = output.replace(marker, note)
    return output
