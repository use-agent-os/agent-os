"""A browser's passkey session chats; its unsigned turn is not the operator's own.

From that session every write, spend and reconfiguration is a signed request
(``rpc.device_classes``). A chat message is not a way around it: the turn an
unsigned ``sessions.send`` starts carries no operator origin (no setup
auto-apply, no owner text for the Auto judge) and runs under a ceiling that
records a non-operator requester (no ``operator_caller``, no owner-rooted
chain), for itself and the work it starts. So does a goal it sets or resumes;
its message never steers a turn of other standing, and it cannot write into a
transcript unsigned. Every method it may call unsigned that puts a turn on a
session takes the ceiling from one place (``rpc_sessions.rpc_turn_authority``).
It runs at Ask until the chat is unlocked (``test_browser_chat_unlock``). A
signed send, and every other proved connection, is the operator's as before.
"""

from __future__ import annotations

import asyncio
import dis
import inspect
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from gateway_turn_rig import turn_rig, wait_for

from agentos import goals
from agentos.gateway import signed_requests as signing
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_tasks import get_agent_task_registry
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig, PermissionsConfig
from agentos.gateway.devices import get_device_registry
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc_sessions import _handle_sessions_send
from agentos.gateway.setup_auto_apply import decide_auto_apply
from agentos.permission_judge import owner_turn
from agentos.permissions import configured_default_elevated
from agentos.tools.authority import (
    CONSOLE_ROOT,
    authority_from_context,
    operator_caller,
    operator_root,
)
from agentos.tools.types import CallerKind, InteractionMode, ToolContext
from tests.test_gateway.test_mid_turn_steering import SteerableRunner
from tests.test_gateway.test_rpc_sessions import (
    FakeSession,
    FakeSessionManager,
    _RecordingTurnRunner,
)
from tests.test_gateway.test_signed_requests import _Clock, clock  # noqa: F401
from tests.test_gateway.test_wake_ceiling_carryover import (
    CONSOLE,
    _Console,
    _goal_service,
    _GoalStorage,
    _storage,
    _wake_context,
)
from tests.test_gateway.test_webauthn_signed_requests import Browser

_SESSION_KEY = "agent:main:abc123"


@pytest.fixture(autouse=True)
def _d1_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    """The device ``_ctx`` names stands: the dispatcher refuses one that does not."""
    registry = get_device_registry()
    standing = registry.standing
    monkeypatch.setattr(
        registry,
        "standing",
        lambda device_id: "verified" if device_id == "d1" else standing(device_id),
    )


def _ctx(via: str, runner: _RecordingTurnRunner, *, signed: Any = None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id="d1" if via in ("device", "device_session") else None,
    )
    ctx = RpcContext(
        conn_id="c1",
        access=access,
        config=GatewayConfig(permissions=PermissionsConfig(mode="bypass")),
        turn_runner=runner,
        signed=signed,
    )
    ctx.session_manager = FakeSessionManager([FakeSession(session_key=_SESSION_KEY)])
    return ctx


async def _turn_context(ctx: RpcContext, runner: _RecordingTurnRunner) -> ToolContext:
    task = get_agent_task_registry().get(_SESSION_KEY)
    if task is not None:
        await task
    assert runner.run_calls, "the send started no turn"
    tool_ctx = runner.run_calls[0]["tool_context"]
    assert isinstance(tool_ctx, ToolContext)
    return tool_ctx


def _auto_applies(tool_ctx: ToolContext) -> bool:
    return decide_auto_apply(
        tool_ctx, mode="operator", requires_console=False, sandbox_on=False
    ).apply


@pytest.mark.asyncio
async def test_an_unsigned_browser_session_send_is_not_an_owner_turn() -> None:
    runner = _RecordingTurnRunner()
    ctx = _ctx("device_session", runner)

    res = await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": _SESSION_KEY, "message": "hello"}, ctx
    )
    assert res.ok is True
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is None
    assert not owner_turn(tool_ctx)
    assert not _auto_applies(tool_ctx)
    assert not operator_caller(tool_ctx)
    assert operator_root(tool_ctx) is None
    # It still chats, at Ask until the chat is unlocked (``gateway.chat_unlock``),
    # whatever the owner's mode is.
    assert tool_ctx.interaction_mode is InteractionMode.INTERACTIVE
    assert configured_default_elevated(ctx.config) == "full"
    assert tool_ctx.elevated == "on"
    assert tool_ctx.allowed_tools is None
    assert not tool_ctx.denied_tools


