"""``setup.proposals.code``: the one-time code for approving a proposal from a chat channel.

A channel without buttons (email) approves with ``/approve-setup <id> <code>`` in a
direct message. The code is minted here, for a proved operator only, and returned to the
caller: the console (or desktop) shows it. It is never sent over a channel, so typing it
proves the person at the channel also holds the console.

This module sits beside :mod:`agentos.gateway.rpc_setup` and asks it who may decide, so the
two cannot drift: whatever proof the decision RPCs require, this one requires.
"""

from __future__ import annotations

from typing import Any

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
    "no_approvers": "setup.no_approvers",
    "approver_required": "setup.approver_required",
    "code_limit": "setup.code_limit",
    "unavailable": "setup.unavailable",
    "console_required": "setup.console_required",
}


@_d.method("setup.approvers.list")
async def _handle_setup_approvers_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The channels that approve with a one-time code and who each may give one to."""
    from agentos.gateway.rpc_setup import require_operator
    from agentos.gateway.setup_channels import get_setup_channel_approvals

    require_operator(ctx, "Listing setup approvers")
    approvals = get_setup_channel_approvals()
    if approvals is None:
        raise RpcUnavailableError("Channel approvals are not available in this gateway")
    return {"codeChannels": approvals.code_approvers()}


@_d.method("setup.proposals.code")
async def _handle_setup_proposals_code(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Mint a one-time code. Params: ``id``, ``channel`` (with setup approvers), ``approver?``."""
    from agentos.gateway.rpc_setup import proposal_id_param, require_operator
    from agentos.gateway.setup_channels import get_setup_channel_approvals
    from agentos.gateway.setup_proposals import SetupProposalError

    require_operator(ctx, "Issuing a setup approval code")
    proposal_id = proposal_id_param(params)
    channel = params.get("channel") if isinstance(params, dict) else None
    if not isinstance(channel, str) or not channel.strip():
        raise ValueError("params.channel must be the name of a channel with setup approvers")
    approver = params.get("approver") if isinstance(params, dict) else None
    if approver is not None and (not isinstance(approver, str) or not approver.strip()):
        raise ValueError("params.approver must be a platform user id")
    approvals = get_setup_channel_approvals()
    if approvals is None:
        raise RpcUnavailableError("Channel approvals are not available in this gateway")
    try:
        return await approvals.mint_code(
            proposal_id, channel=channel.strip(), approver=approver.strip() if approver else None
        )
    except SetupProposalError as exc:
        raise RpcHandlerError(
            _ERROR_CODES.get(exc.code, "setup.refused"),
            exc.message,
            details={"reason": exc.code, **exc.details},
        ) from exc
