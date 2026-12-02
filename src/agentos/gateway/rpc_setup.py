"""Operator-only RPCs for setup proposals (``setup.proposals.*``).

Reading needs a connection that is not an agent's. Deciding needs a proved
operator: a connection with no agent binding at all. ``unbound`` is refused
for a decision even though it is accepted for a read. An unbound connection
proves nothing, and an agent process that lost its token is unbound too
(``gateway.agent_surface``, rule 7), so treating it as the operator would let
an agent approve its own proposal.

The service module is imported inside :func:`_run`, not at the top: it imports
the agent registry, and this module is imported while the gateway package
itself is still loading.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from agentos.gateway.agent_surface import agent_binding, recognized_agent
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
)

_d = get_dispatcher()

_ERROR_CODES: dict[str, str] = {
    "not_found": "setup.not_found",
    "already_decided": "setup.already_decided",
    "expired": "setup.expired",
    "hash_mismatch": "setup.hash_mismatch",
    "stale_revision": "setup.stale_revision",
    "doctor_error": "setup.doctor_error",
    "apply_failed": "setup.apply_failed",
    "invalid_operation": "setup.invalid_operation",
    "invalid_summary": "setup.invalid_summary",
    "invalid_reason": "setup.invalid_reason",
    "too_many_pending": "setup.too_many_pending",
    "invalid_status": "setup.invalid_status",
    "console_required": "setup.console_required",
    "revert_conflict": "setup.revert_conflict",
    "not_revertable": "setup.not_revertable",
    "already_reverted": "setup.already_reverted",
}


def _refuse_agent_read(ctx: RpcContext, action: str) -> None:
    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "setup.operator_required",
            f"{action} is the user's; an agent cannot read setup proposals.",
            details=binding.to_dict(),
        )


def require_operator(ctx: RpcContext, action: str) -> Any:
    """The :class:`Decider` for a proved operator; refuse an agent or an unproved connection."""
    from agentos.gateway.setup_proposals import Decider

    binding = agent_binding(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "setup.operator_required",
            f"{action} is the user's decision; an agent cannot make it, and a connection "
            "that proves no owner secret cannot make it either. Ask the user to decide it "
            "in the app or with `agentos`.",
            details=binding.to_dict(),
        )
    surface = getattr(getattr(ctx, "access", None), "surface", None)
    return Decider(conn_id=ctx.conn_id, surface=str(getattr(surface, "value", surface) or ""))


async def _run(call: Callable[[Any], Awaitable[Any]]) -> Any:
    """Run *call* against the installed service, mapping its refusals to RPC errors."""
    from agentos.gateway.setup_proposals import SetupProposalError, get_setup_service

    service = get_setup_service()
    if service is None:
        raise RpcUnavailableError("Setup proposals are not available in this gateway")
    try:
        return await call(service)
    except SetupProposalError as exc:
        raise RpcHandlerError(
            _ERROR_CODES.get(exc.code, "setup.refused"),
            exc.message,
            details={"reason": exc.code, **exc.details},
        ) from exc


def proposal_id_param(params: dict | None) -> str:
    """``params.id`` as a proposal id string; ``ValueError`` when absent or not a string."""
    if not isinstance(params, dict):
        raise ValueError("params.id is required")
    value = params.get("id")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("params.id must be a proposal id")
    return value.strip()


@_d.method("setup.proposals.list")
async def _handle_setup_proposals_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    from agentos.gateway.setup_proposals import STATUSES

    _refuse_agent_read(ctx, "Listing setup proposals")
    status = params.get("status") if isinstance(params, dict) else None
    if status is not None and (not isinstance(status, str) or status not in STATUSES):
        raise ValueError(f"params.status must be one of {', '.join(STATUSES)}")
    limit = params.get("limit", 50) if isinstance(params, dict) else 50
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError("params.limit must be an integer from 1 to 200")
    proposals = await _run(lambda s: s.list_proposals(status=status, limit=limit))
    return {"proposals": proposals}


@_d.method("setup.proposals.get")
async def _handle_setup_proposals_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    _refuse_agent_read(ctx, "Reading a setup proposal")
    proposal_id = proposal_id_param(params)
    return {"proposal": await _run(lambda s: s.get(proposal_id))}


@_d.method("setup.proposals.approve")
async def _handle_setup_proposals_approve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Approve and apply. Needs the proposal id and the ``contentHash`` that ``get`` returned."""
    decider = require_operator(ctx, "Approving a setup proposal")
    proposal_id = proposal_id_param(params)
    content_hash = params.get("contentHash") if isinstance(params, dict) else None
    if not isinstance(content_hash, str) or not content_hash:
        raise ValueError("params.contentHash is required: the hash setup.proposals.get returned")
    proposal = await _run(
        lambda s: s.approve(proposal_id, content_hash=content_hash, decider=decider)
    )
    return {"proposal": proposal, "restartRequired": bool(proposal["result"]["restartRequired"])}


@_d.method("setup.proposals.deny")
async def _handle_setup_proposals_deny(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    decider = require_operator(ctx, "Denying a setup proposal")
    proposal_id = proposal_id_param(params)
    reason = params.get("reason") if isinstance(params, dict) else None
    if reason is not None and not isinstance(reason, str):
        raise ValueError("params.reason must be a string")
    proposal = await _run(lambda s: s.deny(proposal_id, reason=reason, decider=decider))
    return {"proposal": proposal}


@_d.method("setup.proposals.revert")
async def _handle_setup_proposals_revert(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Undo an applied proposal now (the inverse change). Params: ``id`` of the applied one.

    Refused with ``setup.revert_conflict`` (and the paths) when the config changed since in
    a way the undo would overwrite. The undo is recorded as a proposal of its own.
    """
    decider = require_operator(ctx, "Undoing a setup proposal")
    proposal_id = proposal_id_param(params)
    proposal = await _run(lambda s: s.revert(proposal_id, decider=decider))
    return {"proposal": proposal, "restartRequired": bool(proposal["result"]["restartRequired"])}
