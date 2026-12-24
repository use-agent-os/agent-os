"""Read-only inventory of installed plugins and what the enabled ones loaded."""

from __future__ import annotations

import asyncio
from typing import Any

from agentos.gateway.plugin_runtime import plugin_rows
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher


async def plugin_inventory(ctx: RpcContext) -> list[dict[str, Any]]:
    from agentos.gateway.agent_surface import agent_binding

    if agent_binding(ctx) is not None or not getattr(
        getattr(ctx, "access", None), "operator_via", None
    ):
        raise RpcHandlerError(
            "plugins.operator_required", "Only the owner can list installed plugins."
        )
    return await asyncio.to_thread(plugin_rows)


@get_dispatcher().method("plugins.list")
async def _plugins_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return {"plugins": await plugin_inventory(ctx)}
