"""``work.change.*``: reading a change the agent made, and the owner's decision on it.

The gates are those of ``rpc_work``: an agent's connection reads nothing here,
and only a proved operator decides. An approval names the commit and the digest
of what was read, so it fits that change and no other. No answer and no log
line repeats text of a comment, a file, the check or the model, except the
results a caller asked for.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
)
from agentos.gateway.rpc_work import _refuse_agent, _require_operator, _service, _ticket, _ticket_id
from agentos.gateway.work_change_store import ChangeRefusedError
from agentos.work.change import (
    MAX_NOTE_CHARS,
    READY,
    REPOSITORY_CHANGED,
    approval_digest,
)
from agentos.work.repository import shown

log = structlog.get_logger(__name__)
_d = get_dispatcher()

#: The largest number the database can hold.
_MAX_ATTEMPT = 2**63 - 1


def _named(params: dict | None) -> tuple[dict[str, Any], str]:
    """The params and the ticket they name."""
    params = params if isinstance(params, dict) else {}
    ticket_id = _ticket_id(params)
    if ticket_id is None:
        raise ValueError("params.ticketId is required")
    return params, ticket_id


def _attempt(params: dict[str, Any]) -> int:
    value = params.get("attempt")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_ATTEMPT:
        raise ValueError("params.attempt is the number of one of the ticket's runs")
    return int(value)


def _required(params: dict[str, Any], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"params.{name} is required")
    return value


def _not_found() -> RpcHandlerError:
    return RpcHandlerError("work.not_found", "There is no such ticket, change or file")


def _refusal(refused: ChangeRefusedError) -> RpcHandlerError:
    if refused.code == "not_found":
        return _not_found()
    if refused.code == "terms_changed":
        return RpcHandlerError(
            "work.change_terms_changed",
            "This is not the change that was read. Read it again before you decide.",
        )
    return RpcHandlerError(
        "work.change_not_ready",
        "This change is not waiting for this decision.",
        details={"state": refused.state},
    )


async def _refuse_held(service: Any, ticket_id: str) -> None:
    """Refuse a decision that would start something this gateway cannot do now."""
    reason = service.change_hold()
    if reason is None:
        ticket = await service.store.ticket(ticket_id)
        if ticket is not None and ticket["repo"].lower() != service.settings.repo.lower():
            reason = REPOSITORY_CHANGED
    if reason:
        raise RpcHandlerError(
            "work.change_held",
            "Changes are held, so nothing was decided.",
            details={"reason": reason},
        )


def _change(row: dict[str, Any]) -> dict[str, Any]:
    files = json.loads(row["files_json"])
    check = json.loads(row["check_json"]) if row["check_json"] else None
    # A row that is not what the gateway wrote any more has nothing to approve.
    approvable = row["state"] == READY and row["digest"] == approval_digest(row)
    return {
        "ticketId": row["ticket_id"],
        "attempt": row["attempt"],
        "latestAttempt": row["latest_attempt"],
        "state": row["state"],
        "stateReason": row["state_reason"],
        "repo": row["repo"],
        "number": row["number"],
        "baseBranch": row["base_branch"],
        "baseSha": row["base_sha"],
        "parentSha": row["parent_sha"],
        "commit": row["commit_sha"],
        "head": None
        if row["branch"] is None
        else {"owner": row["head_owner"], "repo": row["head_repo"], "branch": row["branch"]},
        "pull": None
        if row["pull_number"] is None
        else {"number": row["pull_number"], "url": row["pull_url"]},
        "title": row["title"],
        "body": row["body"],
        "reply": row["reply"],
        "commitMessage": row["commit_message"],
        "summary": row["summary"],
        "note": row["note"],
        "files": [
            {
                "path": file["path"],
                "oldPath": file["old_path"],
                "status": file["status"],
                "added": file["added"],
                "removed": file["removed"],
                "flags": file["flags"],
            }
            for file in files
        ],
        "linesAdded": sum(file["added"] for file in files),
        "linesRemoved": sum(file["removed"] for file in files),
        "checks": None
        if check is None
        else {
            "state": row["check_state"],
            "command": check["command"],
            "exitCode": check["exit_code"],
            "durationMs": check["duration_ms"],
            "output": row["check_output"],
            "outputCut": check["output_cut"],
            "startedAt": check["started_at_ms"],
        },
        "approvalDigest": row["digest"] if approvable else None,
        "approvedAt": row["approved_at_ms"],
        "pushedAt": row["pushed_at_ms"],
        "createdAt": row["created_at_ms"],
        "updatedAt": row["updated_at_ms"],
    }


async def _ticket_now(service: Any, ticket_id: str) -> dict[str, Any]:
    changes = await service.change_store.latest([ticket_id])
    return _ticket(await service.store.ticket(ticket_id), changes.get(ticket_id))


async def _decided(service: Any, ticket_id: str, attempt: int) -> dict[str, Any]:
    return {
        "change": _change(await service.change_store.get(ticket_id, attempt)),
        "ticket": await _ticket_now(service, ticket_id),
    }


@_d.method("work.change.get")
async def _handle_work_change_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """One change of a ticket, the latest when no ``attempt`` is given."""
    _refuse_agent(ctx)
    params, ticket_id = _named(params)
    attempt = None if params.get("attempt") is None else _attempt(params)
    service = _service()
    row = await service.change_store.get(ticket_id, attempt)
    if row is None and await service.store.ticket(ticket_id) is None:
        raise _not_found()
    return {"change": None if row is None else _change(row)}


@_d.method("work.change.diff")
async def _handle_work_change_diff(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The changed lines of one file of a change, whole."""
    _refuse_agent(ctx)
    params, ticket_id = _named(params)
    attempt, path = _attempt(params), _required(params, "path")
    service = _service()
    row = await service.change_store.get(ticket_id, attempt)
    files = json.loads(row["files_json"]) if row else []
    file = next((file for file in files if file["path"] == path), None)
    if row is None or file is None:
        raise _not_found()
    if not await service.change_store.lines_kept(ticket_id, attempt, now_ms=service.now_ms()):
        raise RpcHandlerError(
            ErrorCode.UNAVAILABLE,
            "The changed lines of this version are not kept any more",
            details={"reason": "not_kept"},
        )
    if service.repository is None:
        raise RpcUnavailableError("The repository is not open in this gateway")
    try:
        patch = await service.repository.file_patch(
            row["parent_sha"], row["commit_sha"], path, old_path=file["old_path"]
        )
    except Exception as exc:  # noqa: BLE001 - its text may be the repository's
        log.warning("work.patch_not_read", ticket_id=ticket_id, error=type(exc).__name__)
        raise RpcUnavailableError("The changed lines of this file could not be read") from None
    return {
        "path": path,
        "oldPath": file["old_path"],
        "text": shown(patch),
        "totalBytes": len(patch),
    }


