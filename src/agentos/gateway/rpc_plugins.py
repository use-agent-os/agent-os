"""Read-only inventory of installed plugin manifests."""

from __future__ import annotations

import asyncio
from typing import Any

from agentos.gateway.plugin_discovery import discover_plugins
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher


async def plugin_inventory(ctx: RpcContext) -> list[dict[str, str]]:
    from agentos.gateway.agent_surface import agent_binding

    if agent_binding(ctx) is not None or not getattr(
        getattr(ctx, "access", None), "operator_via", None
    ):
        raise RpcHandlerError(
            "plugins.operator_required", "Only the owner can list installed plugins."
        )
    return await asyncio.to_thread(discover_plugins)


@get_dispatcher().method("plugins.list")
async def _plugins_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return {"plugins": await plugin_inventory(ctx)}
