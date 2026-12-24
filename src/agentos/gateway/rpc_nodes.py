"""Operator inventory of online nodes. Declarations never authorize execution.

Neither does an approval (``node.pair.*``, ``gateway.node_approvals``): it
records which of a node's declared commands the operator agreed to, for the
invoke path to require once there is one. No node command can be invoked.
"""

from __future__ import annotations

import re
from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
from agentos.gateway.devices import get_device_registry
from agentos.gateway.node_approvals import (
    NodeApprovalsFullError,
    NodeApprovalsLockedError,
    NodeApprovalsWriteError,
    get_node_approvals,
    is_dangerous,
)
from agentos.gateway.protocol import ConnectParams
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def declaration(params: ConnectParams) -> dict[str, Any]:
    """Retain only bounded identifiers, never credentials or the peer's environment."""
    caps, commands, permissions = params.caps or [], params.commands or [], params.permissions or {}
    if any(
        len(group) > 64 or any(not _NAME.fullmatch(k) for k in group)
        for group in (caps, commands, permissions)
    ):
        raise ValueError("Invalid node capabilities, commands or permissions")
    return {
        "caps": sorted(set(caps)),
        "commands": sorted(set(commands)),
        "permissions": dict(permissions),
    }


def _online(ctx: RpcContext) -> dict[str, Any]:
    """The live node connections by id, for the operator and nobody else."""
    from agentos.gateway.websocket import get_registry

    if (
        not ctx.access.admitted
        or ctx.access.surface is not ConnectionSurface.CONTROL
        or not ctx.access.operator_via
        or agent_binding(ctx) is not None
    ):
        raise RpcHandlerError("node.operator_required", "Only the operator can inspect nodes.")
    return {
        conn.conn_id: conn
        for conn in get_registry().all()
        if conn.access.surface is ConnectionSurface.NODE
        and conn.authenticated
        and conn.node_declaration is not None
        and not conn._cut_off
        and not conn._closing
    }


def _identity(conn: Any) -> str | None:
    """The paired device a node's connection proved, or ``None``.

    The one identity a node has that it cannot make up: the device whose own
    key signed this connection's challenge, in a registry whose seal has been
    checked. A device session, an agent's connection and everything the peer
    wrote about itself are not one.
    """
    access = conn.access
    if not access.device_id or not access.device_signed or agent_binding(conn) is not None:
        return None
    if get_device_registry().standing(access.device_id) != "verified":
        return None
    return str(access.device_id)


def _view(conn: Any) -> dict[str, Any]:
    declared = conn.node_declaration
    device_id = _identity(conn)
    approval: dict[str, Any] = {
        "state": "none",
        "commands": [],
        "caps": [],
        "permissions": {},
        "scope": None,
        "decidedAt": None,
    }
    if device_id is not None:
        approvals = get_node_approvals()
        record = approvals.get(device_id)
        if not approvals.verified():
            approval["state"] = "locked"
        elif record is not None:
            # What the node declares beyond the record is covered by nothing:
            # the record stays as the operator made it and the node waits.
            pending = "approved" if record.covers(declared) else "pending"
            approval = {
                "state": "rejected" if record.state == "rejected" else pending,
                "commands": list(record.commands),
                "caps": list(record.caps),
                "permissions": dict(record.permissions),
                "scope": record.scope,
                "decidedAt": record.decided_at,
            }
    return {
        "id": conn.conn_id,
        "connectedAt": conn.connected_at,
        **declared,
        "deviceId": device_id,
        "approval": approval,
    }


def _node(params: dict | None, ctx: RpcContext) -> Any:
    nodes = _online(ctx)
    node_id = (params or {}).get("id")
    if not isinstance(node_id, str) or node_id not in nodes:
        raise RpcHandlerError("node.unavailable", "No such connected node.")
    return nodes[node_id]


