"""Inventory and owner-only calls to enabled plugins."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
from agentos.gateway.plugin_runtime import gateway_method, plugin_rows
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher


async def plugin_inventory(ctx: RpcContext) -> list[dict[str, Any]]:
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


@get_dispatcher().method("plugins.call")
async def _plugins_call(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Dispatch only inside the plugin namespace. The core registry stays locked."""
    access = ctx.access
    if (
        not access.admitted
        or access.surface is not ConnectionSurface.CONTROL
        or agent_binding(ctx) is not None
        or access.operator_via not in ("desktop", "file", "proof")
        or (access.operator_via != "desktop" and access.local is not True)
    ):
        raise RpcHandlerError("plugins.operator_required", "Only the local owner can call plugins.")
    if not isinstance(params, dict) or not isinstance(params.get("method"), str):
        raise ValueError("method must be a plugin method name")
    arguments = params.get("params", {})
    if not isinstance(arguments, dict):
        raise ValueError("params must be an object")
    handler = gateway_method(ctx.tool_registry, params["method"])
    if handler is None:
        raise RpcHandlerError("plugins.unknown_method", "No such enabled plugin method.")
    try:
        result = await handler(arguments)
        if not isinstance(result, dict):
            raise TypeError("expected a JSON object")
        # Validate and detach the response before the transport serializes it.
        return {"result": json.loads(json.dumps(result, allow_nan=False))}
    except (Exception, SystemExit) as exc:
        # Plugin exceptions can contain credentials or private request data.
        raise RpcHandlerError("plugins.call_failed", "Plugin method failed.") from exc
