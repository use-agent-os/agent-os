"""What follows from a console turn of yours keeps your standing.

The wake of a child your console turn spawned is built from that turn's route
and ceiling (``TaskRuntime._note_owner_spawn``). Two other turns follow from a
console turn without being such a wake, and used to run on a bare ``SYSTEM``
route (an ``agent`` caller with no permission mode, so a coding harness it
messaged asked before every command):

* the reply to a request the turn sent another session, when it arrives after
  the turn ended (``session_messaging.replies``);
* the next turn of the session's ``/goal``.

The runtime now remembers every console turn of yours as it ends, and builds
those two from it. These tests run a real ``TaskRuntime`` on a real ledger and
read the context each turn would get. The last section holds the matrix in
``docs/approvals-and-permissions.md`` ("What a turn inherits") to the code.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos import run_kinds
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext, ConnectionSurface
from agentos.gateway.boot import console_standing
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    RouteEnvelope,
    build_channel_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc_goals import _console_route
from agentos.gateway.task_runtime import TaskRuntime
from agentos.permissions import configured_default_elevated, configured_owner_dm_mode
from agentos.session.storage import SessionStorage
from agentos.tools.authority import authority_from_context, operator_root
from agentos.tools.builtin.acp_spawn import harness_turn_mode
from agentos.tools.types import CallerKind, OperatorOrigin, ToolAuthority, ToolContext

#: Only ends a test that hangs: on a busy Windows runner each step can take a second or two.
TURN_TIMEOUT_S = 60.0

CONSOLE = "agent:main:webchat:abc123"
OTHER_CHAT = "agent:main:webchat:zzz999"
OTHER_AGENT = "agent:research:main"
SUB = "agent:main:subagent:feedc0de"
OWNER = "424242"
DM = f"agent:main:tg:direct:{OWNER}"

REPLY = {"kind": "inter_session"}
CONTINUATION = {"kind": "internal_system"}
WAKE = {"kind": "wake"}


def _config() -> GatewayConfig:
    config = GatewayConfig()
    config.permissions.mode = "auto"
    return config


def _ctx(envelope: RouteEnvelope, config: GatewayConfig) -> ToolContext:
    """The context a turn on *envelope* runs with (``boot.dispatch_task_runtime_turn``)."""
    return tool_context_from_envelope(
        envelope,
        workspace_strict=None,
        default_elevated=configured_default_elevated(config),
        owner_dm_mode=configured_owner_dm_mode(config),
    )


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Flow:
    """A real ``TaskRuntime`` wired as boot wires it; every turn records its context."""

    def __init__(self, storage: SessionStorage) -> None:
        self.config = _config()
        self.ctx: dict[str, ToolContext] = {}
        self.sent_authority: dict[str, ToolAuthority | None] = {}
        self.children: dict[str, str] = {}
        self._spawn: dict[str, tuple[str, str]] = {}
        self.runtime = TaskRuntime(
            storage=storage, turn_handler=self._turn, running_heartbeat_interval_s=None
        )
        self.runtime.set_owner_standing(lambda route: console_standing(route, self.config))

    async def _turn(self, run: Any) -> None:
        ctx = _ctx(run.envelope, self.config)
        self.ctx[run.task_id] = ctx
        # What a ``sessions_send`` or a spawn made from this turn would carry.
        self.sent_authority[run.task_id] = authority_from_context(ctx)
        spawn = self._spawn.pop(run.message, None)
        if spawn is not None:
            child_key, kind = spawn
            child = build_subagent_route_envelope(
                session_key=child_key,
                parent_session_key=run.envelope.session_key,
                parent_task_id=run.task_id,
                spawn_depth=int(run.envelope.metadata.get("spawn_depth") or 0) + 1,
                authority=authority_from_context(ctx),
            )
            # A harness turn is never the session's cached route (``acp_spawn``).
            extra = {"update_envelope_cache": False} if kind == run_kinds.ACP else {}
            handle = await self.runtime.enqueue(child, "child work", run_kind=kind, **extra)
            self.children[run.task_id] = handle.task_id

    def spawning(self, message: str, child_key: str, kind: str = run_kinds.SUBAGENT) -> str:
        """Have the turn whose text is *message* spawn a child on *child_key*."""
        self._spawn[message] = (child_key, kind)
        return message

    async def turn(self, envelope: RouteEnvelope, message: str = "do it") -> str:
        handle = await self.runtime.enqueue(envelope, message)
        await self.runtime.wait(handle.task_id, timeout=TURN_TIMEOUT_S)
        child = self.children.get(handle.task_id)
        if child is not None:
            await self.runtime.wait(child, timeout=TURN_TIMEOUT_S)
        return handle.task_id

    async def sent(self, session_key: str, **kwargs: Any) -> ToolContext:
        kwargs.setdefault("provenance", dict(REPLY))
        handle = await self.runtime.send(session_key, "and then", **kwargs)
        await self.runtime.wait(handle.task_id, timeout=TURN_TIMEOUT_S)
        return self.ctx[handle.task_id]

    async def reply_to(self, asking_task_id: str, session_key: str = CONSOLE) -> ToolContext:
        """The turn ``PeerReplies.deliver`` queues for a request *asking_task_id* sent."""
        return await self.sent(
            session_key,
            authority=await self.runtime.task_ceiling(asking_task_id),
            owner_turn_id=asking_task_id,
        )


@pytest.fixture
async def flow(storage: SessionStorage) -> AsyncIterator[_Flow]:
    made = _Flow(storage)
    yield made
    await made.runtime.shutdown()


def _web(session_key: str = CONSOLE) -> RouteEnvelope:
    return build_web_route_envelope(session_key=session_key, conn_id="c1")


def _agent_connection() -> RouteEnvelope:
    web = _web()
    web.runtime_state.agent_connection = True
    return web


def _your_dm() -> RouteEnvelope:
    msg = IncomingMessage(
        sender_id=OWNER,
        channel_id=OWNER,
        content="hi",
        metadata={"is_group": False, DIRECT_1TO1_METADATA_KEY: True},
    )
    envelope = build_channel_route_envelope(msg, session_key=DM, session_prefix="tg")
    # What ``channel_dispatch._mark_operator_dm`` records for a listed, verified sender.
    envelope.runtime_state.operator_origin = OperatorOrigin(
        surface="channel_dm",
        via="setup_approvers",
        channel="tg",
        sender_id=OWNER,
        reply_to=OWNER,
        verified_sender=True,
    )
    return envelope


def _a_group() -> RouteEnvelope:
    msg = IncomingMessage(
        sender_id="777", channel_id="-100", content="hi", metadata={"is_group": True}
    )
    return build_channel_route_envelope(
        msg, session_key="agent:main:tg:group:-100", session_prefix="tg"
    )


def _yours(ctx: ToolContext) -> None:
    """A console turn of your chain, under Auto, as derived work."""
    assert ctx.caller_kind is CallerKind.WEB
    assert operator_root(ctx) == "console"
    assert ctx.elevated == "bypass"
    assert harness_turn_mode(ctx) == "auto"
    # Derived work: it carries the turn's ceiling and is never your own message.
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.caller_kind == "web"
    assert ctx.operator_origin is None


def _bare(ctx: ToolContext) -> None:
    """The bare system route: an agent caller with no mode and no root."""
    assert ctx.caller_kind is CallerKind.AGENT
    assert ctx.elevated is None
    assert operator_root(ctx) is None
    assert harness_turn_mode(ctx) is None


# ---------------------------------------------------------------------------
# The reply to a request your console turn sent
# ---------------------------------------------------------------------------


async def test_a_reply_to_your_idle_console_session_keeps_your_standing(flow: _Flow) -> None:
    asked = await flow.turn(_web())

    _yours(await flow.reply_to(asked))


async def test_a_reply_to_a_wake_of_your_chain_keeps_your_standing(flow: _Flow) -> None:
    spawned = await flow.turn(_web(), flow.spawning("go", SUB))
    handle = await flow.runtime.send(CONSOLE, "back", provenance=WAKE, origin_task_id=spawned)
    await flow.runtime.wait(handle.task_id, timeout=TURN_TIMEOUT_S)

    _yours(await flow.reply_to(handle.task_id))


@pytest.mark.parametrize(
    ("route", "session_key"),
    [(_agent_connection, CONSOLE), (_a_group, "agent:main:tg:group:-100")],
    ids=["an-agent-connection", "a-group-chat"],
)
async def test_a_reply_to_a_turn_anyone_else_started_stays_bare(
    flow: _Flow, route: Any, session_key: str
) -> None:
    asked = await flow.turn(route())

    _bare(await flow.reply_to(asked, session_key))


async def test_a_reply_under_a_ceiling_without_your_root_stays_bare(flow: _Flow) -> None:
    """The asking turn's ledger row was pruned: the reply gets the narrowest ceiling."""
    asked = await flow.turn(_web())
    unknown = ToolAuthority(allowed_tools=frozenset(), restricted=True, sandboxed=True)

    ctx = await flow.sent(CONSOLE, authority=unknown, owner_turn_id=asked)

    _bare(ctx)
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.restricted


