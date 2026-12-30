"""``acp`` tool: inspect and control ACP coding-harness sessions.

Not exposed by default (operator-ish surface). Spawning goes through
``sessions_spawn(runtime="acp")``; this tool covers everything around it:
which harnesses exist, live sessions, status, cancel / close, harness mode
and config options, and a doctor probe. Output is JSON.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import structlog

from agentos.tools.authority import operator_root, unrooted_subagent
from agentos.tools.registry import tool
from agentos.tools.types import CallerKind, ToolError, current_tool_context

log = structlog.get_logger("agentos.tools.acp")

_ACTIONS = ("agents", "sessions", "status", "cancel", "close", "set_mode", "set_model", "doctor")
_DOCTOR_TIMEOUT_S = 30.0


def _gateway_config() -> Any:
    from agentos.tools.builtin import sessions as sessions_tool

    return sessions_tool._gateway_config


def _agent_key(agent_id: str) -> str:
    from agentos.session.keys import normalize_agent_id

    return normalize_agent_id(agent_id)


def _manager() -> Any:
    from agentos.acp.manager import get_acp_manager

    manager = get_acp_manager()
    if manager is None:
        raise ToolError("ACP unavailable: not configured on this gateway")
    return manager


def _origin(row: Any) -> dict[str, Any]:
    value = row.get("origin") if isinstance(row, Mapping) else getattr(row, "origin", None)
    return dict(value) if isinstance(value, Mapping) else {}


async def _authorized_session(session_key: str | None) -> Any:
    """The ACP session row, if the caller may control it.

    An agent may control ACP sessions it spawned or that belong to its own
    agent id; a caller without tool context (operator surfaces) may control
    any. A subagent (in a chain you started; no other has this tool) may
    control only the harness sessions its own session or one it started
    spawned, not every session of its agent.
    """
    if not session_key:
        raise ToolError("'session_key' is required for this action")
    from agentos.session.keys import parse_agent_id
    from agentos.tools.builtin import sessions as sessions_tool

    mgr = sessions_tool._get_session_manager()
    row = await mgr.get_session(session_key)
    if row is None:
        raise ToolError(f"Session not found: {session_key}")
    origin = _origin(row)
    if origin.get("kind") != "acp":
        raise ToolError(f"Session '{session_key}' is not an ACP session")
    ctx = current_tool_context.get()
    if ctx is not None and ctx.caller_kind is CallerKind.SUBAGENT:
        if not await _in_own_chain(mgr, ctx, session_key):
            raise ToolError(
                "ACP session was not started by this subagent or one it started; a "
                "subagent controls only its own chain's harness sessions"
            )
    elif ctx is not None and ctx.session_key:
        spawned_by = getattr(row, "spawned_by", None)
        owner = parse_agent_id(session_key)
        if spawned_by != ctx.session_key and owner != (ctx.agent_id or ""):
            raise ToolError("ACP session belongs to another agent")
    # ``[session_access]`` narrows that further (siblings under ``tree`` and
    # ``self``). Harness sessions this one spawned stay controllable in every
    # mode, like ``subagents`` drives its children; one a subagent's own child
    # spawned does not under ``self``.
    deeper = (
        ctx is not None
        and ctx.caller_kind is CallerKind.SUBAGENT
        and getattr(row, "spawned_by", None) != ctx.session_key
    )
    denial = await sessions_tool.session_access_denial(
        session_key, ctx=ctx, mgr=mgr, child_answer=not deeper
    )
    if denial is not None:
        log.info("session_access.acp_denied", target_session_key=session_key, reason=denial)
        raise ToolError(f"Session not found: {session_key}")
    return row


async def _in_own_chain(mgr: Any, ctx: Any, session_key: str) -> bool:
    """Whether *ctx*'s own session, or one it started, spawned *session_key*."""
    from agentos.session.keys import canonicalize_session_key
    from agentos.tools.builtin import sessions as sessions_tool

    if not ctx.session_key:
        return False
    if canonicalize_session_key(session_key) == canonicalize_session_key(ctx.session_key):
        return False
    return await sessions_tool._session_in_caller_scope(mgr, ctx, session_key, legacy_parent=False)


