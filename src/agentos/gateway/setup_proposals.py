"""Setup proposals: an agent files typed operations, the operator approves them.

:meth:`SetupProposalService.propose` validates the operations against a copy of
the running config, computes the exact diff, the risk notes and the doctor
findings the change would add, and stores the proposal as ``pending``. It
never writes config. :meth:`approve` re-checks the content hash, the TTL and
the base config revision, runs the operations through the agent registry in
one batch, and records the outcome. :meth:`deny` ends a pending proposal.
Every terminal transition posts a notice into the requesting session and emits
an event for the console and the channel workers.

Only the operator RPCs in :mod:`agentos.gateway.rpc_setup` decide. The agent
tool can file, never decide.
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from agentos.agents.registry import AgentRegistry
from agentos.agents.roles import RoleApplication
from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.agents.setup_ops import (
    Requester,
    SetupOperationError,
    affected_agents_and_channels,
    apply_operations,
    apply_revert,
    assess_risks,
    config_changes,
    parse_operations,
    refuse_secret_text,
    requires_console,
    revert_conflicts,
    revert_requires_console,
    rollback_seeded,
    unknown_skills,
)
from agentos.gateway.bindings import binding_doctor_rows
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_commit import (
    ConfigRevisionMismatchError,
    config_revision,
    pending_restart_metadata,
)
from agentos.gateway.setup_auto_apply import AutoApplyDecision, decide_auto_apply
from agentos.gateway.setup_changes import created_agent_ids
from agentos.health.evaluator import agent_binding_findings
from agentos.health.model import HealthFinding

log = structlog.get_logger(__name__)

PROPOSAL_TTL_MS = 30 * 60 * 1000
MAX_PENDING_PER_AGENT = 5
MAX_SUMMARY_CHARS = 300
STATUSES: tuple[str, ...] = ("pending", "approved", "denied", "expired", "failed", "applied")

EVENT_CREATED = "setup.proposal.created"
EVENT_DECIDED = "setup.proposal.decided"
EVENT_AUTO_APPLIED = "setup.proposal.auto_applied"

#: The deciders that come from a chat channel: a button press and a typed code.
CHANNEL_SURFACES = frozenset({"channel", "channel_code"})
CONSOLE_REQUIRED_MESSAGE = (
    "this proposal changes an agent's own access, routing or persona files, rewrites an "
    "existing agent's persona files, or widens session access: approve it in the console"
)
STALE_MESSAGE = "the config changed after this was filed; ask the agent to propose again"
MAX_UNDO_LIST = 6

#: Set while the service applies a proposal at once: the ordinary decision notice is held back,
#: and :meth:`SetupProposalService._apply_at_once` posts its own (:func:`_auto_notice`).
_QUIET: ContextVar[bool] = ContextVar("setup_proposals_quiet", default=False)

#: ``emit(event, payload)``; may be a coroutine function. The gateway wires it to
#: the Control connections; a channel worker can add its own listener here.
Emit = Callable[[str, dict[str, Any]], Awaitable[None] | None]


class SetupProposalError(ValueError):
    """A refused request. ``code`` is the stable reason, ``message`` is for the user."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class Decider:
    """The operator connection that decided a proposal. Recorded with the decision."""

    conn_id: str
    surface: str
    #: Set when the decision came from a chat channel: the channel entry's name and
    #: the platform user id of the approver. The console and RPC deciders leave both unset.
    channel: str | None = None
    sender_id: str | None = None
    #: For ``surface == "auto"``: the surface the operator's own turn came from
    #: (``console``, ``desktop``, ``cli`` or ``channel_dm``).
    origin: str | None = None

    def to_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {"kind": "operator", "connId": self.conn_id, "surface": self.surface}
        if self.origin is not None:
            wire["origin"] = self.origin
        if self.channel is not None:
            wire["channel"] = self.channel
            wire["senderId"] = self.sender_id
        return wire


@dataclass(frozen=True)
class _Preview:
    changes: list[dict[str, Any]]
    risks: list[str]
    warnings: list[dict[str, Any]]
    new_errors: list[dict[str, Any]]
    requires_console: bool = False


def proposal_hash(
    proposal_id: str,
    *,
    summary: str,
    operations: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    risks: list[str],
    base_revision: str,
    requester: dict[str, Any],
    requires_console: bool = False,
    revert_of: str | None = None,
) -> str:
    """The content hash an approval must present: everything the operator was shown.

    It covers the summary, the operations, the diff, the risk notes, the base
    config revision and the whole requester (agent, session, caller kind), so
    the approval names exactly what was read, and whether it may be decided from a
    chat. A proposal that may be decided anywhere hashes as it did before the flag
    existed (``requiresConsole`` is added to the payload only when true), so a row
    filed before the upgrade still verifies. It is a staleness and tamper check on the
    stored row. It is not authentication: anyone who can read the proposal can compute it.
    """
    payload: dict[str, Any] = {
        "id": proposal_id,
        "summary": summary,
        "operations": operations,
        "changes": changes,
        "risks": risks,
        "baseRevision": base_revision,
        "requester": {
            "agentId": requester.get("agentId"),
            "sessionKey": requester.get("sessionKey"),
            "callerKind": requester.get("callerKind"),
        },
    }
    if requires_console:
        payload["requiresConsole"] = True
    if revert_of:
        payload["revertOf"] = revert_of
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hash_of_row(row: dict[str, Any]) -> str:
    return proposal_hash(
        row["id"],
        summary=row["summary"],
        operations=row["operations"],
        changes=row["changes"],
        risks=row["risks"],
        base_revision=row["base_revision"],
        requester=row["requester"],
        requires_console=bool(row.get("requires_console")),
        revert_of=row.get("revert_of"),
    )


