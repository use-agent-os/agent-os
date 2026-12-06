"""Who may reach which session: the rules of ``[session_access]`` in one place.

Every surface that lets one session read, message or drive another asks here:
the session tools (``sessions_send``, ``sessions_list``, ``sessions_history``,
``sessions_yield``, ``session_pin``), ``session_search``, the ``acp`` tool,
``cron`` jobs bound to a session, and the gateway's own reads. The functions
are pure: the ``[session_access]`` section, the session manager and the
subagent policy are passed in, never read from module state, so a caller
decides where they come from.

Three layers, checked in this order:

* the caller's own confinement: a context that may not read private memory (a
  group chat, cron, a subagent) reaches only its session and the sessions it
  spawned;
* ``[session_access]``: ``visibility`` (``all`` / ``agent`` / ``tree`` /
  ``self``), ``agent_to_agent`` and ``allow_pairs``. The operator's own CLI and
  web console are exempt, and so is any call under the default settings;
* ``subagents.allow_agents`` of the calling agent, for a cross-agent spawn or
  send.

:func:`decide` answers for one action without raising; the ``check_*``
functions raise the tool errors the session tools have always raised.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from agentos.agents.limits import MAX_SPAWN_DEPTH
from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id
from agentos.tools.authority import api_restricted, authority_restricted, operator_caller
from agentos.tools.policy_runtime import private_memory_read_tools_blocked
from agentos.tools.types import CallerKind, SafeToolError, ToolContext, ToolError

# The session tools' logger: these checks have always logged under it.
_log = structlog.get_logger("agentos.tools.sessions")

#: Reads a calling agent's merged ``subagents`` policy: ``(mgr, agent_id) -> dict``.
SubagentPolicyResolver = Callable[[Any, str], Awaitable[dict[str, Any]]]

Action = Literal["read", "send"]

SEND_SCOPE_REFUSAL = (
    "From this context sessions_send can only reach this session and the sessions it spawned"
)


@dataclass(frozen=True, slots=True)
class Decision:
    """Whether an action is allowed, and why not."""

    allowed: bool
    #: Why it was refused, in the words shown to the caller; ``None`` when allowed.
    reason: str | None = None


ALLOWED = Decision(allowed=True)


def access_is_default(access: Any) -> bool:
    return (
        getattr(access, "visibility", "all") == "all"
        and getattr(access, "agent_to_agent", True) is not False
        and not getattr(access, "allow_pairs", None)
    )


def api_turn(ctx: ToolContext | None) -> bool:
    """A turn the OpenAI-compatible HTTP API started, or work it led to.

    Whatever ``[session_access]`` says, it reaches only its own session and
    the sessions it spawned (``tree``, or ``self`` when that is set): a client
    holding the token must not read or drive the operator's chats, an owner
    DM, or another agent's sessions through the agent. That holds for its
    subagents and for a wake on its session after the request ended too
    (:func:`~agentos.tools.authority.api_restricted`).
    """
    return api_restricted(ctx)


def visibility(ctx: ToolContext | None, access: Any) -> str:
    value = str(getattr(access, "visibility", "all"))
    if api_turn(ctx) and value != "self":
        return "tree"
    return value


def pair_denial(access: Any, caller_agent_id: str, target_agent_id: str) -> str | None:
    """Why ``session_access`` refuses *caller* reaching *target*, or None.

    Both ids are normalized here, like the configured pairs, so a raw
    ``agent_id`` argument (``"Writer"``) matches the pair that names it.
    """
    caller_agent_id = normalize_agent_id(caller_agent_id)
    target_agent_id = normalize_agent_id(target_agent_id)
    if caller_agent_id == target_agent_id:
        return None
    if getattr(access, "agent_to_agent", True) is False:
        return "session_access.agent_to_agent is false"
    pairs = getattr(access, "allow_pairs", None) or []
    if not pairs:
        return None
    for source, dest in pairs:
        if source in ("*", caller_agent_id) and dest in ("*", target_agent_id):
            return None
    return f"session_access.allow_pairs does not list ['{caller_agent_id}', '{target_agent_id}']"


def caller_agent_id(ctx: ToolContext) -> str:
    return normalize_agent_id(ctx.agent_id or parse_agent_id(ctx.session_key or ""))


def row_field(row: object, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


async def session_agent_id(mgr: Any, session_key: str) -> str:
    """The agent a session belongs to: its row's ``agent_id``, else its key."""
    try:
        row = await mgr.get_session(session_key)
    except (AttributeError, NotImplementedError):
        row = None
    agent_id = row_field(row, "agent_id") if row is not None else None
    if isinstance(agent_id, str) and agent_id:
        return normalize_agent_id(agent_id)
    return parse_agent_id(session_key)


