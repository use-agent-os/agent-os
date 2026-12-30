"""Who may reach which session: the rules of ``[session_access]`` in one place.

Every surface that lets one session read, message or drive another asks here:
the session tools (``sessions_send``, ``sessions_list``, ``sessions_history``,
``sessions_yield``, ``session_pin``), ``session_search``, the ``acp`` tool,
``cron`` jobs bound to a session, and the gateway's own reads.

The package imports nothing else from ``agentos``: it is a leaf. Whoever asks
describes itself as a :class:`Caller` (the tools build one from their tool
context, :mod:`agentos.tools.session_access`), and :class:`AccessRules` is
handed the ``[session_access]`` section, the subagent policy and the session
key rules it applies. The session manager is passed to each call.

Three layers, checked in this order:

* the caller's own confinement: a context that may not read private memory (a
  group chat, cron, a subagent) reaches only its session and the sessions it
  spawned;
* ``[session_access]``: ``visibility`` (``all`` / ``agent`` / ``tree`` /
  ``self``), ``agent_to_agent`` and ``allow_pairs``. The operator's own CLI and
  web console are exempt, and so is any call under the default settings;
* ``subagents.allow_agents`` of the calling agent, for a cross-agent spawn or
  send.

Apart from who is asking, a session takes a message from another session only
while it is open (:func:`lifecycle_denial`) and no retry replaced it
(:func:`superseded_denial`): how its last run ended (``status``) does not
matter, so an idle chat or a subagent that already reported is reachable.

:meth:`AccessRules.decide` answers for one action without raising; the
``check_*`` methods raise :class:`~agentos.session_messaging.errors.AccessDeniedError`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from .errors import AccessDeniedError
from .queue_modes import Control

# The session tools' logger: these checks have always logged under it.
_log = structlog.get_logger("agentos.tools.sessions")

#: Reads a calling agent's merged ``subagents`` policy: ``(mgr, agent_id) -> dict``.
SubagentPolicyResolver = Callable[[Any, str], Awaitable[dict[str, Any]]]

Action = Literal["read", "send"]

#: ``sessions.lifecycle`` of a session that takes messages.
LIFECYCLE_OPEN = "open"

#: ``origin`` field of a spawned child's attempt record (``agentos.session.attempts``).
ATTEMPT_ORIGIN_KEY = "attempt"

#: ``origin`` field of a subagent spawned with ``peers=true``: its spawn group.
PEER_GROUP_ORIGIN_KEY = "peer_group"

#: How a session of the caller's spawn group stands to it (:meth:`AccessRules.group_relation`).
RELATION_PEER = "peer"
RELATION_PARENT = "parent"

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


@dataclass(frozen=True, slots=True)
class Caller:
    """Who is asking, in the terms the rules need and nothing more."""

    #: The session the caller runs on, as it names it.
    session_key: str | None = None
    #: The agent the caller runs as; read from the session key when not set.
    agent_id: str | None = None
    #: The operator's own turn: their CLI, web console or direct message, not
    #: a turn someone else queued there.
    operator: bool = False
    #: A turn in a CLI or web console envelope, whoever queued it.
    console: bool = False
    #: An OpenAI-compatible API turn, or work one started: it reaches only its
    #: own session and the sessions it spawned, whatever ``[session_access]``
    #: says. A client holding the token must not read or drive the operator's
    #: chats, an owner DM, or another agent's sessions through the agent.
    api: bool = False
    #: Its tool surface was narrowed below the operator's.
    restricted: bool = False
    #: It may not read private memory (a group chat, cron, a subagent).
    confined: bool = False


@dataclass(frozen=True, slots=True)
class KeyRules:
    """How session keys and agent ids are read; the session package's rules."""

    #: The canonical form of a session key (``""`` for none).
    canonical: Callable[[str | None], str]
    #: The agent a session key names.
    agent_of: Callable[[str], str]
    #: The normal form of an agent id.
    normalize_agent: Callable[[str], str]
    #: How many ``spawned_by`` links a session can sit below another.
    max_spawn_depth: int


def session_lifecycle(session: Any) -> str:
    """The ``lifecycle`` of a session row; ``open`` for a row without one."""
    value = row_field(session, "lifecycle")
    value = getattr(value, "value", value)
    return value if isinstance(value, str) and value else LIFECYCLE_OPEN


