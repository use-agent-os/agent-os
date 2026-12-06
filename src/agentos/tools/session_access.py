"""The session access rules, as the tools apply them.

:mod:`agentos.session_messaging.policy` holds the rules and knows nothing of a
tool context. This is the tools' side of it: how a :class:`ToolContext` reads
as a caller, and which session key rules the rules are applied with.
"""

from __future__ import annotations

from typing import Any

from agentos.agents.limits import MAX_SPAWN_DEPTH
from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id
from agentos.session_messaging.policy import (
    AccessRules,
    Caller,
    KeyRules,
    SubagentPolicyResolver,
)
from agentos.session_messaging.service import Sender
from agentos.tools.authority import api_restricted, authority_restricted, operator_caller
from agentos.tools.policy_runtime import private_memory_read_tools_blocked
from agentos.tools.types import CallerKind, PeerTurn, ToolContext

KEYS = KeyRules(
    canonical=canonicalize_session_key,
    agent_of=parse_agent_id,
    normalize_agent=normalize_agent_id,
    max_spawn_depth=MAX_SPAWN_DEPTH,
)


def caller_of(ctx: ToolContext | None) -> Caller | None:
    """*ctx* as the access rules see a caller; ``None`` for no context."""
    if ctx is None:
        return None
    return Caller(
        session_key=ctx.session_key,
        agent_id=ctx.agent_id,
        operator=operator_caller(ctx),
        console=ctx.caller_kind in (CallerKind.CLI, CallerKind.WEB),
        api=api_restricted(ctx),
        restricted=authority_restricted(ctx),
        confined=private_memory_read_tools_blocked(ctx),
    )


def peer_turn_of(ctx: ToolContext | None, runtime: Any = None) -> PeerTurn | None:
    """The exchange between sessions the turn *ctx* runs in is in right now.

    Where its own input put it (``ToolContext.peer_conversation``), unless
    the turn has since taken a steering message from another session: then
    it is in that message's exchange, at the depth *runtime* (the task
    runtime) recorded when it was taken.
    """
    if ctx is None:
        return None
    peer = ctx.peer_conversation
    read = getattr(runtime, "joined_exchange", None)
    joined = read(ctx.task_id) if callable(read) and ctx.task_id else None
    if joined is None:
        return peer
    return PeerTurn(
        conversation_id=joined[0],
        hop=max(joined[1], peer.hop if peer is not None else 0),
        requester_session_key=peer.requester_session_key if peer is not None else None,
    )


def sender_of(ctx: ToolContext | None, runtime: Any = None) -> Sender | None:
    """The turn *ctx* runs in, as the sender of a message to another session.

    With *runtime*, in the exchange the turn is in now (:func:`peer_turn_of`).
    """
    if ctx is None:
        return None
    peer = peer_turn_of(ctx, runtime)
    return Sender(
        session_key=ctx.session_key,
        agent_id=ctx.agent_id,
        task_id=ctx.task_id,
        conversation_id=peer.conversation_id if peer is not None else None,
        hop=peer.hop if peer is not None else 0,
        answers=peer.requester_session_key if peer is not None else None,
        # Set by the route only for a turn a person started themself; every
        # turn the runtime derives (wake, cron, subagent) carries neither.
        for_person=ctx.requester is not None or ctx.operator_origin is not None,
    )


def rules(
    access: Any, resolve_subagent_policy: SubagentPolicyResolver | None = None
) -> AccessRules:
    """The access rules under the ``[session_access]`` section *access*."""
    return AccessRules(keys=KEYS, access=access, resolve_subagent_policy=resolve_subagent_policy)