def _finding_key(finding: HealthFinding) -> tuple[str, str]:
    return (finding.id, finding.detail)


def _doctor_findings(config: GatewayConfig) -> list[HealthFinding]:
    return agent_binding_findings(**binding_doctor_rows(config))


def _view(row: dict[str, Any]) -> dict[str, Any]:
    """The proposal as the RPCs and events send it (camelCase envelope)."""
    return {
        "id": row["id"],
        "status": row["status"],
        "summary": row["summary"],
        "operations": row["operations"],
        "changes": row["changes"],
        "risks": row["risks"],
        "requiresConsole": bool(row.get("requires_console")),
        "kind": row.get("kind") or "proposal",
        "revertOf": row.get("revert_of"),
        "revertedBy": row.get("reverted_by"),
        "affected": row["affected"],
        "requester": row["requester"],
        "baseRevision": row["base_revision"],
        "contentHash": row["content_hash"],
        "createdAt": row["created_at"],
        "expiresAt": row["expires_at"],
        "decidedAt": row["decided_at"],
        "decidedBy": row["decided_by"],
        "result": row["result"],
    }


#: Why a proposal failed, in fixed words. The notice never repeats the error
#: message, which can echo what the agent wrote.
_FAILURE_REASONS: dict[str, str] = {
    "stale_revision": "the config changed after it was filed",
    "doctor_error": "applying it would leave the routing config with errors",
    "apply_failed": "applying it failed",
    "invalid_operation": "a change in it no longer applies",
}


def _auto_notice(row: dict[str, Any], *, for_agent: bool) -> str:
    """The gateway's own words for a proposal it applied at once.

    Fixed text plus the proposal id and counts, never the agent's summary or error text. It is
    posted whatever the agent says afterwards, so a change cannot go unannounced.
    """
    if row["status"] != "applied":
        text = _notice(row)
        return text if for_agent else text.removeprefix("AgentOS notice, not a request: ")
    pid = row["id"]
    result = row.get("result") or {}
    count = len(result.get("applied") or [])
    restart = " It needs a gateway restart to take effect." if result.get("restartRequired") else ""
    if row.get("kind") == "revert":
        body = (
            f"setup proposal {row.get('revert_of')} was undone at once at your request. "
            f"Its changes were reverted.{restart}"
        )
        return (
            f"AgentOS notice, not a request: {body} Tell the user the outcome."
            if for_agent
            else f"AgentOS: {body}"
        )
    undo = (
        f"To undo it, press Undo in the console or ask to undo proposal {pid}."
        if row.get("changes")
        else "It only wrote workspace files, so it has no Undo."
    )
    body = (
        f"setup proposal {pid} was applied at once at your request ({count} change(s)).{restart} "
        + undo
    )
    if for_agent:
        return f"AgentOS notice, not a request: {body} Tell the user the outcome."
    return f"AgentOS: {body}"


def _notice(row: dict[str, Any]) -> str:
    """The message posted into the requesting session. It states a fact; it asks for nothing.

    The text is fixed wording plus the proposal id, its status and counts. The
    summary and every error message are left out: the agent wrote them, and this
    notice is read back to the agent as a user-side transcript entry.
    """
    pid = row["id"]
    status = row["status"]
    result = row.get("result") or {}
    if row.get("kind") == "revert":
        original = row.get("revert_of")
        if status == "applied":
            restart = (
                " The change needs a gateway restart to take effect."
                if result.get("restartRequired")
                else ""
            )
            return (
                f"AgentOS notice, not a request: the gateway owner undid setup proposal "
                f"{original}. Its changes were reverted.{restart} Tell the user the outcome."
            )
        if status == "denied":
            return (
                f"AgentOS notice, not a request: the gateway owner declined to undo setup "
                f"proposal {original}. Nothing changed. Tell the user."
            )
        if status == "expired":
            return (
                f"AgentOS notice, not a request: the request to undo setup proposal {original} "
                "expired without a decision. Nothing changed."
            )
        return (
            f"AgentOS notice, not a request: undoing setup proposal {original} did not happen. "
            "Nothing changed. Tell the user why."
        )
    if status == "applied":
        restart = (
            " The change needs a gateway restart to take effect."
            if result.get("restartRequired")
            else ""
        )
        count = len(result.get("applied") or [])
        return (
            f"AgentOS notice, not a request: the gateway owner approved setup proposal {pid} "
            f"and {count} change(s) were applied.{restart} Tell the user the outcome."
        )
    if status == "denied":
        return (
            f"AgentOS notice, not a request: the gateway owner denied setup proposal {pid}. "
            "Nothing changed. Tell the user; file a new proposal only if they ask again."
        )
    if status == "expired":
        return (
            f"AgentOS notice, not a request: setup proposal {pid} expired without a decision. "
            "Nothing changed. File a new proposal only if the user still wants it."
        )
    code = (result.get("error") or {}).get("code")
    if code == "interrupted":
        return (
            f"AgentOS notice, not a request: setup proposal {pid} was not confirmed. The gateway "
            "stopped while applying it, so check the config before you tell the user what changed."
        )
    reason = _FAILURE_REASONS.get(str(code), "it could not be applied")
    return (
        f"AgentOS notice, not a request: setup proposal {pid} was not applied ({reason}). "
        "Nothing changed. Tell the user why."
    )