def _decide(conn: Any, state: Any, commands: list[str]) -> dict[str, Any]:
    """Record the operator's decision for the device behind *conn*; returns the node's view."""
    device_id = _identity(conn)
    if device_id is None:
        raise RpcHandlerError(
            "node.identity_required",
            "This node did not connect with a paired device's key, so there is nothing "
            "stable to keep a decision for. Pair the node's device and connect with its key.",
        )
    declared = conn.node_declaration
    approved = state == "approved"
    try:
        get_node_approvals().put(
            device_id,
            state,
            commands=commands,
            caps=declared["caps"] if approved else (),
            permissions=declared["permissions"] if approved else {},
        )
    except NodeApprovalsLockedError as exc:
        raise RpcHandlerError("node.pair.locked", str(exc)) from exc
    except NodeApprovalsFullError as exc:
        raise RpcHandlerError("node.pair.full", str(exc)) from exc
    except NodeApprovalsWriteError as exc:
        raise RpcHandlerError("node.pair.not_persisted", str(exc)) from exc
    return _view(conn)


@get_dispatcher().method("node.list")
async def _node_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return {"nodes": [_view(conn) for conn in _online(ctx).values()]}


@get_dispatcher().method("node.describe")
async def _node_describe(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return _view(_node(params, ctx))


@get_dispatcher().method("node.pair.list")
async def _node_pair_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Every recorded decision, for nodes online or not. A record grants nothing."""
    _online(ctx)
    try:
        records = get_node_approvals().list()
    except NodeApprovalsLockedError as exc:
        raise RpcHandlerError("node.pair.locked", str(exc)) from exc
    return {
        "approvals": [
            {
                "deviceId": record.device_id,
                "state": record.state,
                "commands": list(record.commands),
                "caps": list(record.caps),
                "permissions": dict(record.permissions),
                "scope": record.scope,
                "decidedAt": record.decided_at,
            }
            for record in records
        ]
    }


@get_dispatcher().method("node.pair.approve")
async def _node_pair_approve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Record the operator's approval of what a connected node declares now.

    The record is what a future invoke path will require; it runs nothing and
    grants nothing today. Every declared command that is not dangerous is
    approved. A dangerous one (``screen.capture``, ``camera.*``,
    ``system.run``) is approved only when ``dangerous`` names it as the node
    declared it. The call replaces the device's earlier decision whole.
    """
    conn = _node(params, ctx)
    access = ctx.access
    # Stricter than reading: only a proof from the gateway's own machine, as
    # for pairing a device. A paired device elsewhere is refused by its class.
    if access.operator_via not in ("desktop", "file", "proof") or (
        access.operator_via != "desktop" and access.local is not True
    ):
        raise RpcHandlerError(
            "node.operator_required",
            "Approving a node is for the gateway's owner, on the machine that runs the gateway.",
        )
    declared: list[str] = conn.node_declaration["commands"]
    named = (params or {}).get("dangerous")
    named = [] if named is None else named
    if (
        not isinstance(named, list)
        or len(named) > 64
        or any(
            not isinstance(name, str) or name not in declared or not is_dangerous(name)
            for name in named
        )
    ):
        raise RpcHandlerError(
            "node.pair.invalid",
            "dangerous must list dangerous commands this node declares, as it declares them.",
        )
    return _decide(
        conn, "approved", [name for name in declared if not is_dangerous(name) or name in named]
    )


@get_dispatcher().method("node.pair.reject")
async def _node_pair_reject(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Record that the operator refused a connected node; nothing of it stays approved."""
    return _decide(_node(params, ctx), "rejected", [])


@get_dispatcher().method("node.pair.remove")
async def _node_pair_remove(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Forget the decision recorded for a device, whether its node is online or not."""
    _online(ctx)
    device_id = (params or {}).get("deviceId")
    if not isinstance(device_id, str) or not device_id:
        raise ValueError("deviceId is required")
    try:
        return {"removed": get_node_approvals().remove(device_id)}
    except NodeApprovalsLockedError as exc:
        raise RpcHandlerError("node.pair.locked", str(exc)) from exc
    except NodeApprovalsWriteError as exc:
        raise RpcHandlerError("node.pair.not_persisted", str(exc)) from exc
