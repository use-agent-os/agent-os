"""``operator.unlock.*``: how the web console becomes the operator without the file secret.

``agentos console --unlock`` (the operator's terminal, proved by the operator file) asks the
running gateway for a **single-use nonce** with ``operator.unlock.mint``. The link it prints
carries only ``#unlock=<nonce>``. The console redeems it over its own WebSocket with
``operator.unlock.redeem``: the gateway spends the nonce, makes *that connection* the operator's
and returns a **session proof** the browser remembers and presents as ``auth.operatorProof``
every time it connects. The proof is minted by the gateway and kept as a digest in the gateway
database (``gateway.operator_proofs``): it survives a restart, lives ``[setup]
console_remember_days`` (30) after its last use, is listed with ``operator.session.list`` and
ended with ``operator.session.revoke`` (the browser forgets itself) or
``operator.session.forget`` (by id). The file secret never leaves the CLI and never appears in
a URL.

Redemption is refused to any connection the gateway recognizes as an agent's (token, process or
exec window); it is not refused to an unbound one (no token, no window, no process the gateway
can see: process detection is absent on macOS and defeated by ``setsid``). Redemption therefore
trusts the nonce's secrecy: it must only travel through the terminal output the user copies
into their own browser (``--unlock`` never opens a browser, whose argv an agent's detached
process could read). It is not protected against an unbound agent process that can read that
output or the browser's address bar during the 120 s window.

``operator.session.revoke_all`` (``agentos console --lock-all``) ends every session proof. A
remembered browser's storage can be read by any process running as the same OS user, so the
proof is the operator's standing for as long as it lives; an agent-bound connection (token,
process, exec window, unbound) can neither present one nor list or revoke them.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import (
    agent_binding,
    get_agent_surface,
    recognized_agent,
)
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher

_d = get_dispatcher()


def _params(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    return params


@_d.method("operator.unlock.mint")
async def _handle_unlock_mint(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """A fresh single-use nonce for a console link. The caller must be the operator."""
    binding = agent_binding(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "operator.operator_required",
            "Unlocking the console is the gateway owner's step: only a connection that proved "
            "it is the gateway owner can ask for an unlock link.",
            details=binding.to_dict(),
        )
    nonce, ttl_s = get_agent_surface().mint_unlock_nonce()
    return {"nonce": nonce, "expiresInMs": int(ttl_s * 1000)}


@_d.method("operator.unlock.redeem")
async def _handle_unlock_redeem(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Spend a nonce: this connection becomes the operator's, and gets a session proof."""
    nonce = _params(params).get("nonce")
    agent = recognized_agent(ctx)
    if agent is not None:
        # Not spent: the operator's own console may still redeem it.
        raise RpcHandlerError(
            "operator.operator_required",
            "An agent's connection cannot unlock the console.",
            details=agent.to_dict(),
        )
    if ctx.access.surface != ConnectionSurface.CONTROL or ctx.grant_operator is None:
        raise RpcHandlerError("operator.unlock_unavailable", "This connection cannot be unlocked.")
    surface = get_agent_surface()
    proof = surface.redeem_unlock_nonce(nonce, _params(params).get("label"))
    if proof is None:
        raise RpcHandlerError(
            "operator.unlock_invalid",
            "This unlock link was already used or has expired. Run `agentos console --unlock` "
            "again.",
        )
    ctx.grant_operator()
    await surface.proofs.flush()
    return {
        "proof": proof,
        "operator": {"proved": True, "via": None, "presented": True},
        "rememberedDays": surface.proofs.lifetime_days(),
    }


@_d.method("operator.session.revoke")
async def _handle_session_revoke(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Revoke a session proof (a tab locking itself). Params: ``proof``."""
    if agent_binding(ctx) is not None:
        raise RpcHandlerError(
            "operator.operator_required", "Only the gateway owner can lock a console session."
        )
    proof = _params(params).get("proof")
    surface = get_agent_surface()
    revoked = surface.revoke_session_proof(proof)
    await surface.proofs.flush()
    return {"revoked": revoked}


@_d.method("operator.session.revoke_all")
async def _handle_session_revoke_all(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Revoke every console session proof and unspent nonce (``agentos console --lock-all``)."""
    if agent_binding(ctx) is not None:
        raise RpcHandlerError(
            "operator.operator_required", "Only the gateway owner can lock every console session."
        )
    surface = get_agent_surface()
    revoked = surface.revoke_all_session_proofs()
    await surface.proofs.flush()
    return {"revoked": revoked}


@_d.method("operator.session.list")
async def _handle_session_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The remembered browsers. Params: ``proof`` (optional) marks the caller's own one."""
    if agent_binding(ctx) is not None:
        raise RpcHandlerError(
            "operator.operator_required", "Only the gateway owner can list remembered consoles."
        )
    store = get_agent_surface().proofs
    current = params.get("proof") if isinstance(params, dict) else None
    return {"sessions": store.list(current), "lifetimeDays": store.lifetime_days()}


@_d.method("operator.session.forget")
async def _handle_session_forget(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Forget one remembered browser by the ``id`` the list shows."""
    if agent_binding(ctx) is not None:
        raise RpcHandlerError(
            "operator.operator_required", "Only the gateway owner can forget a remembered console."
        )
    surface = get_agent_surface()
    forgotten = surface.proofs.revoke_id(_params(params).get("id"))
    await surface.proofs.flush()
    return {"forgotten": forgotten}


@_d.method("operator.session.remember")
async def _handle_session_remember(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Remember this browser: mint it a proof. For a console unlocked by the pasted secret.

    The caller must already be the operator (a proved connection); it gets the same durable
    proof an unlock link gives.
    """
    if agent_binding(ctx) is not None or ctx.access.surface != ConnectionSurface.CONTROL:
        raise RpcHandlerError(
            "operator.operator_required",
            "Only the gateway owner, on a proved connection, can remember a console.",
        )
    surface = get_agent_surface()
    proof = surface.proofs.mint(_params(params).get("label"))
    await surface.proofs.flush()
    return {"proof": proof, "rememberedDays": surface.proofs.lifetime_days()}
