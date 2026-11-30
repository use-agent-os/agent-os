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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from agentos.agents.registry import AgentRegistry
from agentos.agents.roles import RoleApplication
from agentos.agents.setup_ops import (
    Requester,
    SetupOperationError,
    affected_agents_and_channels,
    apply_operations,
    assess_risks,
    config_changes,
    parse_operations,
    refuse_secret_text,
    requires_console,
    rollback_seeded,
)
from agentos.gateway.bindings import binding_doctor_rows
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_commit import (
    ConfigRevisionMismatchError,
    config_revision,
    pending_restart_metadata,
)
from agentos.health.evaluator import agent_binding_findings
from agentos.health.model import HealthFinding

log = structlog.get_logger(__name__)

PROPOSAL_TTL_MS = 30 * 60 * 1000
MAX_PENDING_PER_AGENT = 5
MAX_SUMMARY_CHARS = 300
STATUSES: tuple[str, ...] = ("pending", "approved", "denied", "expired", "failed", "applied")

EVENT_CREATED = "setup.proposal.created"
EVENT_DECIDED = "setup.proposal.decided"

#: The deciders that come from a chat channel: a button press and a typed code.
CHANNEL_SURFACES = frozenset({"channel", "channel_code"})
CONSOLE_REQUIRED_MESSAGE = (
    "this proposal changes an agent's own access or routing, or widens session access: "
    "approve it in the console"
)
STALE_MESSAGE = "the config changed after this was filed; ask the agent to propose again"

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

    def to_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {"kind": "operator", "connId": self.conn_id, "surface": self.surface}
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


def _notice(row: dict[str, Any]) -> str:
    """The message posted into the requesting session. It states a fact; it asks for nothing.

    The text is fixed wording plus the proposal id, its status and counts. The
    summary and every error message are left out: the agent wrote them, and this
    notice is read back to the agent as a user-side transcript entry.
    """
    pid = row["id"]
    status = row["status"]
    result = row.get("result") or {}
    if status == "applied":
        restart = (
            " The change needs a gateway restart to take effect."
            if result.get("restartRequired")
            else ""
        )
        count = len(result.get("applied") or [])
        return (
            f"AgentOS notice, not a request: the operator approved setup proposal {pid} "
            f"and {count} change(s) were applied.{restart} Tell the user the outcome."
        )
    if status == "denied":
        return (
            f"AgentOS notice, not a request: the operator denied setup proposal {pid}. "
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
    ) -> dict[str, Any]:
        """File a proposal. Raises :class:`SetupProposalError`; never writes config."""
        text = " ".join(str(summary or "").split())
        if not text:
            raise SetupProposalError(
                "invalid_summary", "summary is required: one sentence the operator reads"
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
        now = self._now()
        await self._sweep(now)
        pending = await self._storage.count_pending_setup_proposals(agent_id, now)
        if pending >= MAX_PENDING_PER_AGENT:
            raise SetupProposalError(
                "too_many_pending",
                f"{agent_id} already has {pending} pending proposals (the limit is "
                f"{MAX_PENDING_PER_AGENT}); wait for the operator to decide one",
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

        base_revision = config_revision(self.registry.config)
        requester_wire = {"agentId": agent_id, "sessionKey": session_key, "callerKind": caller_kind}
        proposal_id = f"sp_{secrets.token_hex(8)}"
        row: dict[str, Any] = {
            "id": proposal_id,
            "status": "pending",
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
                f"{MAX_PENDING_PER_AGENT}); wait for the operator to decide one",
            )
        view = _view(row)
        await self._emit(EVENT_CREATED, {"proposal": view})
        log.info(
            "setup.proposal.created",
            proposal_id=proposal_id,
            agent_id=agent_id,
            session_key=session_key,
            caller_kind=caller_kind,
            operations=len(operations),
        )
        return view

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
        if row.get("requires_console") and decider.surface in CHANNEL_SURFACES:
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
        try:
            # The batch restores the config if its write fails; rollback_seeded
            # removes the role workspaces the same failure would otherwise leave.
            async with self.registry.batch(expected_revision=row["base_revision"]):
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
        if not session_key or manager is None:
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

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        targets = [*([self._emit_fn] if self._emit_fn is not None else []), *self._listeners]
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
    from agentos.gateway.websocket import get_registry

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
