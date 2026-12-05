"""RPC for paired devices (``gateway.devices``).

Only the session exchange lives here so far: pairing, listing and revoking
arrive with the pairing codes.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.devices import DEVICE_SESSION_HEADER, get_device_registry
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher

_dispatcher = get_dispatcher()


@_dispatcher.method("devices.session.create")
async def _devices_session_create(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """A bearer session for the device that signed this connection.

    A plain HTTP request cannot answer a challenge, so a device that proved
    its key on the WebSocket takes a session here and sends it in the
    ``x-agentos-device-session`` header (uploads, the HTTP RPC). Only a
    connection whose own key signed the handshake gets one: not an agent's
    connection, not a local one, and not a connection that is itself riding
    on a session, which could otherwise outlive a session's longest life by
    trading each one for the next.
    """
    access = ctx.access
    if access.operator_via != "device" or not access.device_id or not access.device_signed:
        raise RpcHandlerError(
            "devices.proof_required",
            "Only a connection a paired device signed can take a device session.",
        )
    registry = get_device_registry()
    if registry.standing(access.device_id) is None:
        raise RpcHandlerError("devices.unknown", "This device is no longer paired.")
    session, expires_at = registry.sessions.mint(access.device_id)
    return {"session": session, "expiresAt": expires_at, "header": DEVICE_SESSION_HEADER}
