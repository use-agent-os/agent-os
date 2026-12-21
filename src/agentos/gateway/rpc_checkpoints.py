"""RPC handlers for file checkpoints.

``checkpoints.rollback`` takes the ``/rollback`` slash command's argument text
and returns the plain-text reply, so the TUI and channel surfaces render the
same words the standalone CLI does. Restoring writes to the workspace, so it is
only accepted from the operator's control surface, never from a channel or an
agent.

``checkpoints.summary`` and ``checkpoints.diff`` are the structured, read-only
view a console renders: what a session changed in its workspaces since its
first checkpoint (see :mod:`agentos.checkpoints.summary`). Control surface
only; an agent's connection reads only its own session and the sessions it
spawned (:func:`agentos.gateway.session_read_access.authorize_session_read`).
"""

from __future__ import annotations

import asyncio
from typing import Any

from agentos.checkpoints import summary as change_summary
from agentos.checkpoints.commands import RollbackReply, run_rollback
from agentos.checkpoints.store import CheckpointError, CheckpointPolicy
from agentos.gateway.access import CONTROL_AND_CHANNEL, CONTROL_ONLY, ConnectionSurface
from agentos.gateway.agent_surface import recognized_agent
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    get_dispatcher,
    require_params_dict,
)
from agentos.gateway.session_read_access import (
    authorize_session_access,
    authorize_session_read,
)
from agentos.session.keys import canonicalize_session_key

_d = get_dispatcher()


def _policy(ctx: RpcContext) -> CheckpointPolicy | None:
    section = getattr(ctx.config, "checkpoints", None)
    return section.policy() if section is not None and hasattr(section, "policy") else None


def _require_key(params: dict | None) -> str:
    if not isinstance(params, dict) or not isinstance(params.get("key"), str) or not params["key"]:
        raise ValueError("params.key is required")
    return canonicalize_session_key(params["key"])


def _bounded_int(params: dict, name: str, default: int, maximum: int) -> int:
    value = params.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"params.{name} must be a positive integer")
    return min(int(value), maximum)


def _optional_str(params: dict, name: str) -> str | None:
    value = params.get(name)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"params.{name} must be a string")
    return value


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
    # Listing or diffing reads the session's checkpoints; restoring is refused
    # to an agent below whatever the session.
    await authorize_session_access(ctx, key)
    if _applies(args) and (
        ctx.access.surface is ConnectionSurface.CHANNEL or recognized_agent(ctx) is not None
    ):
        raise RpcHandlerError(
            "checkpoints.operator_required",
            "Restoring a checkpoint is only allowed from the CLI or the web console.",
        )
    policy = _policy(ctx)
    reply: RollbackReply = await asyncio.to_thread(
        run_rollback, args, session_key=key, policy=policy
    )
    return {"key": key, "text": reply.text, "ok": reply.ok}


@_d.method("checkpoints.summary", CONTROL_ONLY)
async def _handle_checkpoints_summary(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Lines added/removed and the changed files since the session's first checkpoint.

    Params: ``key``; ``limit`` (files listed, default 200, at most 1000);
    ``refresh`` (skip the short-lived cache).
    """
    key = _require_key(params)
    params = require_params_dict(params)
    await authorize_session_read(ctx, key, include_children=True)
    limit = _bounded_int(
        params, "limit", change_summary.DEFAULT_FILE_LIMIT, change_summary.MAX_FILE_LIMIT
    )
    refresh = params.get("refresh") is True
    changes = await asyncio.to_thread(
        change_summary.session_changes, key, _policy(ctx), refresh=refresh
    )
    return change_summary.summary_payload(changes, file_limit=limit)


@_d.method("checkpoints.diff", CONTROL_ONLY)
async def _handle_checkpoints_diff(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Unified diff of one changed file (``path``), or of the whole summary.

    Params: ``key``; ``path`` (relative, as listed by ``checkpoints.summary``);
    ``root`` (only when the path changed in several workspaces); ``maxBytes``
    (default 256 KiB, at most 1 MiB; the answer says ``truncated``).
    """
    key = _require_key(params)
    params = require_params_dict(params)
    await authorize_session_read(ctx, key, include_children=True)
    path = _optional_str(params, "path")
    root = _optional_str(params, "root")
    if path is not None:
        change_summary.normalize_rel_path(path)  # reject a bad path before any git work
    max_bytes = _bounded_int(
        params, "maxBytes", change_summary.DEFAULT_DIFF_BYTES, change_summary.MAX_DIFF_BYTES
    )
    policy = _policy(ctx)

    def _run() -> dict[str, Any]:
        changes = change_summary.session_changes(key, policy)
        try:
            return change_summary.session_diff(changes, path, root=root, max_bytes=max_bytes)
        except change_summary.UnknownPathError:
            raise
        except CheckpointError:
            # The cached tree may be gone (pruned): stage again once, then report.
            changes = change_summary.session_changes(key, policy, restage=True)
            return change_summary.session_diff(changes, path, root=root, max_bytes=max_bytes)

    try:
        return await asyncio.to_thread(_run)
    except change_summary.UnknownPathError as exc:
        raise RpcHandlerError(
            ErrorCode.NOT_FOUND, str(exc), details={"code": "checkpoints.unknown_path"}
        ) from exc
    except CheckpointError as exc:
        raise RpcHandlerError(
            ErrorCode.UNAVAILABLE,
            f"Checkpoint error: {exc}",
            details={"code": "checkpoints.diff_failed"},
            retryable=True,
        ) from exc
