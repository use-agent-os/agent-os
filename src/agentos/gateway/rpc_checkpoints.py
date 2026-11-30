"""RPC handler for ``/rollback`` (file checkpoints).

One method, ``checkpoints.rollback``, takes the slash command's argument text and
returns the plain-text reply, so the TUI and channel surfaces render the same
words the standalone CLI does. Restoring writes to the workspace, so it is only
accepted from the operator's control surface, never from a channel or an agent.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agentos.checkpoints.commands import RollbackReply, run_rollback
from agentos.gateway.access import CONTROL_AND_CHANNEL, ConnectionSurface
from agentos.gateway.agent_surface import recognized_agent
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.session.keys import canonicalize_session_key

_d = get_dispatcher()


def _applies(args: str) -> bool:
    """Whether the argument text asks for a restore (not a list or a preview)."""
    words = args.split()
    return bool(words) and words[0] not in {"list", "diff"} and ("--yes" in words or "-y" in words)


@_d.method("checkpoints.rollback", CONTROL_AND_CHANNEL)
async def _handle_checkpoints_rollback(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or not isinstance(params.get("key"), str) or not params["key"]:
        raise ValueError("params.key is required")
    key = canonicalize_session_key(params["key"])
    args = str(params.get("args") or "")
    if _applies(args) and (
        ctx.access.surface is ConnectionSurface.CHANNEL or recognized_agent(ctx) is not None
    ):
        raise RpcHandlerError(
            "checkpoints.operator_required",
            "Restoring a checkpoint is only allowed from the CLI or the web console.",
        )
    section = getattr(ctx.config, "checkpoints", None)
    policy = section.policy() if section is not None and hasattr(section, "policy") else None
    reply: RollbackReply = await asyncio.to_thread(
        run_rollback, args, session_key=key, policy=policy
    )
    return {"key": key, "text": reply.text, "ok": reply.ok}