async def test_a_reply_names_no_other_session_into_your_standing(flow: _Flow) -> None:
    asked = await flow.turn(_web())

    _bare(await flow.sent(OTHER_CHAT, authority=None, owner_turn_id=asked))


async def test_a_restart_leaves_the_reply_without_your_standing(
    flow: _Flow, storage: SessionStorage
) -> None:
    asked = await flow.turn(_web())

    restarted = _Flow(storage)  # a new process remembers no turn
    try:
        _bare(await restarted.reply_to(asked))
    finally:
        await restarted.runtime.shutdown()


async def test_a_runtime_told_of_no_standing_remembers_only_spawns(
    storage: SessionStorage,
) -> None:
    plain = _Flow(storage)
    plain.runtime.set_owner_standing(None)
    try:
        asked = await plain.turn(_web())
        _bare(await plain.reply_to(asked))
    finally:
        await plain.runtime.shutdown()


async def test_a_turn_remembered_for_its_child_keeps_the_childs_ceiling(flow: _Flow) -> None:
    spawned = await flow.turn(_web(), flow.spawning("go", SUB))
    at_spawn = flow.runtime._owner_spawns[spawned][1]

    assert at_spawn == flow.sent_authority[spawned]
    _yours(await flow.reply_to(spawned))
    assert flow.runtime._owner_spawns[spawned][1] is at_spawn