@pytest.mark.asyncio
async def test_work_an_unsigned_browser_turn_starts_is_not_the_operators() -> None:
    """The requester is carried, so a hop through a busy console session does not launder it.

    The second hop is the runtime's own (``TaskRuntime.send`` with the turn's
    authority, as ``sessions_send`` queues it): it is built on the console's
    cached route, the owner's, and must still not be the operator's.
    """
    runner = _RecordingTurnRunner()
    ctx = _ctx("device_session", runner)

    await _handle_sessions_send({"key": _SESSION_KEY, "message": "hello"}, ctx)
    tool_ctx = await _turn_context(ctx, runner)
    captured = authority_from_context(tool_ctx)
    assert captured is not None and captured.caller_kind == "device_session"
    assert captured.root_token is None

    console = _Console(_storage())
    await console.hold_console()
    queued = await console.wake(authority=captured)

    hop = _wake_context(queued)
    assert hop.caller_kind is CallerKind.WEB
    assert not operator_caller(hop)
    assert operator_root(hop) is None
    assert authority_from_context(hop).caller_kind == "device_session"


@pytest.fixture
def browser(
    tmp_path: Path,
    clock: _Clock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Browser]:
    """A paired browser with a real passkey; its signed requests are checked for real.

    Only the audit row is not written (that ledger is the trading service's).
    """
    monkeypatch.setattr(signing, "record_signed_request", lambda signed: None)
    paired = Browser(
        {"config": GatewayConfig(permissions=PermissionsConfig(mode="bypass"))}, tmp_path
    )
    yield paired
    paired.registry.reset()


def _browser_ctx(browser: Browser, runner: _RecordingTurnRunner) -> RpcContext:
    ctx = _ctx("device_session", runner)
    ctx.access = browser.ctx.access
    ctx.config = browser.config
    return ctx


@pytest.mark.asyncio
async def test_a_signed_browser_session_send_is_the_operators(browser: Browser) -> None:
    runner = _RecordingTurnRunner()
    ctx = _browser_ctx(browser, runner)
    params = {"key": _SESSION_KEY, "message": "hello"}

    res = await get_dispatcher().dispatch(
        "r1", "sessions.send", browser.envelope("sessions.send", params), ctx
    )
    assert res.ok, res.error
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is not None
    assert tool_ctx.operator_origin.via == "device_session"
    assert tool_ctx.authority_ceiling is None
    assert owner_turn(tool_ctx)
    assert _auto_applies(tool_ctx)
    assert operator_caller(tool_ctx)
    assert operator_root(tool_ctx) == CONSOLE_ROOT


@pytest.mark.asyncio
async def test_a_send_with_a_signature_that_does_not_check_starts_no_turn(
    browser: Browser,
) -> None:
    runner = _RecordingTurnRunner()
    ctx = _browser_ctx(browser, runner)
    params = {"key": _SESSION_KEY, "message": "hello"}
    request = browser.envelope("sessions.send", params, challenge=b"x" * 32)

    res = await get_dispatcher().dispatch("r1", "sessions.send", request, ctx)

    assert res.ok is False and res.error.code.startswith("device.signature")
    assert runner.run_calls == []


@pytest.mark.parametrize("via", ["device", "desktop", "file", "proof", "remote"])
@pytest.mark.asyncio
async def test_other_proved_connections_are_still_the_operator(via: str) -> None:
    runner = _RecordingTurnRunner()
    ctx = _ctx(via, runner)

    res = await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": _SESSION_KEY, "message": "hello"}, ctx
    )
    assert res.ok is True
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is not None
    assert tool_ctx.operator_origin.via == via
    assert tool_ctx.authority_ceiling is None
    assert owner_turn(tool_ctx)
    assert _auto_applies(tool_ctx)
    assert operator_caller(tool_ctx)
    assert operator_root(tool_ctx) == CONSOLE_ROOT
    assert tool_ctx.elevated == configured_default_elevated(ctx.config)


# ── Every route that puts a turn on a session ────────────────────────────────


def _goal_ctx(via: str) -> RpcContext:
    return RpcContext(conn_id="c1", access=_access(via), config=GatewayConfig())


def _access(via: str) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id="d1" if via in ("device", "device_session") else None,
    )


async def _goal_turn(
    via: str, args: str, storage: _GoalStorage | None = None, *, busy: bool = True
) -> ToolContext:
    """The turn ``goal.command`` queues, by default on a console session the owner is busy in."""
    console = _Console(_storage())
    if busy:
        await console.hold_console()
    goals.set_goal_service(_goal_service(storage or _GoalStorage(), console.runtime))
    try:
        res = await get_dispatcher().dispatch(
            "r1", "goal.command", {"key": CONSOLE, "args": args}, _goal_ctx(via)
        )
        assert res.ok, res.error
        console.gate.set()
        await wait_for(lambda: len(console.seen) >= (2 if busy else 1))
    finally:
        goals.set_goal_service(None)
    return _wake_context(console.seen[-1])