def _agents_payload() -> dict[str, Any]:
    from agentos.acp.registry import list_harnesses, resolve_launch
    from agentos.tools.builtin.acp_spawn import _agent_allowed, acp_config_of, launch_overrides

    acp_cfg = acp_config_of(_gateway_config())
    overrides = launch_overrides(acp_cfg)
    default = getattr(acp_cfg, "default_agent", "")
    agents: list[dict[str, Any]] = []
    for harness in list_harnesses():
        launch = resolve_launch(harness.agent_id, overrides=overrides)
        agents.append(
            {
                "agent_id": harness.agent_id,
                "name": harness.name,
                "allowed": _agent_allowed(acp_cfg, harness.agent_id),
                "default": harness.agent_id == default,
                "launch_source": launch.source,
                "argv": launch.argv,
                "missing_commands": launch.missing_commands,
                "ready": not launch.missing_commands,
                "notes": harness.notes or None,
            }
        )
    known = {a["agent_id"] for a in agents}
    for agent_id, argv in overrides.items():
        if agent_id in known:
            continue
        agents.append(
            {
                "agent_id": agent_id,
                "name": agent_id,
                "allowed": _agent_allowed(acp_cfg, agent_id),
                "default": agent_id == default,
                "launch_source": "override",
                "argv": argv,
                "missing_commands": [],
                "ready": True,
                "notes": None,
            }
        )
    return {
        "action": "agents",
        "enabled": bool(getattr(acp_cfg, "enabled", True)),
        "default_agent": default,
        "permission_mode": getattr(acp_cfg, "permission_mode", None),
        "agents": agents,
    }


async def _sessions_payload() -> dict[str, Any]:
    from agentos.tools.builtin import sessions as sessions_tool

    manager = _manager()
    live = manager.list_sessions()
    ctx = current_tool_context.get()
    children: list[dict[str, Any]] = []
    if ctx is not None and ctx.session_key:
        from agentos.tools.builtin.acp_spawn import _list_children, row_is_acp

        live_keys = {s["session_key"] for s in live}
        try:
            mgr = sessions_tool._get_session_manager()
            rows = await _list_children(mgr, ctx.session_key)
        except ToolError:
            rows = []
        from agentos.acp.manager import origin_is_closed

        for row in rows:
            if not row_is_acp(row):
                continue
            key = row.get("session_key") if isinstance(row, Mapping) else None
            origin = _origin(row)
            status = row.get("status") if isinstance(row, Mapping) else None
            closed = origin_is_closed(origin, session_status=status)
            children.append(
                {
                    "session_key": key,
                    "status": status,
                    "acp_agent": origin.get("agent_id"),
                    "mode": origin.get("mode"),
                    "cwd": origin.get("cwd"),
                    "closed": closed,
                    "idle": bool(origin.get("idle")) and not closed and key not in live_keys,
                    "live": key in live_keys,
                }
            )
        owner = ctx.agent_id or ""
        live = [s for s in live if str(s.get("session_key", "")).startswith(f"agent:{owner}:")]
        if ctx.caller_kind is CallerKind.SUBAGENT:
            # Its own chain's harnesses, not every live session of its agent.
            try:
                chain_mgr = sessions_tool._get_session_manager()
            except ToolError:
                chain_mgr = None
            live = [
                s
                for s in live
                if chain_mgr is not None
                and await _in_own_chain(chain_mgr, ctx, str(s.get("session_key", "")))
            ]
    live_count = manager.live_count
    if sessions_tool.session_access_applies(ctx):
        try:
            access_mgr = sessions_tool._get_session_manager()
        except ToolError:
            access_mgr = None
        visible = []
        for entry in live:
            denial = await sessions_tool.session_access_denial(
                str(entry.get("session_key", "")), ctx=ctx, mgr=access_mgr, child_answer=True
            )
            if denial is None:
                visible.append(entry)
        # The gateway-wide count would tell how busy hidden sessions are.
        live, live_count = visible, len(visible)
    return {
        "action": "sessions",
        "available": manager.available,
        "live_count": live_count,
        "max_concurrent": manager.max_concurrent,
        "live": live,
        "children": children,
    }


