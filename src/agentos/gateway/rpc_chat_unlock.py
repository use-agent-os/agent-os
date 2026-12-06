"""RPC handlers for unlocking a browser chat (``gateway.chat_unlock``).

``chat.unlock`` is signed with the browser's passkey; ``chat.lock`` and
``chat.unlock.status`` take the session alone (locking is the safe
direction). Every other connection has no cap to lift: each method answers
``applies: false`` there and changes nothing.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.chat_unlock import CHANGED_EVENT, get_chat_unlocks, status_payload
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher
from agentos.gateway.rpc_approvals import require_human
from agentos.gateway.rpc_sessions import browser_session_of
from agentos.session.keys import canonicalize_session_key

_d = get_dispatcher()


def _session_key(params: dict | None) -> str:
    raw = params.get("sessionKey") if isinstance(params, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("params.sessionKey is required")
    return canonicalize_session_key(raw.strip())


def _changed(session: str, status: dict[str, Any]) -> None:
    """Tell that browser session's connections, and no other, what its chat is now."""
    from agentos.gateway.websocket import post_to_device_session

    post_to_device_session(session, CHANGED_EVENT, status)


def unlock_chat(ctx: RpcContext, session_key: str) -> dict[str, Any] | None:
    """Unlock *session_key* for the browser session behind a signed request.

    ``None`` when the caller is not a browser's passkey session or the request
    was not signed: nothing is unlocked. Otherwise the chat's status, which says
    ``unlocked: false`` when ``unlock_idle_minutes`` is 0.
    """
    browser = browser_session_of(ctx)
    if browser is None or ctx.signed is None:
        return None
    status = get_chat_unlocks().unlock(*browser, session_key, config=ctx.config)
    if status is None:
        return status_payload(session_key, ctx.config, applies=True)
    _changed(browser[1], status)
    return status


@_d.method("chat.unlock")
async def _handle_chat_unlock(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Let this chat run at the owner's mode for this browser session, until it lapses."""
    require_human(ctx, "Unlocking a chat")
    key = _session_key(params)
    if browser_session_of(ctx) is None:
        return status_payload(key, ctx.config, applies=False)
    if ctx.signed is None:
        raise RpcHandlerError(
            "device.signature_required", "Unlocking a chat takes a request signed by the passkey."
        )
    return unlock_chat(ctx, key) or status_payload(key, ctx.config, applies=True)


@_d.method("chat.lock")
async def _handle_chat_lock(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Lock this chat for this browser session now: its next tool call asks again."""
    key = _session_key(params)
    browser = browser_session_of(ctx)
    if browser is None:
        return status_payload(key, ctx.config, applies=False)
    get_chat_unlocks().lock(*browser, key)
    status = status_payload(key, ctx.config, applies=True)
    _changed(browser[1], status)
    return status


@_d.method("chat.unlock.status")
async def _handle_chat_unlock_status(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Whether this chat is unlocked for this browser session, and until when."""
    key = _session_key(params)
    browser = browser_session_of(ctx)
    if browser is None:
        return status_payload(key, ctx.config, applies=False)
    return get_chat_unlocks().status(*browser, key, config=ctx.config)
