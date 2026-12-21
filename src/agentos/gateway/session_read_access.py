"""Which sessions a connection the gateway recognizes as an agent's may reach over RPC.

One decision for every method that reads, stops or changes one session by its
key, lists sessions, or delivers a session's events, so a finer
session-visibility rule can replace it in one place:

- A connection that is not a recognized agent's (the operator's CLI and web
  console, the desktop app, a paired device, a remote client holding the
  gateway token, a channel acting for its own chat, and ``unbound``) is not
  narrowed here: whatever else the method checks still applies.
- A Control connection the gateway recognizes as an agent's (token, process
  or window binding, see :mod:`agentos.gateway.agent_surface`) reaches its own
  session, and the sessions that session spawned when ``[session_access]``
  lets it see them (the check the session tools use,
  :func:`agentos.tools.builtin.sessions.session_access_denial`; under
  ``visibility = "self"`` that is none). Stopping or changing one of those
  children is also refused under ``control = "none"``. A binding without a
  session reaches nothing. A refusal is ``FORBIDDEN``; its details name the
  caller's own binding and the key it asked for, never anything of the
  session it asked about.
- Lists answer with only those sessions (:func:`agent_visible_sessions`), and
  a subscription delivers only their events (:func:`subscription_scope`).

``sessions.children``, ``checkpoints.summary`` and ``checkpoints.diff`` are
Control-only reads (:func:`authorize_session_read`).
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, NoReturn

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, recognized_agent
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.session_services import get_session_storage
from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id

#: ``details.reason`` of a refusal: the session is outside the agent's own and
#: the ones it spawned; ``[session_access]`` hides a session it spawned.
REASON_AGENT_SCOPE = "agent_scope"
REASON_SESSION_ACCESS = "session_access"
#: Children of its own session a list or a subscription considers at most.
MAX_LISTED_CHILDREN = 500
#: How long a subscription remembers whether it may deliver a session's events.
_SCOPE_TTL_S = 30.0
_SCOPE_CACHE_SIZE = 256


def _forbidden(
    session_key: str,
    reason: str,
    message: str,
    *,
    write: bool = False,
    binding: AgentBinding | None = None,
) -> RpcHandlerError:
    details: dict[str, Any] = {
        "code": "session.write_forbidden" if write else "session.read_forbidden",
        "key": session_key,
        "reason": reason,
    }
    if binding is not None:
        details["agent"] = binding.to_dict()
    return RpcHandlerError(ErrorCode.FORBIDDEN, message, details=details)


def _storage(ctx: Any) -> Any:
    return get_session_storage(getattr(ctx, "session_manager", None))


async def _parent_of(ctx: Any, session_key: str) -> str | None:
    getter = getattr(_storage(ctx), "get_session", None)
    if not callable(getter):
        return None
    session = await getter(session_key)
    parent = getattr(session, "spawned_by", None) or getattr(session, "parent_session_key", None)
    return canonicalize_session_key(parent) if isinstance(parent, str) and parent else None


def _session_access_config(ctx: Any) -> Any:
    return getattr(getattr(ctx, "config", None), "session_access", None)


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
        mgr=_storage(ctx),
        access=_session_access_config(ctx),
        # The child link _parent_of admitted, legacy parent_session_key rows
        # included, so both checks agree on what "a session it spawned" is.
        legacy_parent=True,
    )


#: Why a binding that names no session reaches none, by how it was bound.
_NO_SESSION_MESSAGES = {
    "window": (
        "This connection was opened while an agent command was running, so it is "
        "treated as the agent's and reaches no session. Reconnect when the command "
        "ends, or use the desktop app or a paired device."
    ),
    "process": (
        "This connection comes from a process the gateway started that presented no "
        "agent token of its own, so it reaches no session."
    ),
    "token": (
        "This connection presented an agent token this gateway did not mint (one from "
        "before a restart, or not an agent token), so it reaches no session."
    ),
}


async def _child_denial(
    ctx: Any, binding: AgentBinding, own: str, target: str, *, write: bool
) -> tuple[str, str] | None:
    """Why the agent may not reach *target*, a session its own session *own* spawned."""
    denial = await _visibility_denial(ctx, binding.agent_id, own, target)
    if denial is not None:
        return (
            REASON_SESSION_ACCESS,
            f"An agent may not reach the sessions it spawned here: {denial}.",
        )
    control = getattr(_session_access_config(ctx), "control", None)
    if write and control == "none":
        return (
            REASON_SESSION_ACCESS,
            "An agent may not stop or change the sessions it spawned here: "
            "[session_access] control is 'none'.",
        )
    return None


async def _agent_denial(
    ctx: Any,
    binding: AgentBinding,
    session_key: str,
    *,
    children: bool = True,
    write: bool = False,
) -> tuple[str, str] | None:
    """``(reason, message)`` refusing the agent bound by *binding*, or ``None``.

    Own session: allowed. With *children*, a session its own session spawned
    (``spawned_by``, or a legacy row's ``parent_session_key``) that
    ``[session_access]`` lets it see, and for a *write* that ``control`` does
    not forbid. Anything else, and anything from a binding without a session
    (only a minted agent token names one, ``agent_surface``): refused.
    """
    own = canonicalize_session_key(binding.session_key) if binding.session_key else None
    if not own:
        return REASON_AGENT_SCOPE, _NO_SESSION_MESSAGES.get(
            binding.via, "This connection is an agent's and names no session, so it reaches none."
        )
    target = canonicalize_session_key(session_key)
    if target and own == target:
        return None
    if children and target and await _parent_of(ctx, target) == own:
        return await _child_denial(ctx, binding, own, target, write=write)
    return (
        REASON_AGENT_SCOPE,
        "An agent may only "
        + ("stop or change" if write else "read")
        + " its own session"
        + (" and the sessions it spawned." if children else "."),
    )


async def authorize_session_access(ctx: Any, session_key: str, *, write: bool = False) -> None:
    """Raise ``FORBIDDEN`` when a recognized agent's connection may not reach *session_key*.

    Every per-session method an agent's connection can reach calls this with
    the key it resolved, before it reads, subscribes, stops or changes
    anything. *write*: the call stops a run or changes the session.
    Connections that are not a recognized agent's pass unchanged.
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return
    denial = await _agent_denial(ctx, binding, session_key, write=write)
    if denial is not None:
        reason, message = denial
        raise _forbidden(
            canonicalize_session_key(session_key) or str(session_key),
            reason,
            message,
            write=write,
            binding=binding,
        )


async def may_access_session(ctx: Any, session_key: str, *, write: bool = False) -> bool:
    """:func:`authorize_session_access` as a predicate."""
    binding = recognized_agent(ctx)
    if binding is None:
        return True
    return await _agent_denial(ctx, binding, session_key, write=write) is None


async def _children_of(ctx: Any, own: str) -> list[Any]:
    """The sessions *own* spawned, newest first, at most :data:`MAX_LISTED_CHILDREN`.

    One query where the storage has it (``list_spawned_children``: a
    ``spawned_by`` row, or a legacy row linked only by ``parent_session_key``,
    the same link :func:`_parent_of` admits); else the ``spawned_by`` filter.
    """
    storage = _storage(ctx)
    children_query = getattr(storage, "list_spawned_children", None)
    if callable(children_query):
        return list(await children_query(own, limit=MAX_LISTED_CHILDREN))
    lister = getattr(storage, "list_sessions", None)
    if not callable(lister):
        return []
    try:
        return list(await lister(spawned_by=own, limit=MAX_LISTED_CHILDREN) or [])
    except TypeError:
        return []


async def agent_visible_session_rows(ctx: Any) -> list[Any] | None:
    """The session rows a recognized agent's connection may list, or ``None`` for anyone else.

    Its own session's row, then the rows of the sessions it spawned (newest
    first, at most :data:`MAX_LISTED_CHILDREN`, read in one query) that
    ``[session_access]`` lets it see. A binding without a session lists nothing.
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return None
    own = canonicalize_session_key(binding.session_key) if binding.session_key else None
    if not own:
        return []
    getter = getattr(_storage(ctx), "get_session", None)
    own_row = await getter(own) if callable(getter) else None
    rows: list[Any] = [own_row if own_row is not None else SimpleNamespace(session_key=own)]
    seen = {own}
    for child in await _children_of(ctx, own):
        key = canonicalize_session_key(getattr(child, "session_key", None))
        # Its parent is known from the query: only [session_access] is asked.
        if (
            key
            and key not in seen
            and await _child_denial(ctx, binding, own, key, write=False) is None
        ):
            seen.add(key)
            rows.append(child)
    return rows


async def agent_visible_sessions(ctx: Any) -> list[str] | None:
    """The keys of :func:`agent_visible_session_rows`, or ``None`` for anyone else."""
    rows = await agent_visible_session_rows(ctx)
    if rows is None:
        return None
    return [canonicalize_session_key(getattr(r, "session_key", None)) for r in rows]


async def authorize_session_send(ctx: Any, session_key: str, *, exists: bool) -> None:
    """Raise ``FORBIDDEN`` unless a send from *ctx* may write to *session_key*.

    A recognized agent's connection may send only to an existing session it
    may change (:func:`authorize_session_access` with ``write``): its own, or
    one it spawned. It may not start a session by naming a key: a key with no
    row yet may be the one a channel, a webhook, the ``/v1`` API or the owner
    uses next, and the session it then holds would be the agent's to read.
    ``sessions.create``, whose key the gateway makes up, files a new one under
    it (:func:`agent_session_create_fields`). Anyone else: unchanged.
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return
    if exists:
        await authorize_session_access(ctx, session_key, write=True)
        return
    denial = await _agent_denial(ctx, binding, session_key, write=True)
    reason, message = (
        denial
        if denial is not None and not binding.session_key
        else (
            REASON_AGENT_SCOPE,
            "An agent's connection may not start a session by naming its key; "
            "sessions.create makes one of its own.",
        )
    )
    raise _forbidden(
        canonicalize_session_key(session_key) or str(session_key),
        reason,
        message,
        write=True,
        binding=binding,
    )


def refuse_changed_session(ctx: Any, session_key: str) -> NoReturn:
    """Refuse a write to *session_key*: it is not the session the check allowed."""
    binding = recognized_agent(ctx)
    raise _forbidden(
        canonicalize_session_key(session_key) or str(session_key),
        REASON_AGENT_SCOPE,
        "The session changed while this request was checked (deleted, or made again "
        "under the same key); nothing was written.",
        write=True,
        binding=binding,
    )


def binding_agent_id(binding: AgentBinding) -> str | None:
    """The agent a binding acts as: the one its token names, else its session's."""
    if binding.agent_id:
        return normalize_agent_id(binding.agent_id)
    if binding.session_key:
        return normalize_agent_id(parse_agent_id(binding.session_key))
    return None


def agent_session_create_fields(ctx: Any, agent_id: str) -> dict[str, Any]:
    """The row fields for ``sessions.create`` from *ctx*; ``{}`` for anyone but an agent.

    A recognized agent's connection files the session the gateway makes for it
    under its own (``spawned_by``), for its own agent only: a session of
    another agent would run that agent's turns, which ``[session_access]``
    decides for the agent's tools. A binding without a session creates none.
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return {}
    own = canonicalize_session_key(binding.session_key) if binding.session_key else None
    if not own:
        raise _forbidden(
            "",
            REASON_AGENT_SCOPE,
            _NO_SESSION_MESSAGES.get(
                binding.via, "This connection is an agent's and names no session."
            ),
            write=True,
            binding=binding,
        )
    mine = binding_agent_id(binding)
    if mine is not None and normalize_agent_id(agent_id) != mine:
        raise _forbidden(
            "",
            REASON_AGENT_SCOPE,
            f"An agent's connection creates sessions of its own agent ({mine}) only.",
            write=True,
            binding=binding,
        )
    return {"spawned_by": own}


#: Control broadcast frames about one session (``ConnectionRegistry.broadcast_control``):
#: an approval request names its requester and audience; diff notes their session.
SESSION_FRAME_PREFIXES = ("approval.",)
SESSION_FRAMES = frozenset({"sessions.diff_notes.changed"})


def frame_visible_to(binding: AgentBinding | None, event: str, payload: Any) -> bool:
    """Whether a Control broadcast frame may go to a connection bound by *binding*.

    Frames about a session (:data:`SESSION_FRAMES`, ``approval.*``) reach a
    recognized agent's connection only when its own session is the frame's
    session or in its audience (an approval's ``audienceSessionKeys`` lists the
    requester and the sessions above it, so a child's request names its
    parent). A frame naming no session reaches none of them. Other frames
    (``tasks.changed``, ``activity.changed``: reasons only) and every other
    connection are unchanged.
    """
    if binding is None or not binding.recognized:
        return True
    if event not in SESSION_FRAMES and not event.startswith(SESSION_FRAME_PREFIXES):
        return True
    own = canonicalize_session_key(binding.session_key) if binding.session_key else None
    if not own:
        return False
    return any(canonicalize_session_key(k) == own for k in frame_session_keys(payload))


def frame_session_keys(payload: Any) -> list[str]:
    """The sessions a broadcast frame is about (an approval's requester and audience)."""
    if not isinstance(payload, dict):
        return []
    keys: list[str] = []
    sources = [payload]
    nested = payload.get("approval")
    if isinstance(nested, dict):
        sources.append(nested)
    for source in sources:
        for field in ("session_key", "sessionKey"):
            value = source.get(field)
            if isinstance(value, str) and value:
                keys.append(value)
        for field in ("audience_session_keys", "audienceSessionKeys"):
            values = source.get(field)
            if isinstance(values, list):
                keys.extend(v for v in values if isinstance(v, str) and v)
    return list(dict.fromkeys(keys))


def subscription_scope(ctx: Any) -> Callable[[str], Awaitable[bool]] | None:
    """What a subscription of this connection may be delivered, or ``None`` for anything.

    ``None`` for a connection that is not a recognized agent's. For one that
    is, a check the delivery paths ask per session key
    (``SubscriptionManager.deliverable``): :func:`may_access_session`,
    remembered per key for a short while so a stream of deltas does not look
    the session up each time.
    """
    if recognized_agent(ctx) is None:
        return None
    cache: OrderedDict[str, tuple[float, bool]] = OrderedDict()
    seen_generation = _grants.generation

    async def _allowed(session_key: str) -> bool:
        nonlocal seen_generation
        if seen_generation != _grants.generation:
            # A session was deleted or the configuration reloaded since:
            # every remembered answer is asked again.
            cache.clear()
            seen_generation = _grants.generation
        key = canonicalize_session_key(session_key)
        now = _grants.clock()
        hit = cache.get(key)
        if hit is not None and now - hit[0] < _SCOPE_TTL_S:
            return hit[1]
        try:
            allowed = await may_access_session(ctx, key)
        except Exception:  # noqa: BLE001 - a session that cannot be checked is not delivered
            allowed = False
        cache[key] = (now, allowed)
        cache.move_to_end(key)
        while len(cache) > _SCOPE_CACHE_SIZE:
            cache.popitem(last=False)
        return allowed

    return _allowed


class _Grants:
    """What every subscription scope's remembered answers are checked against."""

    def __init__(self) -> None:
        self.generation = 0
        self.clock: Callable[[], float] = time.monotonic


_grants = _Grants()


def forget_session_grants(session_key: str | None = None) -> None:
    """Drop every subscription's remembered answers (a session deleted, config reloaded).

    Called from the session deletion hook (``session.runtime_state``) and
    when the running configuration is replaced in place (``config_commit``),
    so a narrowed ``[session_access]`` or a deleted child whose key is used
    again is asked anew at the next event, not after the cache's lifetime.
    """
    _grants.generation += 1


async def authorize_session_read(
    ctx: Any, session_key: str, *, include_children: bool = False
) -> None:
    """Raise ``FORBIDDEN`` unless the caller may read *session_key*'s state (Control only).

    For ``sessions.children`` and ``checkpoints.*``. *include_children*: an
    agent may also read a session its own session spawned (``checkpoints.*``);
    without it only its own (``sessions.children``).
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
    denial = await _agent_denial(ctx, binding, session_key, children=include_children)
    if denial is not None:
        reason, message = denial
        raise _forbidden(session_key, reason, message, binding=binding)


__all__ = [
    "MAX_LISTED_CHILDREN",
    "REASON_AGENT_SCOPE",
    "REASON_SESSION_ACCESS",
    "agent_visible_session_rows",
    "agent_visible_sessions",
    "authorize_session_access",
    "authorize_session_read",
    "agent_session_create_fields",
    "authorize_session_send",
    "binding_agent_id",
    "refuse_changed_session",
    "forget_session_grants",
    "frame_session_keys",
    "frame_visible_to",
    "may_access_session",
    "subscription_scope",
]