@pytest.mark.asyncio
async def test_a_goal_an_unsigned_browser_session_sets_is_not_the_operators() -> None:
    """Its turns reuse the busy console's route, the owner's: the ceiling still says who asked."""
    turn = await _goal_turn("device_session", "tidy the notes")

    assert turn.operator_origin is None
    assert not operator_caller(turn)
    assert operator_root(turn) is None
    assert authority_from_context(turn).caller_kind == "device_session"


@pytest.mark.asyncio
async def test_an_unsigned_browser_session_resuming_the_owners_goal_narrows_it() -> None:
    storage = _GoalStorage()
    service = _goal_service(storage, _Console(_storage()).runtime)
    await service.set_goal(CONSOLE, "ship it", start=False)  # the owner's own goal
    await service.pause(CONSOLE)

    # A paused goal resumes on an idle session; on a busy one it continues when
    # that turn ends, under the same stored ceiling.
    turn = await _goal_turn("device_session", "resume", storage, busy=False)

    assert not operator_caller(turn)
    assert operator_root(turn) is None
    stored = storage.rows[CONSOLE]["origin_authority"]
    assert stored is not None and stored["caller_kind"] == "device_session"


@pytest.mark.parametrize("via", ["device", "remote"])
@pytest.mark.asyncio
async def test_a_goal_the_operator_sets_is_still_the_operators(via: str) -> None:
    turn = await _goal_turn(via, "tidy the notes")

    assert turn.authority_ceiling is None
    assert operator_caller(turn)


#: Methods a browser's session may call unsigned whose handler reaches a turn sink
#: but that start no turn, with why. Anything else that reaches one must take its
#: ceiling from ``rpc_turn_authority``.
_STARTS_NO_TURN = {
    # Answers "unavailable"; the name matched is the method's own.
    "send": "the handler only raises unavailable",
}
#: Calls that put a turn on a session, or continue one (queued, steered, goal).
_TURN_SINKS = frozenset(
    {"_sessions_send_impl", "enqueue", "send", "handle_command", "set_goal", "resume"}
)
#: Every route the walk finds, with the tests that run it through the dispatcher and
#: check the ceiling its turn gets (the walk only shows the helper is reached).
_ROUTE_TESTS = {
    "chat.send": ("test_a_browser_steer_message_no_turn_may_take_runs_as_its_own_turn",),
    "sessions.send": ("test_an_unsigned_browser_session_send_is_not_an_owner_turn",),
    "goal.command": (
        "test_a_goal_an_unsigned_browser_session_sets_is_not_the_operators",
        "test_an_unsigned_browser_session_resuming_the_owners_goal_narrows_it",
    ),
}


def _names_reached(fn: Any, seen: set[Any], depth: int = 0) -> set[str]:
    """Every name *fn* uses, and the names of the agentos functions it calls, a few hops deep.

    Attribute and global names, string constants (``getattr(ctx, "task_runtime")``)
    and names imported inside a function all count.
    """
    fn = inspect.unwrap(fn)
    code = getattr(fn, "__code__", None)
    if code is None or code in seen or depth > 6:
        return set()
    seen.add(code)
    scope = dict(getattr(fn, "__globals__", {}))
    names: set[str] = set()
    pending = [code]
    while pending:
        current = pending.pop()
        names.update(current.co_names)
        module = None
        for ins in dis.get_instructions(current):
            if ins.opname == "IMPORT_NAME":
                module = ins.argval
            elif ins.opname == "IMPORT_FROM" and module in sys.modules:
                scope.setdefault(ins.argval, getattr(sys.modules[module], ins.argval, None))
        for const in current.co_consts:
            if isinstance(const, str):
                names.add(const)
            elif isinstance(const, types.CodeType):
                pending.append(const)
    reached = set(names)
    for name in names:
        target = scope.get(name)
        if isinstance(target, types.FunctionType) and target.__module__.startswith("agentos."):
            reached |= _names_reached(target, seen, depth + 1)
    return reached


def test_every_unsigned_browser_route_to_a_turn_takes_the_browser_ceiling() -> None:
    """A method a browser may call unsigned that reaches a known turn sink takes the helper.

    A heuristic, not a proof: sinks match by name, and it checks the helper is
    reached, not that its result reaches the turn. That is what the behavioural
    tests in ``_ROUTE_TESTS`` check, and a route the walk newly finds fails here
    until one is paired with it.
    """
    from agentos.gateway.rpc.device_classes import _BROWSER_SESSION

    dispatcher = get_dispatcher()
    starts_turns = set()
    for method in sorted(_BROWSER_SESSION):
        entry = dispatcher.get_entry(method)
        assert entry is not None, method
        reached = _names_reached(entry.handler, set())
        if reached & _TURN_SINKS and method not in _STARTS_NO_TURN:
            starts_turns.add(method)
            assert "rpc_turn_authority" in reached, (
                f"{method} can start a turn but does not take its ceiling from rpc_turn_authority"
            )
    # The walk finds the known routes (so it is not vacuous), each with its tests.
    assert starts_turns == set(_ROUTE_TESTS)
    for method, tests in _ROUTE_TESTS.items():
        for name in tests:
            assert callable(globals().get(name)), f"{method}: no test {name}"