# ---------------------------------------------------------------------------
# The turns of a goal
# ---------------------------------------------------------------------------


async def test_a_goal_typed_at_your_console_runs_every_turn_with_your_standing(
    flow: _Flow,
) -> None:
    """``/goal`` on an idle chat: the first turn, then each one after the turn before it."""
    first = await flow.runtime.send(
        CONSOLE, "start", provenance=dict(CONTINUATION), console_route=_web()
    )
    await flow.runtime.wait(first.task_id, timeout=TURN_TIMEOUT_S)
    _yours(flow.ctx[first.task_id])

    follows = first.task_id
    for _ in range(3):
        handle = await flow.runtime.send(
            CONSOLE, "continue", provenance=dict(CONTINUATION), owner_turn_id=follows
        )
        await flow.runtime.wait(handle.task_id, timeout=TURN_TIMEOUT_S)
        _yours(flow.ctx[handle.task_id])
        follows = handle.task_id


async def test_a_goal_the_agent_set_in_your_console_turn_continues_with_your_standing(
    flow: _Flow,
) -> None:
    yours = await flow.turn(_web())

    _yours(await flow.sent(CONSOLE, provenance=dict(CONTINUATION), owner_turn_id=yours))


async def test_a_goal_continues_bare_after_a_turn_anyone_else_ran(flow: _Flow) -> None:
    await flow.turn(_web())
    theirs = await flow.turn(_agent_connection())

    _bare(await flow.sent(CONSOLE, provenance=dict(CONTINUATION), owner_turn_id=theirs))