def lifecycle_denial(session_key: str, session: Any) -> str | None:
    """Why the session *session* takes no message from another session, or None.

    ``status`` is not asked: it records how the latest run ended and flips
    with every turn. An archived session was put away; a closed one was ended
    for good (``subagents kill``, a cascade from its parent, a closed coding
    harness). This stops agents and other sessions; what the operator types
    into a session is not asked here.
    """
    lifecycle = session_lifecycle(session)
    if lifecycle == LIFECYCLE_OPEN:
        return None
    return f"Session '{session_key}' is {lifecycle} and takes no new messages"


#: ``(attempt id, superseded_by mark)`` pairs this process knows were
#: released, whose clearing row write failed: the persisted mark is stranded
#: (no successor row), so it must not refuse the attempt it names. Keyed by
#: the exact mark, which a later claim overwrites with its own attempt id,
#: so a new retry of the same attempt is refused again from its claim on.
_RELEASED_MARKS: set[tuple[str, str]] = set()
_RELEASED_MARKS_MAX = 4096


def note_released_mark(attempt_id: str, mark: str) -> None:
    """Remember that the ``superseded_by`` *mark* on *attempt_id* was released.

    Only for a mark proven stranded -- its retry's spawn failed, or the boot
    sweep found no successor row -- whose clearing write then failed. The
    refusal below stays synchronous and never guesses from a missing
    successor row: while a retry is still starting, its mark has no
    successor row either, and that attempt must stay refused.
    """
    if not attempt_id or not mark:
        return
    if len(_RELEASED_MARKS) >= _RELEASED_MARKS_MAX:
        _RELEASED_MARKS.clear()
    _RELEASED_MARKS.add((attempt_id, mark))


def superseded_denial(session_key: str, session: Any) -> str | None:
    """Why the spawned child *session* takes no message: a retry replaced it; else None.

    ``sessions_spawn(retry_of=...)`` writes ``superseded_by`` on the attempt
    record of the child it replaces (:data:`ATTEMPT_ORIGIN_KEY`) when it
    claims the retry, before the new attempt is spawned, and takes it back
    only when that spawn fails. From the claim on, a turn there would run
    next to the new attempt (in its worktree, for a coding harness), so the
    session is refused even while its row is still open: the close that
    follows can fail, and a restart can come first. The one exception is a
    mark this process knows was released and could not clear from the row
    (:func:`note_released_mark`): no successor exists for it to run beside.
    """
    origin = row_field(session, "origin")
    record = origin.get(ATTEMPT_ORIGIN_KEY) if isinstance(origin, dict) else None
    if not isinstance(record, dict) or not record.get("superseded_by"):
        return None
    if (str(record.get("id") or ""), str(record["superseded_by"])) in _RELEASED_MARKS:
        return None
    return f"Session '{session_key}' was replaced by a retry and takes no new messages"


def message_denial(session_key: str, session: Any) -> str | None:
    """Why *session* takes no message from another session: not open, or replaced by a retry."""
    return lifecycle_denial(session_key, session) or superseded_denial(session_key, session)


def access_is_default(access: Any) -> bool:
    return (
        getattr(access, "visibility", "all") == "all"
        and getattr(access, "agent_to_agent", True) is not False
        and not getattr(access, "allow_pairs", None)
    )


