"""Who may read a session's children and workspace changes over RPC.

One decision for ``sessions.children``, ``checkpoints.summary`` and
``checkpoints.diff``, so a finer session-visibility rule can replace it in one
place. Today it is the rule the existing read RPCs (``sessions.list``,
``chat.history``, ``checkpoints.rollback`` list/diff) follow: any admitted
Control connection may read any session, the operator's and an agent's alike;
channels and nodes may not. The methods are registered Control-only, so the
dispatcher already refuses the other surfaces; this check holds the same line
for a handler reached some other way.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import RpcHandlerError


def authorize_session_read(ctx: Any, session_key: str) -> None:
    """Raise ``FORBIDDEN`` unless the caller may read *session_key*'s state."""
    access = getattr(ctx, "access", None)
    surface = getattr(access, "surface", None)
    if access is None or not getattr(access, "admitted", False):
        surface = None
    if surface is not ConnectionSurface.CONTROL:
        raise RpcHandlerError(
            ErrorCode.FORBIDDEN,
            "Session children and workspace changes are only readable from the control surface.",
            details={"code": "session.read_forbidden", "key": session_key},
        )


__all__ = ["authorize_session_read"]