@pytest.mark.parametrize(
    "route",
    [_agent_connection, lambda: _web(OTHER_CHAT), _a_group],
    ids=["an-agent-connection", "another-chat", "a-channel-route"],
)
async def test_a_goal_typed_on_a_route_that_is_not_yours_here_starts_bare(
    flow: _Flow, route: Any
) -> None:
    _bare(await flow.sent(CONSOLE, provenance=dict(CONTINUATION), console_route=route()))


async def test_a_goal_narrowed_by_someone_else_loses_your_standing(flow: _Flow) -> None:
    """A ceiling stored with the goal that holds no console root still bounds its turns."""
    yours = await flow.turn(_web())
    theirs = ToolAuthority(restricted=True, caller_kind="channel", agent_id="main")

    ctx = await flow.sent(
        CONSOLE, provenance=dict(CONTINUATION), authority=theirs, owner_turn_id=yours
    )

    _bare(ctx)
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.caller_kind == "channel"


def _rpc(via: str | None = None, *, operator_via: str | None = "token") -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=operator_via,
        agent=AgentBinding(via=via, session_key=CONSOLE, agent_id="main") if via else None,
    )
    return RpcContext(conn_id="c1", access=access)


def test_goal_command_gives_your_console_route_and_nobody_elses() -> None:
    route = _console_route(_rpc(), CONSOLE)

    assert route is not None and route.session_key == CONSOLE
    assert route.runtime_state.operator_origin is None
    assert console_standing(route, _config()) is not None
    # An agent's connection, and a connection that proved no operator.
    assert _console_route(_rpc("token"), CONSOLE) is None
    assert _console_route(_rpc(operator_via=None), CONSOLE) is None
    channel = RpcContext(
        conn_id="c2",
        access=AccessContext(
            surface=ConnectionSurface.CHANNEL, admitted=True, credential_verified=True
        ),
    )
    assert _console_route(channel, CONSOLE) is None


# ---------------------------------------------------------------------------
# The matrix in docs/approvals-and-permissions.md, "What a turn inherits"
# ---------------------------------------------------------------------------

#: row -> (caller kind, permission mode, whose chain, what a harness it messages follows)
Row = tuple[str, str | None, str | None, str | None]
YOURS: Row = ("web", "bypass", "console", "auto")
YOUR_SUBAGENT: Row = ("subagent", "bypass", "console", "auto")
BARE: Row = ("agent", None, None, None)


def _row(ctx: ToolContext) -> Row:
    return (ctx.caller_kind.value, ctx.elevated, operator_root(ctx), harness_turn_mode(ctx))


async def _wake(flow: _Flow, kind: str) -> ToolContext:
    spawned = await flow.turn(_web(), flow.spawning("go", SUB, kind))
    return await flow.sent(CONSOLE, provenance=dict(WAKE), origin_task_id=spawned)


async def _subagent_run(flow: _Flow) -> tuple[str, str]:
    """``(console turn, its subagent's run)``, both ended: the subagent session is idle."""
    spawned = await flow.turn(_web(), flow.spawning("go", SUB))
    return spawned, flow.children[spawned]


async def _console_spawns_a_subagent(flow: _Flow) -> ToolContext:
    _, run = await _subagent_run(flow)
    return flow.ctx[run]


async def _console_follows_up_an_idle_subagent(flow: _Flow) -> ToolContext:
    spawned, _ = await _subagent_run(flow)
    return await flow.sent(SUB, authority=flow.sent_authority[spawned])


