"""Operator inventory of online nodes. Declarations never authorize execution."""

from __future__ import annotations

import re
from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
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


def _online(ctx: RpcContext) -> dict[str, dict[str, Any]]:
    from agentos.gateway.websocket import get_registry

    if (
        not ctx.access.admitted
        or ctx.access.surface is not ConnectionSurface.CONTROL
        or not ctx.access.operator_via
        or agent_binding(ctx) is not None
    ):
        raise RpcHandlerError("node.operator_required", "Only the operator can inspect nodes.")
    return {
        conn.conn_id: {
            "id": conn.conn_id,
            "connectedAt": conn.connected_at,
            **conn.node_declaration,
        }
        for conn in get_registry().all()
        if conn.access.surface is ConnectionSurface.NODE
        and conn.authenticated
        and conn.node_declaration is not None
        and not conn._cut_off
        and not conn._closing
    }


@get_dispatcher().method("node.list")
async def _node_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return {"nodes": list(_online(ctx).values())}


@get_dispatcher().method("node.describe")
async def _node_describe(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    nodes = _online(ctx)
    node_id = (params or {}).get("id")
    if not isinstance(node_id, str) or node_id not in nodes:
        raise RpcHandlerError("node.unavailable", "No such connected node.")
    return nodes[node_id]