@_d.method("work.change.approve")
async def _handle_work_change_approve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Let one change be published: exactly the commit and the digest that were read."""
    _require_operator(ctx, "Approving a change")
    params, ticket_id = _named(params)
    attempt = _attempt(params)
    commit, digest = _required(params, "commit"), _required(params, "approvalDigest")
    service = _service()
    await _refuse_held(service, ticket_id)
    try:
        approved = await service.change_store.approve(
            ticket_id,
            attempt,
            commit=commit,
            digest=digest,
            by=ctx.access.operator_via or "operator",
            now_ms=service.now_ms(),
        )
    except ChangeRefusedError as refused:
        raise _refusal(refused) from None
    if approved:
        service.changed("changes", "tickets")
    return {**await _decided(service, ticket_id, attempt), "approved": approved}


@_d.method("work.change.revise")
async def _handle_work_change_revise(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Ask the agent for another version, in the owner's own words (``note``)."""
    _require_operator(ctx, "Asking for another version of a change")
    params, ticket_id = _named(params)
    attempt, note = _attempt(params), _required(params, "note")
    if not note.strip() or len(note) > MAX_NOTE_CHARS:
        raise ValueError(f"params.note has 1 to {MAX_NOTE_CHARS} characters")
    service = _service()
    await _refuse_held(service, ticket_id)
    try:
        await service.change_store.revise(ticket_id, attempt, note, now_ms=service.now_ms())
    except ChangeRefusedError as refused:
        raise _refusal(refused) from None
    service.changed("changes", "events", "tickets")
    return {"ticket": await _ticket_now(service, ticket_id)}


@_d.method("work.change.discard")
async def _handle_work_change_discard(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Publish nothing more of a change that waits. Works while changes are held."""
    _require_operator(ctx, "Discarding a change")
    params, ticket_id = _named(params)
    attempt = _attempt(params)
    service = _service()
    try:
        discarded = await service.change_store.discard(ticket_id, attempt, now_ms=service.now_ms())
    except ChangeRefusedError as refused:
        raise _refusal(refused) from None
    if discarded:
        service.changed("changes", "tickets")
    return {**await _decided(service, ticket_id, attempt), "discarded": discarded}