async def _subagent_messages_a_sibling(flow: _Flow) -> ToolContext:
    _, run = await _subagent_run(flow)
    sibling = "agent:main:subagent:51b1196"
    other = await flow.turn(_web(), flow.spawning("go again", sibling))
    assert flow.children[other]
    return await flow.sent(sibling, authority=flow.sent_authority[run])


async def _subagent_wakes_after_its_own_child(flow: _Flow) -> ToolContext:
    grandchild = "agent:main:subagent:9a11e7"
    flow.spawning("child work", grandchild, run_kinds.ACP)
    _, run = await _subagent_run(flow)
    await flow.runtime.wait(flow.children[run], timeout=TURN_TIMEOUT_S)
    return await flow.sent(SUB, provenance=dict(WAKE), origin_task_id=run)


async def _console_messages_another_session(flow: _Flow, target: str) -> ToolContext:
    asked = await flow.turn(_web())
    return await flow.sent(target, authority=flow.sent_authority[asked])


async def _subagent_messages_your_console(flow: _Flow) -> ToolContext:
    _, run = await _subagent_run(flow)
    return await flow.sent(CONSOLE, authority=flow.sent_authority[run])


async def _reply(flow: _Flow) -> ToolContext:
    return await flow.reply_to(await flow.turn(_web()))


async def _goal(flow: _Flow) -> ToolContext:
    yours = await flow.turn(_web())
    return await flow.sent(CONSOLE, provenance=dict(CONTINUATION), owner_turn_id=yours)


async def _dm_wake(flow: _Flow) -> ToolContext:
    spawned = await flow.turn(_your_dm(), flow.spawning("go", SUB))
    assert operator_root(flow.ctx[flow.children[spawned]]) == "owner_dm"
    return await flow.sent(DM, provenance=dict(WAKE), origin_task_id=spawned)


async def _group_wake(flow: _Flow) -> ToolContext:
    spawned = await flow.turn(_a_group(), flow.spawning("go", SUB))
    return await flow.sent(
        "agent:main:tg:group:-100", provenance=dict(WAKE), origin_task_id=spawned
    )


async def _group_subagent(flow: _Flow) -> ToolContext:
    spawned = await flow.turn(_a_group(), flow.spawning("go", SUB))
    return flow.ctx[flow.children[spawned]]


MATRIX: list[tuple[str, Any, Row]] = [
    ("console spawns a subagent", _console_spawns_a_subagent, YOUR_SUBAGENT),
    ("console follows up its idle subagent", _console_follows_up_an_idle_subagent, YOUR_SUBAGENT),
    ("a subagent messages a sibling subagent", _subagent_messages_a_sibling, YOUR_SUBAGENT),
    ("a subagent wakes after its own child", _subagent_wakes_after_its_own_child, YOUR_SUBAGENT),
    ("console wakes after its subagent", lambda f: _wake(f, run_kinds.SUBAGENT), YOURS),
    ("console wakes after its harness", lambda f: _wake(f, run_kinds.ACP), YOURS),
    ("a reply reaches your idle console", _reply, YOURS),
    ("your goal's next turn", _goal, YOURS),
    (
        "console messages another chat of yours",
        lambda f: _console_messages_another_session(f, OTHER_CHAT),
        BARE,
    ),
    (
        "console messages another agent's session",
        lambda f: _console_messages_another_session(f, OTHER_AGENT),
        BARE,
    ),
    ("a subagent messages your idle console", _subagent_messages_your_console, BARE),
    ("your direct message wakes after its subagent", _dm_wake, BARE),
    ("a group chat's subagent", _group_subagent, ("subagent", None, None, None)),
    ("a group chat wakes after its subagent", _group_wake, BARE),
]


@pytest.mark.parametrize(
    ("case", "want"), [(c, w) for _, c, w in MATRIX], ids=[n for n, *_ in MATRIX]
)
async def test_what_a_turn_inherits(flow: _Flow, case: Any, want: Row) -> None:
    assert _row(await case(flow)) == want