class SetupProposalService:
    """Store, preview, approve and deny setup proposals for one gateway."""

    def __init__(
        self,
        *,
        storage: Any,
        registry: AgentRegistry,
        session_manager: Any = None,
        emit: Emit | None = None,
        clock_ms: Callable[[], int] | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        self._storage = storage
        self.registry = registry
        self._session_manager = session_manager
        self._emit_fn = emit
        self._listeners: list[Emit] = []
        self._approval_channels: Callable[[], dict[str, list[str]]] = dict
        self._skill_names: Callable[[], Iterable[str]] | None = None
        self._clock_ms = clock_ms
        self._workspace_root = workspace_root

    # ── Filing ───────────────────────────────────────────────────────────────

    async def propose(
        self,
        *,
        summary: Any,
        changes: Any,
        agent_id: str,
        session_key: str | None,
        caller_kind: str | None,
        tool_context: Any = None,
    ) -> dict[str, Any]:
        """File a proposal. Raises :class:`SetupProposalError`.

        It writes config only when the gateway decides, from *tool_context* (the turn's own
        context, never the agent's words), that the operator's own request applies at once
        (:mod:`agentos.gateway.setup_auto_apply`); then the returned view is the applied (or
        failed) proposal. The view carries ``auto``: the decision and, when it waits, why.
        """
        text = " ".join(str(summary or "").split())
        if not text:
            raise SetupProposalError(
                "invalid_summary", "summary is required: one sentence the gateway owner reads"
            )
        if len(text) > MAX_SUMMARY_CHARS:
            raise SetupProposalError(
                "invalid_summary", f"summary must be at most {MAX_SUMMARY_CHARS} characters"
            )
        try:
            refuse_secret_text(text, "summary")
        except SetupOperationError as exc:
            raise SetupProposalError("invalid_summary", str(exc)) from exc
        try:
            operations = parse_operations(changes)
        except SetupOperationError as exc:
            raise SetupProposalError("invalid_operation", str(exc)) from exc
        self._refuse_unknown_skills(operations)
        now = self._now()
        await self._sweep(now)
        pending = await self._storage.count_pending_setup_proposals(agent_id, now)
        if pending >= MAX_PENDING_PER_AGENT:
            raise SetupProposalError(
                "too_many_pending",
                f"{agent_id} already has {pending} pending proposals (the limit is "
                f"{MAX_PENDING_PER_AGENT}); wait for the gateway owner to decide one",
                details={"pending": pending},
            )

        requester = Requester(agent_id=agent_id, session_key=session_key, caller_kind=caller_kind)
        preview = await self._preview(operations, requester)
        if preview.new_errors:
            raise SetupProposalError(
                "doctor_error",
                "this change would leave the routing config with errors; nothing was filed",
                details={"findings": preview.new_errors},
            )

        decision = self._decide_auto(tool_context, preview.requires_console)
        base_revision = config_revision(self.registry.config)
        requester_wire = {"agentId": agent_id, "sessionKey": session_key, "callerKind": caller_kind}
        proposal_id = f"sp_{secrets.token_hex(8)}"
        row: dict[str, Any] = {
            "id": proposal_id,
            "status": "pending",
            "kind": "proposal",
            "summary": text,
            "operations": operations,
            "changes": preview.changes,
            "risks": preview.risks,
            "affected": affected_agents_and_channels(operations),
            "requester": requester_wire,
            "requester_agent_id": agent_id,
            "requires_console": preview.requires_console,
            "base_revision": base_revision,
            "content_hash": "",
            "created_at": now,
            "expires_at": now + PROPOSAL_TTL_MS,
            "decided_at": None,
            "decided_by": None,
            # While pending, ``result`` carries the doctor warnings the operator sees.
            "result": {"warnings": preview.warnings},
            "updated_at": now,
        }
        row["content_hash"] = _hash_of_row(row)
        inserted = await self._storage.insert_setup_proposal_if_room(
            row, agent_id=agent_id, now_ms=now, limit=MAX_PENDING_PER_AGENT
        )
        if not inserted:
            # Another filing took the last place while this one was being checked.
            raise SetupProposalError(
                "too_many_pending",
                f"{agent_id} already has {MAX_PENDING_PER_AGENT} pending proposals (the limit is "
                f"{MAX_PENDING_PER_AGENT}); wait for the gateway owner to decide one",
            )
        log.info(
            "setup.proposal.created",
            proposal_id=proposal_id,
            agent_id=agent_id,
            session_key=session_key,
            caller_kind=caller_kind,
            operations=len(operations),
            auto_apply=decision.reason,
        )
        if decision.apply:
            return await self._apply_at_once(row, decision)
        view = _view(row)
        await self._emit(EVENT_CREATED, {"proposal": view})
        view["auto"] = {
            "decision": "pending",
            "reason": decision.reason,
            "reasonText": decision.pending_text(),
        }
        return view

    def _decide_auto(self, tool_context: Any, requires_console_flag: bool) -> AutoApplyDecision:
        mode = str(getattr(getattr(self.registry.config, "setup", None), "auto_apply", "operator"))
        return decide_auto_apply(tool_context, mode=mode, requires_console=requires_console_flag)

    async def _apply_at_once(
        self, row: dict[str, Any], decision: AutoApplyDecision
    ) -> dict[str, Any]:
        """Apply a filed proposal as the operator's own request: the same path as an approval.

        The decider records ``surface = "auto"`` and the surface the operator's turn came from.
        The requesting agent reads the outcome in its tool result, so nothing is posted to its
        transcript. A refusal on the way (stale revision, doctor gate, a change that no longer
        applies) leaves the proposal ``failed`` and nothing written.
        """
        origin = decision.origin
        assert origin is not None
        decider = Decider(
            conn_id=f"auto:{origin.surface}",
            surface="auto",
            channel=origin.channel,
            sender_id=origin.sender_id,
            origin=origin.surface,
        )
        token = _QUIET.set(True)
        try:
            try:
                view = await self.approve(
                    row["id"], content_hash=row["content_hash"], decider=decider
                )
            except SetupProposalError as exc:
                log.info("setup.proposal.auto_refused", proposal_id=row["id"], code=exc.code)
                view = _view(await self._load(row["id"]))
        finally:
            _QUIET.reset(token)
        if view["status"] in ("applied", "failed"):
            await self._announce_auto(view, origin)
        auto: dict[str, Any] = {"decision": "applied", "reason": decision.reason}
        if view["status"] == "failed":
            code = (view["result"] or {}).get("error", {}).get("code")
            auto["failure"] = _FAILURE_REASONS.get(str(code), "it could not be applied")
        view["auto"] = auto
        return view

    async def _announce_auto(self, view: dict[str, Any], origin: Any) -> None:
        """Post the gateway's notice for an automatic apply: transcript, and a DM's chat.

        Both are the gateway's doing, not the agent's reply: the agent may say nothing, or
        something else. The transcript entry lands in the requesting session; for a chat
        direct message the listeners (the channel layer) also send it to that chat.
        """
        session_key = (view.get("requester") or {}).get("sessionKey")
        manager = self._session_manager
        if session_key and manager is not None:
            try:
                await manager.inject_message(
                    session_key,
                    _auto_notice(view, for_agent=True),
                    provenance={
                        "kind": "internal_system",
                        "source": "setup_proposal",
                        "proposal_id": view["id"],
                        "status": view["status"],
                        "auto": True,
                    },
                )
            except Exception as exc:  # the change stands even if the notice cannot land
                log.warning("setup.proposal.notice_failed", proposal_id=view["id"], error=str(exc))
        await self._emit(
            EVENT_AUTO_APPLIED,
            listeners_only=True,
            payload={
                "proposal": view,
                "origin": {
                    "surface": origin.surface,
                    "channel": origin.channel,
                    "senderId": origin.sender_id,
                    "replyTo": origin.reply_to,
                },
                "text": _auto_notice(view, for_agent=False),
            },
        )

    # ── Reading ──────────────────────────────────────────────────────────────

    async def list_proposals(
        self, *, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if status is not None and status not in STATUSES:
            raise SetupProposalError(
                "invalid_status", f"status must be one of {', '.join(STATUSES)}"
            )
        await self._sweep(self._now())
        rows = await self._storage.list_setup_proposals(status=status, limit=limit)
        return [_view(row) for row in rows]

    async def get(self, proposal_id: str) -> dict[str, Any]:
        await self._sweep(self._now())
        return _view(await self._load(proposal_id))

    # ── Deciding ─────────────────────────────────────────────────────────────

    async def approve(
        self, proposal_id: str, *, content_hash: str, decider: Decider
    ) -> dict[str, Any]:
        now = self._now()
        row = await self._load(proposal_id)
        if row["status"] == "pending" and now >= row["expires_at"]:
            await self._sweep(now)
            raise SetupProposalError("expired", f"proposal {proposal_id} expired; file it again")
        if row["status"] != "pending":
            raise SetupProposalError(
                "already_decided",
                f"proposal {proposal_id} is already {row['status']}",
                details={"status": row["status"]},
            )
        if row.get("requires_console") and (
            decider.surface in CHANNEL_SURFACES
            or (decider.surface == "auto" and decider.origin == "channel_dm")
        ):
            raise SetupProposalError("console_required", CONSOLE_REQUIRED_MESSAGE)
        recomputed = _hash_of_row(row)
        if not (
            isinstance(content_hash, str)
            and hmac.compare_digest(content_hash.encode(), row["content_hash"].encode())
            and hmac.compare_digest(recomputed.encode(), row["content_hash"].encode())
        ):
            raise SetupProposalError(
                "hash_mismatch",
                "the content hash does not match this proposal; read it again with "
                "setup.proposals.get and approve the hash that call returns",
            )

        requester = _requester_of(row)
        await self._verified_preview(row, requester, from_status="pending")

        # The claim is the decision: one conditional write that also requires the
        # TTL to run past the claim time, so a late approval cannot claim a dead row.
        claim_at = self._now()
        claimed = await self._storage.transition_setup_proposal(
            proposal_id,
            from_status="pending",
            to_status="approved",
            now_ms=claim_at,
            fields={"decided_at": claim_at, "decided_by": decider.to_dict()},
            expires_after=claim_at,
        )
        if not claimed:
            await self._sweep(self._now())
            if (await self._load(proposal_id))["status"] == "expired":
                raise SetupProposalError(
                    "expired", f"proposal {proposal_id} expired; file it again"
                )
            raise SetupProposalError("already_decided", f"proposal {proposal_id} was just decided")

        # The config may have moved while the claim was in flight. Check again on
        # the base that is current now; the batch below checks it once more, right
        # before the write.
        preview = await self._verified_preview(row, requester, from_status="approved")

        seeded: list[RoleApplication] = []
        reverting = await self._revert_target(row)
        kept: dict[str, str] = {}
        if reverting is not None:
            kept = {
                agent_id: str(resolve_agent_workspace_dir(agent_id, self.registry.config))
                for agent_id in created_agent_ids(reverting["changes"])
            }
        try:
            # The batch restores the config if its write fails; rollback_seeded
            # removes the role workspaces the same failure would otherwise leave.
            async with self.registry.batch(expected_revision=row["base_revision"]):
                if reverting is not None:
                    removed = await apply_revert(self.registry, reverting["changes"])
                    applied = [
                        {"op": "revert", "revertOf": reverting["id"], "removedAgents": removed}
                    ]
                else:
                    applied = await apply_operations(
                        self.registry,
                        row["operations"],
                        requester=requester,
                        seeded=seeded,
                        workspace_root=self._workspace_root,
                    )
        except Exception as exc:
            rollback_seeded(seeded)
            log.warning("setup.proposal.apply_failed", proposal_id=proposal_id, error=str(exc))
            if isinstance(exc, ConfigRevisionMismatchError):
                code, message = "stale_revision", STALE_MESSAGE
            else:
                code, message = "apply_failed", str(exc) or type(exc).__name__
            await self._fail(row, self._now(), code, message, from_status="approved")
            raise SetupProposalError(code, message) from exc

        restart_required, reasons = pending_restart_metadata(self.registry.config)
        result = {
            "applied": applied,
            "restartRequired": restart_required,
            "restartReasons": reasons,
            "warnings": preview.warnings,
        }
        if reverting is not None:
            result["keptWorkspaces"] = kept
            await self._storage.mark_setup_reverted(reverting["id"], row["id"], self._now())
        view = await self._finish(
            row,
            from_status="approved",
            to_status="applied",
            now=self._now(),
            fields={"result": result},
        )
        log.info(
            "setup.proposal.applied",
            proposal_id=proposal_id,
            requester_agent_id=requester.agent_id,
            decided_by=decider.to_dict(),
            restart_required=restart_required,
            operations=len(applied),
        )
        return view

    async def deny(
        self, proposal_id: str, *, reason: str | None, decider: Decider
    ) -> dict[str, Any]:
        now = self._now()
        row = await self._load(proposal_id)
        if row["status"] == "pending" and now >= row["expires_at"]:
            await self._sweep(now)
            raise SetupProposalError("expired", f"proposal {proposal_id} expired; file it again")
        if row["status"] != "pending":
            raise SetupProposalError(
                "already_decided",
                f"proposal {proposal_id} is already {row['status']}",
                details={"status": row["status"]},
            )
        note = " ".join(str(reason or "").split())[:MAX_SUMMARY_CHARS] or None
        if note is not None:
            try:
                refuse_secret_text(note, "reason")
            except SetupOperationError as exc:
                raise SetupProposalError("invalid_reason", str(exc)) from exc
        view = await self._finish(
            row,
            from_status="pending",
            to_status="denied",
            now=now,
            fields={"decided_by": decider.to_dict(), "result": {"reason": note}},
        )
        log.info("setup.proposal.denied", proposal_id=proposal_id, decided_by=decider.to_dict())
        return view

    # ── Undo ─────────────────────────────────────────────────────────────────

    async def propose_revert(
        self,
        original_id: str,
        *,
        agent_id: str,
        session_key: str | None,
        caller_kind: str | None,
        tool_context: Any = None,
    ) -> dict[str, Any]:
        """The agent asks to undo an applied proposal; the same auto-apply rules decide it.

        An agent may undo only a proposal it requested itself: another agent's change is the
        operator's to take back, and a pending undo filed here would otherwise stand in the
        way of the operator's own Undo.
        """
        original = await self._load(str(original_id).strip())
        if str(original.get("requester_agent_id")) != agent_id:
            raise SetupProposalError(
                "not_revertable",
                f"proposal {original['id']} was requested by another agent; "
                "only the gateway owner can undo it",
            )
        requester = Requester(agent_id=agent_id, session_key=session_key, caller_kind=caller_kind)
        row, preview = await self._build_revert(str(original_id).strip(), requester)
        decision = self._decide_auto(tool_context, preview.requires_console)
        await self._store(row, agent_id)
        log.info(
            "setup.proposal.created",
            proposal_id=row["id"],
            agent_id=agent_id,
            session_key=session_key,
            caller_kind=caller_kind,
            revert_of=row["revert_of"],
            auto_apply=decision.reason,
        )
        if decision.apply:
            return await self._apply_at_once(row, decision)
        view = _view(row)
        await self._emit(EVENT_CREATED, {"proposal": view})
        view["auto"] = {
            "decision": "pending",
            "reason": decision.reason,
            "reasonText": decision.pending_text(),
        }
        return view

    async def revert(self, original_id: str, *, decider: Decider) -> dict[str, Any]:
        """The operator undoes an applied proposal now: file the revert and apply it.

        Refused, with the paths named, when the config changed since in a way the undo
        would overwrite. The undo is a proposal of its own, linked to the original.
        """
        original = await self._load(original_id)
        requester = _requester_of(original)
        live = await self._storage.find_setup_revert(original_id)
        if live is not None and live["status"] == "pending":
            # An undo an agent filed and nobody decided: the operator's own Undo replaces it.
            await self.deny(
                live["id"], reason="superseded by the gateway owner's own undo", decider=decider
            )
        row, _preview = await self._build_revert(original_id, requester)
        await self._store(row, requester.agent_id, enforce_room=False)
        log.info(
            "setup.proposal.created",
            proposal_id=row["id"],
            agent_id=requester.agent_id,
            revert_of=original_id,
            decided_by=decider.to_dict(),
        )
        return await self.approve(row["id"], content_hash=row["content_hash"], decider=decider)

    async def _build_revert(
        self, original_id: str, requester: Requester
    ) -> tuple[dict[str, Any], _Preview]:
        now = self._now()
        await self._sweep(now)
        original = await self._load(original_id)
        if original.get("kind") == "revert":
            raise SetupProposalError(
                "not_revertable", "an undo cannot be undone; ask for the change again instead"
            )
        if original["status"] != "applied":
            raise SetupProposalError(
                "not_revertable",
                f"proposal {original_id} is {original['status']}; only an applied one can be "
                "undone",
                details={"status": original["status"]},
            )
        if not original.get("changes"):
            # Only workspace files (agent.persona.set): an undo would change nothing
            # and still say it was reverted.
            raise SetupProposalError(
                "not_revertable",
                f"proposal {original_id} changed no config, only an agent's workspace files; "
                "Undo cannot put those back. Ask for the persona or instructions you want instead",
            )
        if original.get("reverted_by"):
            raise SetupProposalError(
                "already_reverted",
                f"proposal {original_id} was already undone by {original['reverted_by']}",
            )
        live = await self._storage.find_setup_revert(original_id)
        if live is not None:
            raise SetupProposalError(
                "already_reverted",
                f"proposal {original_id} already has an undo ({live['id']}, {live['status']})",
            )
        preview = await self._preview_revert(original, requester)
        if preview.new_errors:
            raise SetupProposalError(
                "doctor_error",
                "undoing this would leave the routing config with errors; nothing was filed",
                details={"findings": preview.new_errors},
            )
        summary = " ".join(f"Undo {original_id}: {original['summary']}".split())
        row: dict[str, Any] = {
            "id": f"sp_{secrets.token_hex(8)}",
            "status": "pending",
            "kind": "revert",
            "revert_of": original_id,
            "summary": summary[:MAX_SUMMARY_CHARS],
            "operations": [{"op": "revert", "of": original_id}],
            "changes": preview.changes,
            "risks": preview.risks,
            "affected": original["affected"],
            "requester": {
                "agentId": requester.agent_id,
                "sessionKey": requester.session_key,
                "callerKind": requester.caller_kind,
            },
            "requester_agent_id": requester.agent_id,
            "requires_console": preview.requires_console,
            "base_revision": config_revision(self.registry.config),
            "content_hash": "",
            "created_at": now,
            "expires_at": now + PROPOSAL_TTL_MS,
            "decided_at": None,
            "decided_by": None,
            "result": {"warnings": preview.warnings},
            "updated_at": now,
        }
        row["content_hash"] = _hash_of_row(row)
        return row, preview

    async def _preview_revert(self, original: dict[str, Any], requester: Requester) -> _Preview:
        """What undoing *original* would change, or a refusal naming what stands in the way."""
        base = self.registry.config
        changes = original["changes"]
        conflicts = revert_conflicts(base, changes)
        if conflicts:
            raise SetupProposalError(
                "revert_conflict",
                "this cannot be undone: "
                + "; ".join(conflicts[:MAX_UNDO_LIST])
                + ". Change it back by hand, or ask for the new setup you want.",
                details={"conflicts": conflicts},
            )
        candidate = base.model_copy(deep=True)
        try:
            removed = await apply_revert(AgentRegistry(candidate, persist_changes=False), changes)
        except (KeyError, ValueError, OSError) as exc:
            raise SetupProposalError("invalid_operation", f"undo does not apply: {exc}") from exc
        before = {_finding_key(f) for f in _doctor_findings(base) if f.severity == "error"}
        findings = _doctor_findings(candidate)
        risks = [
            f"removes agent {agent_id}; its workspace stays on disk, only its config entry goes"
            for agent_id in removed
        ]
        return _Preview(
            changes=config_changes(base, candidate),
            risks=risks,
            warnings=[f.to_dict() for f in findings if f.severity == "warn"],
            new_errors=[
                f.to_dict()
                for f in findings
                if f.severity == "error" and _finding_key(f) not in before
            ],
            requires_console=revert_requires_console(base, candidate, requester=requester),
        )

    async def _revert_target(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """The original proposal a ``revert`` row undoes; ``None`` for an ordinary proposal."""
        if row.get("kind") != "revert":
            return None
        return await self._load(str(row["revert_of"]))

    async def _store(
        self, row: dict[str, Any], agent_id: str, *, enforce_room: bool = True
    ) -> None:
        inserted = await self._storage.insert_setup_proposal_if_room(
            row,
            agent_id=agent_id,
            now_ms=row["created_at"],
            limit=MAX_PENDING_PER_AGENT if enforce_room else 10**6,
        )
        if not inserted:
            raise SetupProposalError(
                "too_many_pending",
                f"{agent_id} already has {MAX_PENDING_PER_AGENT} pending proposals (the limit is "
                f"{MAX_PENDING_PER_AGENT}); wait for the gateway owner to decide one",
            )

    # ── Internals ────────────────────────────────────────────────────────────

    def _now(self) -> int:
        return self._clock_ms() if self._clock_ms is not None else int(time.time() * 1000)

    async def _load(self, proposal_id: str) -> dict[str, Any]:
        row: dict[str, Any] | None = await self._storage.get_setup_proposal(str(proposal_id))
        if row is None:
            raise SetupProposalError("not_found", f"no setup proposal {proposal_id}")
        return row

    async def _preview(self, operations: list[dict[str, Any]], requester: Requester) -> _Preview:
        """Apply *operations* to a copy of the config and report what would change.

        Nothing is written: the copy's registry does not persist, and the live
        config is only compared against. Raises :class:`SetupProposalError` when
        an operation does not apply (unknown agent, id taken, bad match).
        """
        base = self.registry.config
        candidate = base.model_copy(deep=True)
        try:
            await apply_operations(
                AgentRegistry(candidate, persist_changes=False),
                operations,
                requester=requester,
                seeded=[],
                dry_run=True,
                workspace_root=self._workspace_root,
            )
        except SetupOperationError as exc:
            raise SetupProposalError("invalid_operation", str(exc)) from exc
        before = {_finding_key(f) for f in _doctor_findings(base) if f.severity == "error"}
        findings = _doctor_findings(candidate)
        new_errors = [
            f.to_dict() for f in findings if f.severity == "error" and _finding_key(f) not in before
        ]
        warnings = [f.to_dict() for f in findings if f.severity == "warn"]
        return _Preview(
            changes=config_changes(base, candidate),
            risks=assess_risks(base, operations, requester=requester, after=candidate),
            warnings=warnings,
            new_errors=new_errors,
            requires_console=requires_console(base, candidate, operations, requester=requester),
        )

    async def _verified_preview(
        self, row: dict[str, Any], requester: Requester, *, from_status: str
    ) -> _Preview:
        """Refuse, and record the refusal as a failure, unless the change still applies.

        Checks the config revision the proposal was filed on, re-runs the dry run
        and the doctor gate. A refusal moves the row from *from_status* to failed.
        """
        if config_revision(self.registry.config) != row["base_revision"]:
            await self._fail(
                row, self._now(), "stale_revision", STALE_MESSAGE, from_status=from_status
            )
            raise SetupProposalError("stale_revision", STALE_MESSAGE)
        try:
            if row.get("kind") == "revert":
                preview = await self._preview_revert(await self._load(row["revert_of"]), requester)
            else:
                preview = await self._preview(row["operations"], requester)
        except SetupProposalError as exc:
            await self._fail(row, self._now(), exc.code, exc.message, from_status=from_status)
            raise
        if preview.new_errors:
            message = "applying this would leave the routing config with errors"
            await self._fail(
                row,
                self._now(),
                "doctor_error",
                message,
                {"findings": preview.new_errors},
                from_status=from_status,
            )
            raise SetupProposalError(
                "doctor_error", message, details={"findings": preview.new_errors}
            )
        return preview

    async def reconcile_interrupted(self) -> list[str]:
        """Fail the proposals a stopped gateway left ``approved`` (run once, at boot).

        A row is claimed ``approved`` before its write, so a crash in between
        leaves it there. Nothing else can finish it, so it is marked failed with
        the reason ``interrupted`` and the requester is told to check the config.
        """
        rows = await self._storage.list_setup_proposals(status="approved", limit=1000)
        for row in rows:
            await self._fail(
                row,
                self._now(),
                "interrupted",
                "the gateway stopped while applying it",
                from_status="approved",
            )
        return [row["id"] for row in rows]

    async def _fail(
        self,
        row: dict[str, Any],
        now: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        from_status: str = "pending",
    ) -> dict[str, Any]:
        error: dict[str, Any] = {"code": code, "message": message}
        if details:
            error.update(details)
        return await self._finish(
            row,
            from_status=from_status,
            to_status="failed",
            now=now,
            fields={"result": {"error": error}},
        )

    async def _finish(
        self,
        row: dict[str, Any],
        *,
        from_status: str,
        to_status: str,
        now: int,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        """One conditional terminal transition, then the notice and the event."""
        payload = {"decided_at": now, **fields}
        moved = await self._storage.transition_setup_proposal(
            row["id"], from_status=from_status, to_status=to_status, now_ms=now, fields=payload
        )
        if not moved:
            raise SetupProposalError("already_decided", f"proposal {row['id']} was just decided")
        updated = await self._load(row["id"])
        await self._notify(updated)
        view = _view(updated)
        await self._emit(EVENT_DECIDED, {"proposal": view})
        return view

    async def _sweep(self, now: int) -> None:
        """Expire the pending proposals whose TTL ran out, telling each requester."""
        for proposal_id in await self._storage.expire_setup_proposals(now):
            row = await self._load(proposal_id)
            await self._notify(row)
            await self._emit(EVENT_DECIDED, {"proposal": _view(row)})
            log.info("setup.proposal.expired", proposal_id=proposal_id)

    async def _notify(self, row: dict[str, Any]) -> None:
        """Post the outcome into the requesting session as a transcript notice.

        ``inject_message`` appends it with ``internal_system`` provenance and
        starts no turn. The text carries no decision and no command: a
        decision is an operator RPC, and no agent turn can make one.
        """
        session_key = (row.get("requester") or {}).get("sessionKey")
        manager = self._session_manager
        if not session_key or manager is None or _QUIET.get():
            return
        try:
            await manager.inject_message(
                session_key,
                _notice(row),
                provenance={
                    "kind": "internal_system",
                    "source": "setup_proposal",
                    "proposal_id": row["id"],
                    "status": row["status"],
                },
            )
        except Exception as exc:  # the decision stands even if the notice cannot land
            log.warning("setup.proposal.notice_failed", proposal_id=row["id"], error=str(exc))

    def set_skill_names(self, provider: Callable[[], Iterable[str]] | None) -> None:
        """Say which skills are installed, so a custom role naming another is refused at filing."""
        self._skill_names = provider

    def _refuse_unknown_skills(self, operations: list[dict[str, Any]]) -> None:
        provider = self._skill_names
        if provider is None:
            return
        try:
            installed = list(provider())
        except Exception:  # noqa: BLE001 - no skill list: the doctor still reports unknown names
            return
        missing = unknown_skills(operations, installed)
        if missing:
            raise SetupProposalError(
                "invalid_operation",
                f"unknown skill(s) {', '.join(missing)}: no installed skill has that name; "
                "use a skill the gateway has, or leave skills out",
                details={"unknownSkills": missing},
            )

    def add_listener(self, listener: Emit) -> None:
        """Also send every event to *listener* (the channel cards), after the primary emit."""
        self._listeners.append(listener)

    def set_approval_channels(self, provider: Callable[[], dict[str, list[str]]]) -> None:
        """Say which chat channels can take a decision, for the tool's reply to the agent."""
        self._approval_channels = provider

    def approval_channels(self) -> dict[str, list[str]]:
        """Channel entries with setup approvers: ``buttons`` and ``codes`` (empty: console only)."""
        try:
            raw = self._approval_channels()
            return {key: [str(n) for n in raw.get(key, [])] for key in ("buttons", "codes")}
        except Exception:  # noqa: BLE001 - a hint, never a reason to fail a filing
            return {"buttons": [], "codes": []}

    async def _emit(
        self, event: str, payload: dict[str, Any], *, listeners_only: bool = False
    ) -> None:
        primary = [] if listeners_only or self._emit_fn is None else [self._emit_fn]
        targets = [*primary, *self._listeners]
        for target in targets:
            try:
                outcome = target(event, payload)
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception as exc:  # an event listener must not undo a decision
                log.warning("setup.proposal.emit_failed", event_name=event, error=str(exc))


async def broadcast_to_operators(event: str, payload: dict[str, Any]) -> None:
    """Send *event* to the proved operator connections, and to no other.

    A Control connection with any agent binding, ``unbound`` included, is not
    the operator: :mod:`agentos.gateway.rpc_setup` refuses it a decision, so it
    does not get the events that describe what it may decide.
    """
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.contract.events import fan_out_allowed
    from agentos.gateway.websocket import get_registry

    if not fan_out_allowed(event):
        return
    for conn in get_registry().all():
        access = conn.access
        if not access.admitted or access.surface is not ConnectionSurface.CONTROL:
            continue
        if access.agent is not None:
            continue
        try:
            await conn.send_event(event, payload)
        except Exception:  # noqa: BLE001 - one closed socket must not stop the rest
            continue


def _requester_of(row: dict[str, Any]) -> Requester:
    requester = row["requester"] or {}
    return Requester(
        agent_id=str(requester.get("agentId") or row["requester_agent_id"]),
        session_key=requester.get("sessionKey"),
        caller_kind=requester.get("callerKind"),
    )


_service: SetupProposalService | None = None


def set_setup_service(service: SetupProposalService | None) -> None:
    """Install the process's service (gateway boot); ``None`` turns proposals off."""
    global _service
    _service = service


def get_setup_service() -> SetupProposalService | None:
    return _service


__all__ = [
    "CHANNEL_SURFACES",
    "CONSOLE_REQUIRED_MESSAGE",
    "EVENT_CREATED",
    "EVENT_DECIDED",
    "MAX_PENDING_PER_AGENT",
    "PROPOSAL_TTL_MS",
    "STATUSES",
    "Decider",
    "SetupProposalError",
    "SetupProposalService",
    "broadcast_to_operators",
    "get_setup_service",
    "proposal_hash",
    "set_setup_service",
]
