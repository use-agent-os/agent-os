"""The project a chain works on: the workspace of the agent that started it.

A team member runs in its own role folder (``<workspace>-<id>``), but the work
you gave the team is in the workspace of the agent you were talking to. For a
chain you started yourself (``authority.operator_root``) that is the workspace
of the root turn's agent; for a scheduled job you elevated or granted coding
harnesses it is the main agent's. Every other turn has none, so nothing below
changes for a channel's, an API turn's or an agent connection's work.

Knowing the directory grants nothing by itself: ``apply_patch`` accepts paths
under it (and still asks, blocks or runs as ``write_file`` does for a path
outside the workspace), and a coding harness may take a managed git worktree
of it, never the checkout itself.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from agentos.tools.authority import root_session, rooted_subagent
from agentos.tools.job_grants import context_grant, context_job_run
from agentos.tools.types import ToolContext


def chain_workspace(ctx: ToolContext | None, gateway_config: Any = None) -> Path | None:
    """The workspace of the agent that started *ctx*'s chain, or ``None``.

    Only for a subagent in a chain you started, and for the turns of a live
    scheduled run you elevated or granted harnesses (the cron turn and its
    subagents). ``None`` when it is *ctx*'s own workspace.
    """
    if ctx is None:
        return None
    from agentos.agents.scope import resolve_agent_workspace_dir
    from agentos.session.keys import parse_agent_id

    if gateway_config is None:
        from agentos.tools.builtin import sessions as sessions_tool

        gateway_config = sessions_tool._gateway_config
    if rooted_subagent(ctx) is not None:
        session = root_session(ctx)
        if not session:
            return None
        agent = parse_agent_id(session)
    elif context_job_run(ctx) is not None or context_grant(ctx) is not None:
        agent = "main"
    else:
        return None
    try:
        workspace = Path(os.path.realpath(resolve_agent_workspace_dir(agent, gateway_config)))
    except (OSError, ValueError):
        return None
    own = Path(os.path.realpath(ctx.workspace_dir)) if ctx.workspace_dir else None
    return None if own == workspace or not workspace.is_dir() else workspace


__all__ = ["chain_workspace"]
