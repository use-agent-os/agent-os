"""``/permissions`` (``/elevated``) typed in your own direct message.

The console and the CLI set a session's permission mode from the terminal or the
browser. In a chat only your own direct message may (``routing.is_owner_dm_route``),
and only ``ask`` or ``auto``: Bypass is never offered in a chat, because a phone
account is easier to take over than the console, and the chat never runs above the
owner's own mode (``permissions.mode``). Anywhere else the command answers with
:data:`REFUSAL` and changes nothing.

The mode is kept in process memory for that one session key, as the elevation token
it travels as (``on`` for Ask, ``bypass`` for Auto; ``agentos.permission_modes``): a
restart, ``/new``, ``/reset`` or deleting the session clears it, and no other session
(a subagent, a console session, another chat) ever reads it. It is never written to
config.
"""

from __future__ import annotations

from typing import Any

from agentos.permission_modes import public_mode_name
from agentos.permissions import OWNER_DM_ELEVATED_MODES
from agentos.util.bounded_registry import BoundedRegistry

REFUSAL = (
    "/permissions works only in your own direct message with this bot. "
    "Change permissions from the console or the CLI."
)
USAGE = "Usage: /permissions ask | auto | default | status"

_overrides: BoundedRegistry[str, str] = BoundedRegistry(
    name="chat_permissions._overrides",
    session_of=lambda key, _value: key,
)


def session_mode(session_key: str | None) -> str | None:
    """The mode ``/permissions`` set on this direct-message session, if any."""
    key = (session_key or "").strip()
    return _overrides.get(key) if key else None


def set_session_mode(session_key: str, mode: str | None) -> None:
    """Set (``on`` / ``bypass``) or clear (``None``) the session's mode."""
    key = session_key.strip()
    if not key:
        raise ValueError("session_key is required")
    if mode is None:
        _overrides.pop(key, None)
        return
    if mode not in OWNER_DM_ELEVATED_MODES:
        raise ValueError("mode must be on, bypass or off")
    _overrides[key] = mode


def forget_session(session_key: str) -> None:
    """Drop what this chat session was granted: its mode, remembered approvals, and
    "Allow for this session" on its prompts still showing.

    Called when the session starts over (``/reset``, ``/new``, ``sessions.reset`` from
    any surface), so none of them outlives the conversation it was granted in.
    """
    from agentos.gateway.approval_custody import forget_owner_dm_prompts

    key = (session_key or "").strip()
    if not key:
        return
    _overrides.pop(key, None)
    _forget_approvals(key)
    forget_owner_dm_prompts(key)


#: What the owner types -> the session's elevation token (``None`` clears it).
_CHAT_ARGS: dict[str, str | None] = {
    "ask": "on",
    "on": "on",
    "auto": "bypass",
    "default": None,
    "off": None,
    "reset": None,
}


def apply_command(
    session_key: str, args: str, *, owner_dm_mode: str | None, default_elevated: str | None
) -> dict[str, Any]:
    """Run ``/permissions <args>`` for your own direct message's session.

    ``status`` (or nothing) shows the mode, ``ask`` and ``auto`` set it for this
    session, ``default`` clears the session's mode so the owner's own applies again.
    ``bypass`` is refused: a phone account is easier to take over than the console.
    Any change also forgets this session's remembered approvals, as the CLI's does.
    """
    from agentos.gateway.routing import owner_dm_elevation

    words = args.split()
    arg = words[0].lower() if words else "status"
    if arg != "status" and arg not in _CHAT_ARGS:
        if arg in {"bypass", "full"}:
            text = (
                "/permissions bypass is not available in a chat. Use /permissions auto "
                "here, or set Bypass from the console."
            )
        else:
            text = f"Unknown permissions mode: {arg}. {USAGE}"
        return {"ok": False, "text": text}
    if arg != "status":
        set_session_mode(session_key, _CHAT_ARGS[arg])
        _forget_approvals(session_key)
    requested = session_mode(session_key)
    effective = owner_dm_elevation(requested or owner_dm_mode, default_elevated)
    return {
        "ok": True,
        "mode": public_mode_name(requested) or "default",
        "effective": public_mode_name(effective) or "sandboxed",
        "text": _describe(arg, requested, effective),
    }


def _forget_approvals(session_key: str) -> None:
    from agentos.application.intent_cache import get_intent_cache

    get_intent_cache().forget_session(session_key)


def _describe(arg: str, requested: str | None, effective: str | None) -> str:
    if effective is None:
        now = "sandboxed (the console runs under the sandbox)"
    elif effective == "on":
        now = "ask - every file change and command asks here first"
    else:
        now = "auto - ordinary work runs; risky commands and protected files ask here"
    requested_name = public_mode_name(requested)
    if arg == "status":
        source = f"session mode {requested_name}" if requested_name else "no session mode"
        return f"permissions: {now} ({source})."
    lead = (
        "Session mode cleared; your default applies."
        if requested is None
        else f"Session mode set to {requested_name}."
    )
    capped = requested is not None and effective != requested
    cap = " Capped at your default mode (permissions.mode)." if capped else ""
    return f"{lead}{cap} Now: {now}. Remembered approvals for this chat cleared."