@tool(
    name="acp",
    description=(
        "Inspect and control ACP coding-harness sessions (Claude Code, Codex, Gemini CLI, ...). "
        "Actions: agents (registry + readiness), sessions (live + your children), status, "
        "cancel (stops the running turn; what is queued stays), close (end the harness), "
        "set_mode (harness mode id), "
        "set_model (model, or option=thinking|permissions|<id>), doctor (probe a harness). "
        "Spawn with sessions_spawn(runtime='acp')."
    ),
    params={
        "action": {"type": "string", "enum": list(_ACTIONS), "description": "What to do"},
        "session_key": {
            "type": "string",
            "description": "ACP session key (status, cancel, close, set_mode, set_model)",
        },
        "agent": {"type": "string", "description": "Harness id for doctor (e.g. claude, codex)"},
        "value": {
            "type": "string",
            "description": "Mode id for set_mode; option value for set_model",
        },
        "option": {
            "type": "string",
            "description": "set_model only: model (default), thinking, permissions, or a raw "
            "config option id",
        },
    },
    required=["action"],
    exposed_by_default=False,
)
async def acp(
    action: str,
    session_key: str | None = None,
    agent: str | None = None,
    value: str | None = None,
    option: str | None = None,
) -> str:
    from agentos.acp.types import AcpError

    if action not in _ACTIONS:
        raise ToolError(f"Invalid action: {action}. Must be one of {'|'.join(_ACTIONS)}")
    caller = current_tool_context.get()
    from_subagent = caller is not None and caller.caller_kind is CallerKind.SUBAGENT
    if unrooted_subagent(caller):
        raise ToolError(
            "acp is unavailable to this subagent: its chain was not started by the "
            "gateway owner at the console or in their own direct message"
        )
    if from_subagent and action == "doctor":
        # The probe launches a harness process outside the spawn gates.
        raise ToolError(
            "acp doctor is run from the AgentOS console or `agentos acp doctor`, not by a subagent"
        )
    if from_subagent and action in ("set_mode", "set_model"):
        # Changing a harness's mode or options drives it: the spawn's own rule.
        from agentos.tools.builtin.acp_spawn import acp_drive_refusal

        refusal = acp_drive_refusal(caller)
        if refusal is not None:
            raise ToolError(f"This context cannot drive an ACP harness session: {refusal}")
    try:
        if action == "agents":
            return json.dumps(_agents_payload())
        if action == "sessions":
            return json.dumps(await _sessions_payload())
        if action == "doctor":
            from agentos.acp.registry import normalize_agent_id
            from agentos.tools.builtin.acp_spawn import acp_config_of

            target = normalize_agent_id(
                str(agent or getattr(acp_config_of(_gateway_config()), "default_agent", "") or "")
            )
            if not target:
                raise ToolError("'agent' is required for doctor")
            runtime = _manager().runtime
            if runtime is None:
                raise ToolError(f"ACP unavailable: {_manager().unavailable_reason}")
            try:
                report = await asyncio.wait_for(runtime.doctor(target), timeout=_DOCTOR_TIMEOUT_S)
            except TimeoutError:
                report = {"agent_id": target, "probe": "error", "error": "doctor timed out (30s)"}
            return json.dumps({"action": "doctor", **dict(report)}, default=str)

        row = await _authorized_session(session_key)
        session_key = str(session_key)
        manager = _manager()
        if action == "status":
            info = await manager.status(session_key)
            info["session_status"] = getattr(row, "status", None)
            return json.dumps({"action": "status", **info}, default=str)
        dropped: dict[str, Any] = {}
        if action in ("cancel", "close"):
            from agentos.tools.builtin import sessions as sessions_tool

            try:
                task_runtime = sessions_tool._get_task_runtime()
            except ToolError:
                task_runtime = None
            if caller is not None and task_runtime is not None:
                # An agent ends a harness it may control whatever ``[session_access]
                # control`` says, like ``subagents kill``, and like it never
                # under a turn a person is running there.
                sessions_tool.refuse_kill_under_a_persons_turn(
                    task_runtime, session_key, verb=action
                )
                if action == "close":
                    dropped = sessions_tool.dropped_with_the_session(task_runtime, session_key)
            # An agent calling this tool stops its own harness; an operator
            # surface (no tool context) speaks for the user.
            manager.note_stop(session_key, "agent" if caller is not None else "user")
        if action == "cancel":
            cancelled_tasks = 0
            if caller is not None and task_runtime is not None:
                # An agent stops the turn running there, the one it was just
                # found allowed to stop, and no other. What waits behind it
                # (a person's message included) keeps its place and runs next.
                from agentos.tools.builtin.acp_spawn import _has_live_tasks

                look = getattr(task_runtime, "running_turn_for", None)
                running = (
                    look(session_key, sessions_tool.authority_from_context(caller))
                    if callable(look)
                    else None
                )
                if running is not None:
                    stopped = await task_runtime.preempt(
                        session_key,
                        source="acp_tool_cancel",
                        reason="acp_tool_cancel",
                        expected_task_id=running.task_id,
                        by_session_key=caller.session_key,
                    )
                    cancelled_tasks = 1 if stopped else 0
                elif not await _has_live_tasks(task_runtime, session_key):
                    # A harness turn no task holds (started outside the queue).
                    cancelled_tasks = int(
                        await manager.cancel(session_key, reason="acp_tool_cancel")
                    )
                return json.dumps(
                    {
                        "action": "cancel",
                        "session_key": session_key,
                        "cancelled": bool(cancelled_tasks),
                    }
                )
            if task_runtime is not None:
                cancelled_tasks = await task_runtime.cancel(
                    session_key=session_key, source="acp_tool_cancel", reason="acp_tool_cancel"
                )
            was_running = await manager.cancel(session_key, reason="acp_tool_cancel")
            return json.dumps(
                {
                    "action": "cancel",
                    "session_key": session_key,
                    "cancelled": bool(was_running or cancelled_tasks),
                }
            )
        if action == "close":
            if task_runtime is not None:
                await task_runtime.cancel(
                    session_key=session_key, source="acp_tool_close", reason="acp_tool_close"
                )
            had_live = await manager.close(session_key, reason="acp_tool_close")
            return json.dumps(
                {
                    "action": "close",
                    "session_key": session_key,
                    "closed": True,
                    "was_live": had_live,
                    **dropped,
                }
            )
        # A mode change is checked against the live [acp] config and the caller's
        # agent (``AcpSessionManager.set_mode``): one that may stop the harness
        # asking needs approve-all.
        from agentos.session.keys import parse_agent_id
        from agentos.tools.builtin.acp_spawn import (
            acp_config_of,
            harness_binding,
            harness_mode_cap,
            harness_turn_mode,
        )

        live_config = acp_config_of(_gateway_config())
        binding = harness_binding(caller, _agent_key(parse_agent_id(session_key)))
        # Only your own chain reads a managed worktree's row as approve-all.
        owner_rooted = operator_root(caller) is not None
        turn_mode = harness_turn_mode(caller)
        mode_cap = harness_mode_cap(caller)
        if action == "set_mode":
            if not value:
                raise ToolError("'value' (mode id) is required for set_mode")
            changed = await manager.set_mode(
                session_key,
                value,
                acp_config=live_config,
                binding=binding,
                owner_rooted=owner_rooted,
                turn_mode=turn_mode,
                mode_cap=mode_cap,
            )
            return json.dumps({"action": "set_mode", **changed})
        # set_model
        if not value:
            raise ToolError("'value' is required for set_model")
        result = await manager.set_option(
            session_key,
            (option or "model").strip(),
            value,
            acp_config=live_config,
            binding=binding,
            owner_rooted=owner_rooted,
            turn_mode=turn_mode,
            mode_cap=mode_cap,
        )
        return json.dumps({"action": "set_model", **result}, default=str)
    except AcpError as exc:
        raise ToolError(f"{exc.code}: {exc}") from exc