def row_field(row: object, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def peer_group_of(row: object) -> str | None:
    """The spawn group written on a session row, if it was spawned into one."""
    origin = row_field(row, "origin") if row is not None else None
    group = origin.get(PEER_GROUP_ORIGIN_KEY) if isinstance(origin, dict) else None
    return group if isinstance(group, str) and group else None


@dataclass(frozen=True, slots=True)
class AccessRules:
    """The rules, with what they are applied with."""

    keys: KeyRules
    #: The ``[session_access]`` section to apply.
    access: Any
    #: Needed for a cross-agent check and a send decision.
    resolve_subagent_policy: SubagentPolicyResolver | None = None

    def visibility(self, caller: Caller | None) -> str:
        value = str(getattr(self.access, "visibility", "all"))
        if caller is not None and caller.api and value != "self":
            return "tree"
        return value

    def pair_denial(self, caller_agent_id: str, target_agent_id: str) -> str | None:
        """Why ``session_access`` refuses *caller* reaching *target*, or None.

        Both ids are normalized here, like the configured pairs, so a raw
        ``agent_id`` argument (``"Writer"``) matches the pair that names it.
        """
        caller_agent_id = self.keys.normalize_agent(caller_agent_id)
        target_agent_id = self.keys.normalize_agent(target_agent_id)
        if caller_agent_id == target_agent_id:
            return None
        if getattr(self.access, "agent_to_agent", True) is False:
            return "session_access.agent_to_agent is false"
        pairs = getattr(self.access, "allow_pairs", None) or []
        if not pairs:
            return None
        for source, dest in pairs:
            if source in ("*", caller_agent_id) and dest in ("*", target_agent_id):
                return None
        return (
            f"session_access.allow_pairs does not list ['{caller_agent_id}', '{target_agent_id}']"
        )

    def caller_agent_id(self, caller: Caller) -> str:
        return self.keys.normalize_agent(
            caller.agent_id or self.keys.agent_of(caller.session_key or "")
        )

    async def session_agent_id(self, mgr: Any, session_key: str) -> str:
        """The agent a session belongs to: its row's ``agent_id``, else its key."""
        try:
            row = await mgr.get_session(session_key)
        except (AttributeError, NotImplementedError):
            row = None
        agent_id = row_field(row, "agent_id") if row is not None else None
        if isinstance(agent_id, str) and agent_id:
            return self.keys.normalize_agent(agent_id)
        return self.keys.agent_of(session_key)

    async def in_caller_scope(
        self, mgr: Any, caller: Caller | None, session_key: str, *, legacy_parent: bool = True
    ) -> bool:
        """Whether *session_key* is the caller's own session or one it spawned.

        A row with no ``spawned_by`` falls back to ``parent_session_key`` unless
        *legacy_parent* is off (``[session_access]`` is, as the listing only
        follows ``spawned_by``).

        Contexts that may not read private memory (group/channel chats, cron,
        subagents) are confined to this scope by the transcript and send tools,
        the same way ``session_search`` and ``memory_search`` are denied there.
        """
        own = self.keys.canonical(caller.session_key if caller is not None else None)
        target = self.keys.canonical(session_key)
        if not own or not target:
            return False
        current = target
        for _ in range(self.keys.max_spawn_depth + 1):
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
            current = self.keys.canonical(parent)
        return False

    async def group_relation(
        self, mgr: Any, caller: Caller | None, session_key: str
    ) -> str | None:
        """How *session_key* belongs to the caller's spawn group, or ``None``.

        A subagent spawned with ``peers=true`` is in a group with the other
        subagents its parent spawned that way. ``RELATION_PEER`` for one of
        them, ``RELATION_PARENT`` for the parent itself. Both rows must name
        the same group and the same ``spawned_by``: the group is the parent's
        doing, and a value copied onto a row elsewhere joins nothing. What a
        peer spawned, and the parent's other children, are outside it.
        """
        own = self.keys.canonical(caller.session_key if caller is not None else None)
        target = self.keys.canonical(session_key)
        if not own or not target or own == target:
            return None
        try:
            mine = await mgr.get_session(own)
        except (AttributeError, NotImplementedError):
            return None
        group = peer_group_of(mine)
        parent = self.keys.canonical(row_field(mine, "spawned_by")) if group else ""
        if not group or not parent:
            return None
        if target == parent:
            return RELATION_PARENT
        try:
            theirs = await mgr.get_session(target)
        except (AttributeError, NotImplementedError):
            return None
        if (
            theirs is not None
            and peer_group_of(theirs) == group
            and self.keys.canonical(row_field(theirs, "spawned_by")) == parent
        ):
            return RELATION_PEER
        return None

    async def visibility_denial(
        self,
        mgr: Any,
        caller: Caller | None,
        session_key: str,
        *,
        child_answer: bool = False,
        legacy_parent: bool = False,
        grouped: bool = False,
    ) -> str | None:
        """Why ``[session_access]`` hides *session_key* from this caller, or None.

        The one check every session tool shares (``sessions_send``,
        ``sessions_list``, ``sessions_history``, ``sessions_yield``,
        ``session_pin``; ``session_search``, the transcript hits of
        ``memory_search``, ``acp`` and ``cron`` through
        ``session_access_denial``). The operator's own CLI and web console
        are exempt (not a turn someone else queued on a console session), and
        so is any call under the default settings, which reproduce the behavior
        from before the section existed. The caller's own session is always
        visible; the sessions it spawned are visible under every mode but
        ``self``, where only a page of a child's final answer (``child_answer``)
        is -- the rest of a completion this session was already handed.
        *legacy_parent* also counts a row with only ``parent_session_key`` as
        spawned, for a caller that already admits such a row as its child.
        *grouped* is for a send to a session of the caller's spawn group
        (:meth:`group_relation`): it stands where a spawned session does,
        except that the pair policy is still asked between two agents.
        """
        if caller is None or caller.operator:
            return None
        if access_is_default(self.access) and not caller.api:
            return None
        own = self.keys.canonical(caller.session_key)
        target = self.keys.canonical(session_key)
        if own and target == own:
            return None
        mode = self.visibility(caller)
        # The same ``spawned_by`` link ``sessions_list`` walks, so what a caller
        # can read is what it is listed.
        in_tree = await self.in_caller_scope(mgr, caller, target, legacy_parent=legacy_parent)
        if mode == "self":
            if in_tree and child_answer:
                return None
            return "session_access.visibility is 'self'"
        if grouped:
            return self.pair_denial(
                self.caller_agent_id(caller), await self.session_agent_id(mgr, target)
            )
        if in_tree:
            return None
        if mode == "tree":
            if caller.api:
                return "an API turn reaches only its own session and the sessions it spawned"
            return "session_access.visibility is 'tree'"
        caller_agent = self.caller_agent_id(caller)
        target_agent = await self.session_agent_id(mgr, target)
        if mode == "agent":
            if target_agent == caller_agent:
                return None
            return "session_access.visibility is 'agent'"
        return self.pair_denial(caller_agent, target_agent)

    async def check_cross_agent(
        self,
        mgr: object,
        caller: Caller | None,
        *,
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
        agent, but a caller whose own tool surface was narrowed by policy may
        not: the target agent's workspace, memory and credentials are outside
        what the operator scoped it to. ``check_pairs=False`` is for a caller
        that already ran the pair policy through :meth:`visibility_denial`.
        """
        if target_agent_id == caller_agent_id:
            return
        if self.resolve_subagent_policy is None:
            raise ValueError("a cross-agent check needs resolve_subagent_policy")
        # The operator's own turns are exempt from ``session_access`` (not from
        # ``allow_agents``), like every other check of that section.
        if check_pairs and not (caller is not None and caller.operator):
            denial = self.pair_denial(caller_agent_id, target_agent_id)
            if denial is not None:
                _log.warning(
                    "session_access.pair_denied",
                    caller_agent_id=caller_agent_id,
                    target_agent_id=target_agent_id,
                    verb=verb,
                )
                raise AccessDeniedError(
                    f"Cross-agent {verb} not allowed: '{caller_agent_id}' may not {verb} "
                    f"'{target_agent_id}' ({denial})"
                )
        caller_policy = await self.resolve_subagent_policy(mgr, caller_agent_id)
        allow_agents = caller_policy.get("allow_agents")
        if allow_agents is not None:
            if "*" in allow_agents or target_agent_id in allow_agents:
                return
        elif not (caller is not None and caller.restricted):
            return
        _log.warning(
            "subagent.allowlist_denied",
            caller_agent_id=caller_agent_id,
            target_agent_id=target_agent_id,
            allow_agents=allow_agents,
            verb=verb,
        )
        if allow_agents is None:
            raise AccessDeniedError(
                f"Cross-agent {verb} not allowed: '{caller_agent_id}' runs with a restricted tool "
                f"policy and may not reach '{target_agent_id}' unless subagents.allow_agents "
                "names it"
            )
        raise AccessDeniedError(
            f"Cross-agent {verb} not allowed: '{caller_agent_id}' may not {verb} "
            f"'{target_agent_id}' (allow_agents={allow_agents})"
        )

    async def check_send_authority(self, mgr: Any, caller: Caller | None, session_key: str) -> None:
        """Gate which sessions this caller may queue work on."""
        if caller is None:
            return
        grouped = False
        if caller.confined and not await self.in_caller_scope(mgr, caller, session_key):
            # A subagent spawned as a peer also reaches its group.
            grouped = await self.group_relation(mgr, caller, session_key) is not None
            if not grouped:
                raise AccessDeniedError(SEND_SCOPE_REFUSAL)
        if caller.operator or (caller.console and access_is_default(self.access)):
            # The operator's own console may message any session, as before;
            # the queued turn still carries the console's authority. A turn
            # someone else queued on a console session is not the operator's,
            # but only a non-default ``[session_access]`` treats it differently:
            # with the defaults the console envelope keeps the exemption it
            # always had.
            return
        denial = await self.visibility_denial(mgr, caller, session_key, grouped=grouped)
        if denial is not None:
            _log.warning(
                "session_access.send_denied",
                session_key=caller.session_key,
                target_session_key=session_key,
                reason=denial,
            )
            raise AccessDeniedError(
                f"sessions_send cannot reach '{session_key}' from here: {denial}"
            )
        # ``subagents.allow_agents`` is asked of this sender whoever it sends
        # to, its spawn group included: the parent's right to hand work to
        # another agent is not that agent's right to hand work back.
        sender_agent_id = caller.agent_id or self.keys.agent_of(caller.session_key or "")
        await self.check_cross_agent(
            mgr,
            caller,
            caller_agent_id=sender_agent_id,
            target_agent_id=self.keys.agent_of(self.keys.canonical(session_key)),
            verb="send",
            # The visibility check above already applied the pair policy,
            # with the caller's own children exempt.
            check_pairs=False,
        )

    async def control(self, mgr: Any, caller: Caller | None, session_key: str) -> Control:
        """Whether *caller* may drive the running turn of *session_key* (``control``).

        Driving is steering it, stopping it for a message of one's own, or
        just stopping it. It is asked on top of being allowed to send, and is
        not the whole answer: the turn itself still has to be one the caller
        has standing over (:mod:`agentos.session_messaging.queue_modes`).

        * ``tree`` (default): the sessions the caller spawned, at any depth.
        * ``pairs``: those, and any session of an agent ``control_pairs``
          names for the caller's agent (``[from, to]``, ``*`` for any).
        * ``none``: no session drives another.

        Every caller is an agent's tool call and is asked, the agent on the
        operator's own console included: a person drives a session through the
        console itself (the RPCs), not through this rule. A caller confined to
        its own tree (a group chat, cron, a subagent, an API turn) drives
        nothing outside it whatever the pairs say, with one exception: a
        subagent spawned with ``peers=true`` is asked the pairs for the other
        subagents of its spawn group, the sessions it may already message.
        Being a peer opens nothing here by itself: under ``tree`` peers do not
        steer or stop each other. Nobody drives its own session: the turn
        asking is the one running there.
        """
        if caller is None or not caller.session_key:
            return Control(allowed=False, denial="Only a session's own turn can drive another")
        own = self.keys.canonical(caller.session_key)
        target = self.keys.canonical(session_key)
        if own == target:
            return Control(
                allowed=False, denial="A session cannot steer or stop its own running turn"
            )
        ancestor = await self.in_caller_scope(mgr, caller, session_key, legacy_parent=False)
        mode = str(getattr(self.access, "control", "tree"))
        if mode == "none":
            return Control(
                allowed=False,
                ancestor=ancestor,
                denial="[session_access] control = \"none\": no session drives another's turn",
            )
        if ancestor:
            return Control(allowed=True, ancestor=True)
        if mode == "pairs" and (
            not (caller.confined or caller.api)
            or await self.group_relation(mgr, caller, session_key) == RELATION_PEER
        ):
            source = self.caller_agent_id(caller)
            dest = await self.session_agent_id(mgr, session_key)
            for pair in getattr(self.access, "control_pairs", None) or ():
                if len(pair) == 2 and pair[0] in ("*", source) and pair[1] in ("*", dest):
                    return Control(allowed=True)
        return Control(
            allowed=False,
            denial=(
                f"[session_access] control = \"{mode}\" does not let this session drive"
                f" '{session_key}': it did not spawn it"
                + (" and no control_pairs entry names the two agents" if mode == "pairs" else "")
            ),
        )

    async def decide(
        self, action: Action, mgr: Any, caller: Caller | None, session_key: str
    ) -> Decision:
        """Whether *caller* may *action* the session *session_key*, without raising.

        ``read`` is the visibility check alone; ``send`` adds the caller's own
        confinement and ``subagents.allow_agents``, and needs
        ``resolve_subagent_policy``. A send to a session that exists and is not
        open is refused whoever asks.
        """
        if action == "read":
            denial = await self.visibility_denial(mgr, caller, session_key)
            return ALLOWED if denial is None else Decision(allowed=False, reason=denial)
        if action == "send":
            if self.resolve_subagent_policy is None:
                raise ValueError("a send decision needs resolve_subagent_policy")
            try:
                await self.check_send_authority(mgr, caller, session_key)
            except AccessDeniedError as exc:
                return Decision(allowed=False, reason=str(exc))
            try:
                session = await mgr.get_session(session_key)
            except (AttributeError, NotImplementedError):
                session = None
            if session is not None:
                closed = message_denial(session_key, session)
                if closed is not None:
                    return Decision(allowed=False, reason=closed)
            return ALLOWED
        raise ValueError(f"unknown session action: {action!r}")