async def session_in_caller_scope(
    mgr: Any, ctx: ToolContext | None, session_key: str, *, legacy_parent: bool = True
) -> bool:
    """Whether *session_key* is the caller's own session or one it spawned.

    A row with no ``spawned_by`` falls back to ``parent_session_key`` unless
    *legacy_parent* is off (``[session_access]`` is, as the listing only
    follows ``spawned_by``).

    Contexts that may not read private memory (group/channel chats, cron,
    subagents) are confined to this scope by the transcript and send tools,
    the same way ``session_search`` and ``memory_search`` are denied there.
    """
    own = canonicalize_session_key(ctx.session_key if ctx is not None else None)
    target = canonicalize_session_key(session_key)
    if not own or not target:
        return False
    current = target
    for _ in range(MAX_SPAWN_DEPTH + 1):
        if current == own:
            return True
        try:
            row = await mgr.get_session(current)
        except (AttributeError, NotImplementedError):
            return False
        if row is None:
            return False
        parent = row_field(row, "spawned_by") or (
            row_field(row, "parent_session_key") if legacy_parent else None
        )
        if not isinstance(parent, str) or not parent:
            return False
        current = canonicalize_session_key(parent)
    return False


async def session_visibility_denial(
    mgr: Any,
    ctx: ToolContext | None,
    session_key: str,
    *,
    access: Any,
    child_answer: bool = False,
    legacy_parent: bool = False,
) -> str | None:
    """Why ``[session_access]`` hides *session_key* from this caller, or None.

    The one check every session tool shares (``sessions_send``,
    ``sessions_list``, ``sessions_history``, ``sessions_yield``,
    ``session_pin``; ``session_search``, ``acp`` and ``cron`` through
    ``session_access_denial``). The operator's own CLI and web console
    are exempt (:func:`~agentos.tools.authority.operator_caller`: not a turn
    someone else queued on a console session), and so is any
    call under the default settings, which reproduce the behavior from before
    the section existed. The caller's own session is always visible; the
    sessions it spawned are visible under every mode but ``self``, where only
    a page of a child's final answer (``child_answer``) is -- the rest of a
    completion this session was already handed. *access* is the
    ``[session_access]`` section to apply.
    *legacy_parent* also counts a row with only ``parent_session_key`` as
    spawned, for a caller that already admits such a row as its child.
    """
    if ctx is None or operator_caller(ctx):
        return None
    if access_is_default(access) and not api_turn(ctx):
        return None
    own = canonicalize_session_key(ctx.session_key)
    target = canonicalize_session_key(session_key)
    if own and target == own:
        return None
    mode = visibility(ctx, access)
    # The same ``spawned_by`` link ``sessions_list`` walks, so what a caller can
    # read is what it is listed.
    in_tree = await session_in_caller_scope(mgr, ctx, target, legacy_parent=legacy_parent)
    if mode == "self":
        if in_tree and child_answer:
            return None
        return "session_access.visibility is 'self'"
    if in_tree:
        return None
    if mode == "tree":
        if api_turn(ctx):
            return "an API turn reaches only its own session and the sessions it spawned"
        return "session_access.visibility is 'tree'"
    caller_agent = caller_agent_id(ctx)
    target_agent = await session_agent_id(mgr, target)
    if mode == "agent":
        if target_agent == caller_agent:
            return None
        return "session_access.visibility is 'agent'"
    return pair_denial(access, caller_agent, target_agent)


