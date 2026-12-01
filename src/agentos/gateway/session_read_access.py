"""Who may read a session's children and workspace changes over RPC.

One decision for ``sessions.children``, ``checkpoints.summary`` and
``checkpoints.diff``, so a finer session-visibility rule can replace it in one
place:

- Channels and nodes may not. The methods are registered Control-only, so the
  dispatcher already refuses them; this check holds the same line for a
  handler reached some other way.
- A Control connection the gateway recognises as an agent's (token, process
  or window binding, see :mod:`agentos.gateway.agent_surface`) reads only its
  own session, plus, where the method allows it, the sessions that session
  spawned and ``[session_access]`` lets it see (the check the session tools
  use, :func:`agentos.tools.builtin.sessions.session_access_denial`; under
  ``visibility = "self"`` that is none). A binding without a session reads
  nothing.
- Any other admitted Control connection (the operator's CLI and web console)
  may read any session.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import recognized_agent
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.session_services import get_session_storage
from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id


def _forbidden(session_key: str, reason: str, message: str) -> RpcHandlerError:
    return RpcHandlerError(
        ErrorCode.FORBIDDEN,
        message,
        details={"code": "session.read_forbidden", "key": session_key, "reason": reason},
    )


async def _parent_of(ctx: Any, session_key: str) -> str | None:
    storage = get_session_storage(getattr(ctx, "session_manager", None))
    getter = getattr(storage, "get_session", None)
    if not callable(getter):
        return None
    session = await getter(session_key)
    parent = getattr(session, "spawned_by", None) or getattr(session, "parent_session_key", None)
    return canonicalize_session_key(parent) if isinstance(parent, str) and parent else None


async def _visibility_denial(
    ctx: Any, agent_id: str | None, own: str, session_key: str
) -> str | None:
    """Why ``[session_access]`` hides *session_key* from the agent bound to *own*."""
    from agentos.tools.builtin.sessions import session_access_denial
    from agentos.tools.types import CallerKind, ToolContext

    caller = ToolContext(
        caller_kind=CallerKind.AGENT,
        agent_id=normalize_agent_id(agent_id or parse_agent_id(own)),
        session_key=own,
    )
    return await session_access_denial(
        session_key,
        ctx=caller,
        mgr=get_session_storage(getattr(ctx, "session_manager", None)),
        access=getattr(getattr(ctx, "config", None), "session_access", None),
        # The child link _parent_of admitted, legacy parent_session_key rows
        # included, so both checks agree on what "a session it spawned" is.
        legacy_parent=True,
    )


async def authorize_session_read(
    ctx: Any, session_key: str, *, include_children: bool = False
) -> None:
    """Raise ``FORBIDDEN`` unless the caller may read *session_key*'s state.

    *include_children*: an agent may also read a session its own session
    spawned (``checkpoints.*``); without it only its own (``sessions.children``).
    """
    access = getattr(ctx, "access", None)
    surface = getattr(access, "surface", None)
    if access is None or not getattr(access, "admitted", False):
        surface = None
    if surface is not ConnectionSurface.CONTROL:
        raise _forbidden(
            session_key,
            "surface",
            "Session children and workspace changes are only readable from the control surface.",
        )
    binding = recognized_agent(ctx)
    if binding is None:
        return
    own = canonicalize_session_key(binding.session_key) if binding.session_key else None
    if own is not None and own == session_key:
        return
    if include_children and own is not None and await _parent_of(ctx, session_key) == own:
        denial = await _visibility_denial(ctx, binding.agent_id, own, session_key)
        if denial is None:
            return
        raise _forbidden(
            session_key,
            "session_access",
            f"An agent may not read the sessions it spawned here: {denial}.",
        )
    raise _forbidden(
        session_key,
        "agent_scope",
        "An agent may only read its own session"
        + (" and the sessions it spawned." if include_children else "."),
    )


__all__ = ["authorize_session_read"]
