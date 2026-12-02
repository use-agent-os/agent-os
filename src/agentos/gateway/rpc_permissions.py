"""``/permissions`` (``/elevated``) from a chat: ``permissions.chat``.

Only a channel slash command reaches this method, and it acts only on the chat's own
session, read from the route the gateway built for the message
(``RpcContext.originating_envelope``), never from params. Only your own direct
message may change anything (``routing.is_owner_dm_route``); every other chat gets
``chat_permissions.REFUSAL``. See :mod:`agentos.gateway.chat_permissions`.
"""

from __future__ import annotations

from typing import Any

import structlog

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.chat_permissions import REFUSAL, apply_command
from agentos.gateway.rpc.registry import RpcContext, get_dispatcher
from agentos.permissions import configured_default_elevated, configured_owner_dm_mode

log = structlog.get_logger(__name__)

_d = get_dispatcher()


@_d.method("permissions.chat", frozenset({ConnectionSurface.CHANNEL}))
async def _handle_permissions_chat(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    from agentos.gateway.routing import RouteEnvelope, is_owner_dm_route

    envelope = ctx.originating_envelope
    owner_dm_mode = configured_owner_dm_mode(ctx.config)
    if not isinstance(envelope, RouteEnvelope) or not is_owner_dm_route(envelope, owner_dm_mode):
        log.warning(
            "channel.permissions_refused",
            session_key=getattr(envelope, "session_key", None),
            channel=getattr(envelope, "channel_name", None),
        )
        return {"ok": False, "refused": True, "text": REFUSAL}
    args = (params or {}).get("args")
    result = apply_command(
        envelope.session_key,
        args if isinstance(args, str) else "",
        owner_dm_mode=owner_dm_mode,
        default_elevated=configured_default_elevated(ctx.config),
    )
    if result.get("ok"):
        log.info(
            "channel.permissions_set",
            session_key=envelope.session_key,
            mode=result.get("mode"),
            effective=result.get("effective"),
        )
    return result