async def check_cross_agent(
    mgr: object,
    ctx: ToolContext | None,
    *,
    access: Any,
    resolve_subagent_policy: SubagentPolicyResolver,
    caller_agent_id: str,
    target_agent_id: str,
    verb: str,
    check_pairs: bool = True,
) -> None:
    """Refuse delegating to another agent unless the caller may.

    ``session_access`` (``agent_to_agent`` / ``allow_pairs``) is checked
    first, except for the operator's own turns, then
    ``subagents.allow_agents``: both must allow. When
    ``allow_agents`` is not set, an operator session may still reach any
    agent, but a caller whose own tool surface was narrowed by policy may not:
    the target agent's workspace, memory and credentials are outside what the
    operator scoped it to. ``check_pairs=False`` is for a caller that already
    ran the pair policy through :func:`session_visibility_denial`.
    """
    if target_agent_id == caller_agent_id:
        return
    # The operator's own turns are exempt from ``session_access`` (not from
    # ``allow_agents``), like every other check of that section.
    if check_pairs and not operator_caller(ctx):
        denial = pair_denial(access, caller_agent_id, target_agent_id)
        if denial is not None:
            _log.warning(
                "session_access.pair_denied",
                caller_agent_id=caller_agent_id,
                target_agent_id=target_agent_id,
                verb=verb,
            )
            raise ToolError(
                f"Cross-agent {verb} not allowed: '{caller_agent_id}' may not {verb} "
                f"'{target_agent_id}' ({denial})"
            )
    caller_policy = await resolve_subagent_policy(mgr, caller_agent_id)
    allow_agents = caller_policy.get("allow_agents")
    if allow_agents is not None:
        if "*" in allow_agents or target_agent_id in allow_agents:
            return
    elif not authority_restricted(ctx):
        return
    _log.warning(
        "subagent.allowlist_denied",
        caller_agent_id=caller_agent_id,
        target_agent_id=target_agent_id,
        allow_agents=allow_agents,
        verb=verb,
    )
    if allow_agents is None:
        raise ToolError(
            f"Cross-agent {verb} not allowed: '{caller_agent_id}' runs with a restricted tool "
            f"policy and may not reach '{target_agent_id}' unless subagents.allow_agents "
            "names it"
        )
    raise ToolError(
        f"Cross-agent {verb} not allowed: '{caller_agent_id}' may not {verb} "
        f"'{target_agent_id}' (allow_agents={allow_agents})"
    )


async def check_send_authority(
    mgr: Any,
    ctx: ToolContext | None,
    session_key: str,
    *,
    access: Any,
    resolve_subagent_policy: SubagentPolicyResolver,
) -> None:
    """Gate which sessions this caller may queue work on."""
    if ctx is None:
        return
    if private_memory_read_tools_blocked(ctx) and not await session_in_caller_scope(
        mgr, ctx, session_key
    ):
        raise SafeToolError(SEND_SCOPE_REFUSAL)
    if operator_caller(ctx) or (
        ctx.caller_kind in (CallerKind.CLI, CallerKind.WEB) and access_is_default(access)
    ):
        # The operator's own console may message any session, as before;
        # the queued turn still carries the console's authority. A turn
        # someone else queued on a console session is not the operator's, but
        # only a non-default ``[session_access]`` treats it differently: with
        # the defaults the console envelope keeps the exemption it always had.
        return
    denial = await session_visibility_denial(mgr, ctx, session_key, access=access)
    if denial is not None:
        _log.warning(
            "session_access.send_denied",
            session_key=ctx.session_key,
            target_session_key=session_key,
            reason=denial,
        )
        raise SafeToolError(f"sessions_send cannot reach '{session_key}' from here: {denial}")
    sender_agent_id = ctx.agent_id or parse_agent_id(ctx.session_key or "")
    try:
        await check_cross_agent(
            mgr,
            ctx,
            access=access,
            resolve_subagent_policy=resolve_subagent_policy,
            caller_agent_id=sender_agent_id,
            target_agent_id=parse_agent_id(canonicalize_session_key(session_key)),
            verb="send",
            # The visibility check above already applied the pair policy,
            # with the caller's own children exempt.
            check_pairs=False,
        )
    except ToolError as exc:
        raise SafeToolError(str(exc)) from exc


async def decide(
    action: Action,
    mgr: Any,
    ctx: ToolContext | None,
    session_key: str,
    *,
    access: Any,
    resolve_subagent_policy: SubagentPolicyResolver | None = None,
) -> Decision:
    """Whether *ctx* may *action* the session *session_key*, without raising.

    ``read`` is the visibility check alone; ``send`` adds the caller's own
    confinement and ``subagents.allow_agents``, and needs
    *resolve_subagent_policy*.
    """
    if action == "read":
        denial = await session_visibility_denial(mgr, ctx, session_key, access=access)
        return ALLOWED if denial is None else Decision(allowed=False, reason=denial)
    if action == "send":
        if resolve_subagent_policy is None:
            raise ValueError("a send decision needs resolve_subagent_policy")
        try:
            await check_send_authority(
                mgr,
                ctx,
                session_key,
                access=access,
                resolve_subagent_policy=resolve_subagent_policy,
            )
        except ToolError as exc:
            return Decision(allowed=False, reason=str(exc))
        return ALLOWED
    raise ValueError(f"unknown session action: {action!r}")