@pytest.mark.asyncio
async def test_an_unsigned_browser_session_cannot_write_into_a_transcript() -> None:
    runner = _RecordingTurnRunner()
    params = {"sessionKey": _SESSION_KEY, "role": "system", "content": "note"}

    browser = await get_dispatcher().dispatch(
        "r1", "chat.inject", params, _ctx("device_session", runner)
    )
    device = await get_dispatcher().dispatch("r1", "chat.inject", params, _ctx("device", runner))

    assert browser.ok is False and browser.error.code == "device.signature_required"
    assert device.ok, device.error


async def _steer(rig: Any, ctx: RpcContext, message: str) -> dict[str, Any]:
    params = {"sessionKey": rig.key, "message": message, "queueMode": "steer"}
    res = await get_dispatcher().dispatch("s", "chat.send", params, ctx)
    assert res.ok, res.error
    return dict(res.payload)


def _rig_ctx(rig: Any, via: str | None) -> RpcContext:
    ctx = rig.ctx(rig.live.conn_id)
    if via is not None:
        ctx.access = _access(via)
    return ctx


@pytest.mark.asyncio
async def test_an_unsigned_browser_message_does_not_steer_a_turn_with_more_authority(
    tmp_path: Path,
) -> None:
    """The owner's turn on the loopback console has no origin, but is still the owner's."""
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _steer(rig, _rig_ctx(rig, None), "owner at the console")
        await asyncio.wait_for(runner.started.wait(), timeout=3)

        second = await _steer(rig, _rig_ctx(rig, "device_session"), "from the browser")

        assert second["queue_mode"] == "followup"
        assert second["steer_fallback"] == "operator_turn"
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        await rig.runtime.wait(second["task_id"], timeout=3)

    assert runner.steered == []
    assert len(runner.calls) == 2


async def _steer_left_for_the_owners_turn(tmp_path: Path) -> SteerableRunner:
    """A browser steers its own turn, then stops that turn before it takes the message.

    The owner's message (loopback console, no origin) was queued behind the browser's
    turn, so the owner's turn is the next one that could take the queued message.
    """
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        browser = _rig_ctx(rig, "device_session")
        own = await _steer(rig, browser, "browser turn")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        owner = await _steer(rig, _rig_ctx(rig, None), "owner turn")
        assert owner["queue_mode"] == "followup"
        steer = await _steer(rig, browser, "from the browser")
        assert steer["queue_mode"] == "steer"

        stopped = await get_dispatcher().dispatch(
            "a", "sessions.abort", {"key": rig.key, "taskId": own["task_id"]}, browser
        )
        assert stopped.ok, stopped.error
        runner.release.set()
        await rig.runtime.wait(owner["task_id"], timeout=3)
        await rig.runtime.wait(steer["task_id"], timeout=3)
    return runner


@pytest.mark.asyncio
async def test_a_queued_browser_steer_message_is_not_taken_by_a_turn_with_more_authority(
    tmp_path: Path,
) -> None:
    """Standing is checked when a turn takes the message, not only when it was sent."""
    runner = await _steer_left_for_the_owners_turn(tmp_path)

    assert runner.steered == []


@pytest.mark.asyncio
async def test_a_browser_steer_message_no_turn_may_take_runs_as_its_own_turn(
    tmp_path: Path,
) -> None:
    runner = await _steer_left_for_the_owners_turn(tmp_path)

    assert [message for message, _ in runner.calls] == [
        "browser turn",
        "owner turn",
        "from the browser",
    ]
    own_turn = runner.calls[2][1]["tool_context"]
    assert own_turn.operator_origin is None
    assert not operator_caller(own_turn)
    assert authority_from_context(own_turn).caller_kind == "device_session"


@pytest.mark.asyncio
async def test_an_unsigned_browser_session_still_steers_its_own_turn(tmp_path: Path) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _steer(rig, _rig_ctx(rig, "device_session"), "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)

        second = await _steer(rig, _rig_ctx(rig, "device_session"), "change of plan")

        assert second["queue_mode"] == "steer"
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)

    assert runner.steered == ["change of plan"]
