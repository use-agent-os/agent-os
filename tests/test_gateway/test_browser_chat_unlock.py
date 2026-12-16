"""A browser chat asks before it changes anything, until the passkey unlocks that chat.

With ``[auth.devices] mode = "required"`` a turn a browser's passkey session
starts unsigned runs at Ask whatever ``[permissions] mode`` says, and so does
the work it starts. ``chat.unlock`` (signed), or ``unlock: true`` on a signed
approval answer, lifts that one chat, for that one browser session, to the
owner's mode for a while (``gateway.chat_unlock``). The lift is looked up at
each tool call, so every way an unlock ends bites on the next call of a turn
already running.

These run the real dispatcher with a real software passkey, the real
``sessions.send`` route, and the real shell and file tools' decision.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gateway_turn_rig import wait_for
from pydantic import ValidationError

from agentos import goals, run_kinds
from agentos.application.approval_events import approval_display_item
from agentos.gateway import chat_unlock, websocket
from agentos.gateway.agent_tasks import get_agent_task_registry
from agentos.gateway.approval_queue import get_approval_queue
from agentos.gateway.chat_unlock import ChatUnlocks, get_chat_unlocks
from agentos.gateway.config import DevicesConfig, GatewayConfig, PermissionsConfig
from agentos.gateway.devices import session_digest
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.device_classes import device_method_class
from agentos.gateway.task_runtime import TaskRuntime
from agentos.permission_judge import owner_turn
from agentos.permission_modes import PermissionMode
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    approval_reaches_owner,
    authority_from_context,
    authority_from_stored_metadata,
    authority_to_metadata,
    context_elevated,
    narrow_authority,
    operator_caller,
    operator_root,
    stored_authority_metadata,
    stored_metadata,
)
from agentos.tools.builtin import control, filesystem, shell
from agentos.tools.builtin.acp_spawn import harness_mode_cap
from agentos.tools.types import (
    CallerKind,
    ToolAuthority,
    ToolContext,
    ToolError,
    current_tool_context,
)
from tests.test_gateway.test_browser_session_turn import (
    _auto_applies,
    _d1_stands,  # noqa: F401 - the stand-in device ``d1`` stands
    browser,  # noqa: F401
)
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
)
from tests.test_gateway.test_webauthn_devices import Passkey
from tests.test_gateway.test_webauthn_signed_requests import Browser
from tests.test_tools.test_cron_from_your_dm import (
    _SCHEDULE,
    _TASK,
    _call,
    _runtime_run_ctx,
    approvers,  # noqa: F401
    sched,  # noqa: F401
)
from tests.test_tools.test_permission_mode_gates import _asked, layout  # noqa: F401

CHAT = "agent:main:chat-a"
OTHER_CHAT = "agent:main:chat-b"
posix_shell = pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")


@pytest.fixture(autouse=True)
def unlocks(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> ChatUnlocks:  # noqa: F811
    """A store of its own, on the test's clock."""
    store = ChatUnlocks(clock_ms=clock)
    monkeypatch.setattr(chat_unlock, "_store", store)
    # The web console waits on the queue for its answer; here the tool returns at once.
    monkeypatch.setattr(shell, "_wait_for_inline_browser_approval", lambda background: False)
    return store


@pytest.fixture
def owner(browser: Browser, monkeypatch: pytest.MonkeyPatch) -> Browser:  # noqa: F811
    """The paired browser on a gateway whose owner runs at Auto."""
    browser.config.permissions = PermissionsConfig(mode="auto")
    monkeypatch.setattr(control, "_gateway_config", browser.config)
    return browser


def _session(browser: Browser, device_id: str | None = None) -> str:  # noqa: F811
    """A live device session of the browser's device (as signing in makes): its digest."""
    value, _ = browser.registry.sessions.mint(device_id or browser.id)
    return session_digest(value)


def _conn(
    browser: Browser,  # noqa: F811
    runner: _RecordingTurnRunner,
    session: str,
    device_id: str | None = None,
) -> RpcContext:
    """A connection of that device session, as the WebSocket handshake makes it."""
    access = replace(browser.context(device_id).access, device_session=session)
    ctx = RpcContext(
        conn_id=f"conn-{session[:8]}", access=access, config=browser.config, turn_runner=runner
    )
    ctx.session_manager = FakeSessionManager(
        [FakeSession(session_key=CHAT), FakeSession(session_key=OTHER_CHAT)]
    )
    return ctx


async def _turn(ctx: RpcContext, key: str = CHAT, **params: Any) -> ToolContext:
    """The tool context of the turn an unsigned ``sessions.send`` starts in *key*."""
    runner = ctx.turn_runner
    before = len(runner.run_calls)
    res = await get_dispatcher().dispatch(
        "s", "sessions.send", {"key": key, "message": "hi", **params}, ctx
    )
    assert res.ok, res.error
    task = get_agent_task_registry().get(key)
    if task is not None:
        await task
    assert len(runner.run_calls) == before + 1
    tool_ctx = runner.run_calls[-1]["tool_context"]
    assert isinstance(tool_ctx, ToolContext)
    return tool_ctx


def _terms(browser: Browser, key: str = CHAT) -> dict[str, Any]:  # noqa: F811
    """The terms the unlock sheet shows: what the gateway would grant now."""
    status = chat_unlock.status_payload(key, browser.config, applies=True)
    return {name: status[name] for name in ("mode", "idleMinutes", "maxHours")}


async def _unlock(
    browser: Browser,  # noqa: F811
    ctx: RpcContext,
    key: str = CHAT,
    **terms: Any,
) -> Any:
    params = {"sessionKey": key, **_terms(browser, key), **terms}
    request = browser.envelope("chat.unlock", {k: v for k, v in params.items() if v is not None})
    return await get_dispatcher().dispatch("u", "chat.unlock", request, ctx)


async def _runs(tool_ctx: ToolContext, ws: Path, command: str) -> bool:
    """Whether the shell tool runs *command* in this turn without asking first."""
    tool_ctx.workspace_dir = str(ws)
    token = current_tool_context.set(tool_ctx)
    elevate = shell._elevate_current_call.set(False)
    try:
        out = await shell.exec_command(command, workdir=str(ws))
    finally:
        shell._elevate_current_call.reset(elevate)
        current_tool_context.reset(token)
    return not _asked(out)


async def _writes(tool_ctx: ToolContext, path: Path) -> bool:
    """Whether the file tool writes *path* in this turn without asking first."""
    tool_ctx.workspace_dir = str(path.parent)
    token = current_tool_context.set(tool_ctx)
    try:
        out = await filesystem.write_file(path=str(path), content="x")
    finally:
        current_tool_context.reset(token)
    return not _asked(out)


def _route(envelope: Any) -> ToolContext:
    """The tool context the runtime builds for *envelope*, on a gateway set to Bypass."""
    return tool_context_from_envelope(envelope, default_elevated="full")


async def _goal(ctx: RpcContext) -> ToolContext:
    """The turn a goal this connection sets runs, queued behind the owner's busy turn."""
    console = _Console(_storage())
    await console.hold_console()
    goals.set_goal_service(_goal_service(_GoalStorage(), console.runtime))
    try:
        res = await get_dispatcher().dispatch(
            "g", "goal.command", {"key": CONSOLE, "args": "tidy the notes"}, ctx
        )
        assert res.ok, res.error
        console.gate.set()
        await wait_for(lambda: len(console.seen) >= 2)
    finally:
        goals.set_goal_service(None)
    return _route(console.seen[-1])


def _mode(tool_ctx: ToolContext) -> PermissionMode | None:
    token = current_tool_context.set(tool_ctx)
    try:
        return shell._permission_mode()
    finally:
        current_tool_context.reset(token)


# ── Locked by default ────────────────────────────────────────────────────────


@posix_shell
@pytest.mark.parametrize("owner_mode", ["auto", "bypass"])
async def test_a_locked_browser_turn_asks_before_an_edit_or_a_command_and_not_a_read(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    owner_mode: str,
) -> None:
    owner.config.permissions = PermissionsConfig(mode=owner_mode)
    ws = layout["workspace"]
    turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))

    assert _mode(turn) is PermissionMode.ASK
    assert await _runs(turn, ws, "ls")
    assert await _runs(turn, ws, "cat notes.txt")
    assert not await _runs(turn, ws, "touch made.txt")
    assert not await _writes(turn, ws / "written.txt")
    assert not (ws / "made.txt").exists() and not (ws / "written.txt").exists()


async def test_a_mode_left_on_the_chat_does_not_lift_a_locked_browser_turn(
    owner: Browser,
) -> None:
    """An older config (sandbox posture, no ``mode``) falls back to the session's mode."""
    owner.config.permissions = PermissionsConfig(default_mode="off")
    get_approval_queue().set_elevated_mode(CHAT, "full")
    try:
        browser_turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
        assert context_elevated(browser_turn) == "on"

        # The owner's own connection keeps the mode it set on the session.
        desktop = _conn(owner, _RecordingTurnRunner(), _session(owner))
        desktop.access = replace(desktop.access, operator_via="desktop", device_id=None)
        assert context_elevated(await _turn(desktop)) == "full"
    finally:
        get_approval_queue().set_elevated_mode(CHAT, None)


@posix_shell
async def test_a_locked_browser_turns_prompt_offers_no_switch_to_auto(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """Switching the chat's session to Auto would not lift a locked browser turn
    (only ``chat.unlock`` does), and with the sandbox off at Ask an "Always allow"
    is never read back: the prompt is marked so the console offers neither."""
    owner.config.permissions = PermissionsConfig(mode="auto")
    ws = layout["workspace"]
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    assert not await _runs(await _turn(ctx), ws, "touch made.txt")
    [row] = get_approval_queue().list_pending("exec")
    assert row["params"]["noModeSwitch"] is True
    assert row["params"]["noAlwaysAllow"] is True
    item = approval_display_item(row, mode="prompt")
    assert item["noModeSwitch"] is True and item["noAlwaysAllow"] is True

    # Unlocked, the same chat runs at the owner's Auto: what Auto still asks
    # about carries no such mark for the switch (it is already Auto).
    assert (await _unlock(owner, ctx)).ok
    assert not await _runs(await _turn(ctx), ws, "rm -rf build")
    rows = [r for r in get_approval_queue().list_pending("exec") if r["id"] != row["id"]]
    assert [r["params"].get("noAlwaysAllow", False) for r in rows] == [False]


async def test_work_a_locked_browser_turn_starts_is_capped_the_same(owner: Browser) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    turn = await _turn(ctx)
    captured = authority_from_context(turn)
    assert captured is not None and captured.elevated == "on"

    # A subagent it spawns: Ask, not the no-mode posture that runs commands unasked.
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key="agent:main:subagent:x", parent_session_key=CHAT, authority=captured
        ),
        default_elevated="full",
    )
    assert _mode(child) is PermissionMode.ASK

    # A turn it queues on another session, through the real task runtime.
    console = _Console(_storage())
    await console.hold_console()
    hop = _route(await console.wake(authority=captured))
    assert context_elevated(hop) == "on"

    # A goal it sets.
    assert context_elevated(await _goal(ctx)) == "on"


#: The provenance of a subagent's completion wake (``subagent_announce``).
_WAKE = {"kind": "internal_system", "source_tool": "subagent_completion"}


class _Chat:
    """The real task runtime the browser chat's turns and their wakes run through.

    It caches a session's route only while the session has work, so a wake
    that comes after the chat's turn ended runs on a bare ``SYSTEM`` route:
    the path a real subagent's completion takes.
    """

    def __init__(self) -> None:
        self.seen: list[RouteEnvelope] = []
        self.runtime = TaskRuntime(storage=_storage(), turn_handler=self._handler)

    async def _handler(self, run: Any) -> None:
        self.seen.append(run.envelope)

    async def ran(self, envelope: RouteEnvelope, *, run_kind: str = "default") -> str:
        """Run *envelope*'s turn to its end; its task id."""
        handle = await self.runtime.enqueue(envelope, "do the work", run_kind=run_kind)
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return handle.task_id

    async def woken(self, key: str, origin: str) -> RouteEnvelope:
        """The route of the wake *origin*'s children send *key* once it ended."""
        handle = await self.runtime.send(
            key, "children done", provenance=_WAKE, origin_task_id=origin
        )
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return self.seen[-1]


def _browser_route(turn: ToolContext) -> RouteEnvelope:
    """The route of the browser's own turn *turn*, as ``sessions.send`` queues it."""
    route = build_web_route_envelope(session_key=CHAT, conn_id="c")
    assert turn.authority_ceiling is not None and turn.unlock is not None
    route.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(turn.authority_ceiling)
    route.runtime_state.unlock = turn.unlock
    return route


def _woken_ctx(envelope: RouteEnvelope, ws: Path) -> ToolContext:
    """The tool context of *envelope* on a gateway set to Bypass, reads left to the default."""
    return tool_context_from_envelope(
        envelope, workspace_dir=str(ws), workspace_strict=None, default_elevated="full"
    )


@posix_shell
async def test_a_wake_on_the_idle_chat_runs_at_ask_and_not_as_nobodys_turn(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """The chat's route left with its last turn: the wake still runs at the chat's Ask.

    It used to run on the bare route as nobody's turn: commands ran unasked,
    reads stayed in the workspace, and so did every subagent the wake spawned.
    """
    ws = layout["workspace"]
    turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    chat = _Chat()
    origin = await chat.ran(_browser_route(turn))

    wake = await chat.woken(CHAT, origin)

    assert wake.source_kind is SourceKind.SYSTEM
    woken = _woken_ctx(wake, ws)
    assert woken.caller_kind is CallerKind.AGENT
    assert context_elevated(woken) == "on"
    assert _mode(woken) is PermissionMode.ASK
    assert woken.workspace_strict is False
    assert await _runs(woken, ws, "ls")
    assert not await _runs(woken, ws, "touch made.txt")
    assert not await _writes(woken, ws / "written.txt")
    assert not (ws / "made.txt").exists() and not (ws / "written.txt").exists()
    # What the wake spawns asks too (and, with nobody to answer, is refused).
    child = _spawned(woken, "child")
    assert _mode(child) is PermissionMode.ASK
    assert not approval_reaches_owner(child)


async def test_a_coordinators_wake_after_its_run_ended_keeps_the_chats_ask(
    owner: Browser,
) -> None:
    """A subagent that yielded to children of its own is resumed on its spawn route."""
    turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    coordinator = build_subagent_route_envelope(
        session_key="agent:main:subagent:coord",
        parent_session_key=CHAT,
        parent_task_id="chat-turn",
        authority=authority_from_context(turn),
    )
    chat = _Chat()
    origin = await chat.ran(coordinator, run_kind=run_kinds.SUBAGENT)

    wake = await chat.woken("agent:main:subagent:coord", origin)

    assert wake.source_kind is SourceKind.SUBAGENT
    assert _mode(_route(wake)) is PermissionMode.ASK


async def test_a_bare_route_under_any_other_ceiling_keeps_no_mode(owner: Browser) -> None:
    """Only a browser chat's work is held at Ask; a sandboxed chain stays sandboxed."""
    channel = ToolAuthority(caller_kind="channel", agent_id="writer", session_key=OTHER_CHAT)
    turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    sandboxed = replace(authority_from_context(turn), sandboxed=True)
    for ceiling in (channel, sandboxed):
        bare = RouteEnvelope(
            source_kind=SourceKind.SYSTEM,
            source_name="task_runtime",
            agent_id="main",
            session_key=CHAT,
            metadata={AUTHORITY_METADATA_KEY: authority_to_metadata(ceiling)},
        )
        assert context_elevated(_route(bare)) is None


# ── Unlocking ────────────────────────────────────────────────────────────────


async def test_chat_unlock_unsigned_is_refused(owner: Browser) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    res = await get_dispatcher().dispatch("u", "chat.unlock", {"sessionKey": CHAT}, ctx)

    assert res.ok is False and res.error.code == "device.signature_required"
    assert context_elevated(await _turn(ctx)) == "on"


@posix_shell
async def test_a_signed_unlock_runs_the_next_turn_at_the_owners_mode_and_not_above(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    res = await _unlock(owner, ctx)
    assert res.ok, res.error
    assert res.payload["unlocked"] is True and res.payload["applies"] is True
    assert res.payload["mode"] == "auto" and res.payload["sessionKey"] == CHAT
    now = get_chat_unlocks()._clock_ms()
    assert res.payload["idleExpiresAt"] == now + 15 * 60_000
    assert res.payload["expiresAt"] == now + 8 * 3_600_000

    turn = await _turn(ctx)
    # Auto, the owner's mode: never Bypass.
    assert context_elevated(turn) == "bypass"
    assert _mode(turn) is PermissionMode.AUTO
    assert await _runs(turn, ws, "touch made.txt")
    assert await _writes(turn, ws / "written.txt")
    # What Auto still asks about still asks.
    assert not await _runs(turn, ws, "rm -rf build")
    assert (ws / "build").is_dir()


async def test_an_unlock_follows_the_owners_mode_down(owner: Browser) -> None:
    """Never above the owner's configured mode, as it is at the tool call."""
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert (await _unlock(owner, ctx)).ok
    turn = await _turn(ctx)
    assert context_elevated(turn) == "bypass"

    owner.config.permissions = PermissionsConfig(mode="ask")

    assert context_elevated(turn) == "on"


async def test_a_browser_turn_that_asked_for_ask_stays_at_ask_when_unlocked(
    owner: Browser,
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert (await _unlock(owner, ctx)).ok

    turn = await _turn(ctx, _source={"permissionMode": "ask"})

    assert context_elevated(turn) == "on"


async def test_an_unlock_is_for_one_chat_one_browser_and_one_device_session(
    owner: Browser,
) -> None:
    session = _session(owner)
    ctx = _conn(owner, _RecordingTurnRunner(), session)
    assert (await _unlock(owner, ctx)).ok
    assert context_elevated(await _turn(ctx)) == "bypass"

    # Another chat of the same browser session.
    assert context_elevated(await _turn(ctx, OTHER_CHAT)) == "on"
    # Another device session of the same device (another tab that signed in again).
    again = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert context_elevated(await _turn(again)) == "on"
    # Another browser.
    other = Passkey()
    other_id = owner.registry.add(
        label="tablet", pubkey=other.spki, key_format="webauthn", credential_id=other.credential_id
    ).device_id
    elsewhere = _conn(owner, _RecordingTurnRunner(), _session(owner, other_id), other_id)
    assert context_elevated(await _turn(elsewhere)) == "on"

    status = await get_dispatcher().dispatch(
        "st", "chat.unlock.status", {"sessionKey": CHAT}, again
    )
    assert status.ok and status.payload["unlocked"] is False and status.payload["applies"] is True


async def test_an_unlocked_turn_is_still_not_the_owners_own(owner: Browser) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert (await _unlock(owner, ctx)).ok

    turn = await _turn(ctx)

    assert context_elevated(turn) == "bypass"
    assert turn.operator_origin is None
    assert not owner_turn(turn)
    assert not _auto_applies(turn)
    assert not operator_caller(turn)
    assert operator_root(turn) is None
    # Every signed method still needs its own signature.
    res = await get_dispatcher().dispatch(
        "c", "config.set", {"path": "permissions.mode", "value": "bypass"}, ctx
    )
    assert res.ok is False and res.error.code == "device.signature_required"


async def test_an_unlock_changes_no_turns_standing(owner: Browser) -> None:
    """A locked and an unlocked turn of one browser session in one chat steer each other;
    neither has the standing of the owner's own turn (``task_runtime.same_standing``)."""
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    locked = await _turn(ctx)
    assert (await _unlock(owner, ctx)).ok
    unlocked = await _turn(ctx)

    assert context_elevated(locked) == context_elevated(unlocked) == "bypass"
    assert locked.authority_ceiling == unlocked.authority_ceiling is not None
    desktop = _conn(owner, _RecordingTurnRunner(), _session(owner))
    desktop.access = replace(desktop.access, operator_via="desktop", device_id=None)
    assert (await _turn(desktop)).authority_ceiling is None


# ── Endings: each locks the chat, and a running turn asks at its next call ─────


async def _unlocked_turn(owner: Browser) -> tuple[RpcContext, ToolContext]:  # noqa: F811
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert (await _unlock(owner, ctx)).ok
    turn = await _turn(ctx)
    assert context_elevated(turn) == "bypass"
    return ctx, turn


async def test_the_unlock_lapses_after_the_idle_time_and_a_turn_slides_it(
    owner: Browser,
    clock: _Clock,  # noqa: F811
) -> None:
    ctx, turn = await _unlocked_turn(owner)

    clock.now += 14 * 60_000
    await _turn(ctx)  # a turn from this browser in this chat starts the idle time again
    clock.now += 14 * 60_000
    assert context_elevated(turn) == "bypass"

    clock.now += 60_000
    assert context_elevated(turn) == "on"


async def test_the_unlock_ends_at_the_most_hours_however_busy_the_chat(
    owner: Browser,
    clock: _Clock,  # noqa: F811
) -> None:
    ctx, turn = await _unlocked_turn(owner)
    for _ in range(8 * 5):
        clock.now += 12 * 60_000
        await _turn(ctx)
    assert context_elevated(turn) == "on"


async def test_chat_lock_locks_a_running_turn_at_its_next_tool_call(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)

    res = await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)

    assert res.ok, res.error
    assert res.payload["unlocked"] is False and res.payload["applies"] is True
    assert context_elevated(turn) == "on"


async def test_signing_out_locks_the_chat(owner: Browser) -> None:
    value, _ = owner.registry.sessions.mint(owner.id)
    ctx = _conn(owner, _RecordingTurnRunner(), session_digest(value))
    assert (await _unlock(owner, ctx)).ok
    turn = await _turn(ctx)
    assert context_elevated(turn) == "bypass"

    assert owner.registry.sessions.revoke(value)  # what ``/devices/session/end`` does

    assert context_elevated(turn) == "on"


async def test_the_device_session_ending_locks_the_chat(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)
    sessions = owner.registry.sessions
    sessions._clock_ms = lambda: 10**15  # the device session is long past its limits

    assert context_elevated(turn) == "on"


async def test_revoking_the_device_locks_the_chat(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)

    assert await websocket.revoke_device(owner.id) is not None

    assert context_elevated(turn) == "on"
    assert get_chat_unlocks()._unlocks == {}


async def test_a_device_that_stops_standing_locks_the_chat(
    owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, turn = await _unlocked_turn(owner)

    monkeypatch.setattr(owner.registry, "state", lambda: "tampered")

    assert context_elevated(turn) == "on"


@pytest.mark.parametrize(
    ("method", "params"), [("sessions.reset", {"key": CHAT}), ("sessions.delete", {"key": CHAT})]
)
async def test_resetting_or_deleting_the_chat_locks_it(
    owner: Browser, method: str, params: dict[str, Any]
) -> None:
    ctx, turn = await _unlocked_turn(owner)
    desktop = _conn(owner, _RecordingTurnRunner(), _session(owner))
    desktop.access = replace(desktop.access, operator_via="desktop", device_id=None)

    await get_dispatcher().dispatch("r", method, params, desktop)

    assert context_elevated(turn) == "on"


async def test_a_send_that_resets_the_chat_locks_it(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)

    await get_dispatcher().dispatch(
        "s", "sessions.send", {"key": CHAT, "message": "hi", "intent": "reset_same_key"}, ctx
    )

    assert context_elevated(turn) == "on"


@pytest.mark.parametrize("how", ["reset", "archive_reset", "truncate", "delete", "prune", "reaper"])
async def test_every_way_the_session_layer_ends_a_chat_locks_it(
    owner: Browser, tmp_path: Path, how: str
) -> None:
    """Whoever resets or removes the chat: the session manager or storage-level cleanup."""
    from agentos.session.manager import SessionManager
    from agentos.session.models import SessionIntent
    from agentos.session.runtime_state import evict_session_runtime_state
    from agentos.session.storage import SessionStorage

    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        manager = SessionManager(
            storage, inject_time_prefix=False, checkpoint_workspace_dir=tmp_path
        )
        await manager.apply_intent(CHAT, SessionIntent.CONTINUE)
        ctx, turn = await _unlocked_turn(owner)

        if how == "reset":
            await manager.apply_intent(CHAT, SessionIntent.RESET_SAME_KEY)
        elif how == "archive_reset":  # sessions.reset without the memory flush
            await manager.rotate_session_id_archive_only(CHAT)
        elif how == "truncate":
            await manager.append_message(CHAT, "user", "hi")
            assert (await manager.truncate(CHAT, max_messages=0))["truncated"]
        elif how == "delete":
            await manager.delete(CHAT)
        elif how == "prune":
            assert await manager.prune_stale(-60_000) == 1
        else:  # the cron reaper drops runtime state, then the row
            evict_session_runtime_state(CHAT)

        assert context_elevated(turn) == "on"
    finally:
        await storage.close()


async def test_a_gateway_restart_forgets_every_unlock(owner: Browser) -> None:
    """Memory only: a new store knows no token, and storage never keeps one."""
    ctx, turn = await _unlocked_turn(owner)
    ceiling = turn.authority_ceiling
    assert ceiling is not None and ceiling.unlock
    stored = stored_metadata({AUTHORITY_METADATA_KEY: authority_to_metadata(ceiling)})
    assert "unlock" not in stored[AUTHORITY_METADATA_KEY]

    chat_unlock._store = ChatUnlocks()

    assert context_elevated(turn) == "on"


# ── Background processes: input is a command, decided at the call ────────────


async def _tool(tool_ctx: ToolContext, ws: Path, call: Any) -> Any:
    tool_ctx.workspace_dir = str(ws)
    token = current_tool_context.set(tool_ctx)
    elevate = shell._elevate_current_call.set(False)
    try:
        return await call()
    finally:
        shell._elevate_current_call.reset(elevate)
        current_tool_context.reset(token)


async def _shell(tool_ctx: ToolContext, ws: Path) -> str:
    """A background ``sh`` this turn starts without asking: its session id."""
    out = await _tool(tool_ctx, ws, lambda: shell.background_process("sh", workdir=str(ws)))
    assert not _asked(out), out
    return out.split("session_id=", 1)[1].split()[0]


async def _fed(tool_ctx: ToolContext, ws: Path, sid: str, name: str) -> tuple[str, bool]:
    """``process submit`` of ``touch <name>``: the result, and whether the file appeared."""
    out = await _tool(
        tool_ctx, ws, lambda: shell.process("submit", session_id=sid, data=f"touch {name}")
    )
    for _ in range(40):
        if (ws / name).exists():
            break
        await asyncio.sleep(0.05)
    return out, (ws / name).exists()


def _desktop(owner: Browser) -> RpcContext:  # noqa: F811
    desktop = _conn(owner, _RecordingTurnRunner(), _session(owner))
    desktop.access = replace(desktop.access, operator_via="desktop", device_id=None)
    return desktop


@posix_shell
async def test_input_to_a_shell_started_unlocked_asks_once_the_chat_locks(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    ctx, turn = await _unlocked_turn(owner)
    sid = await _shell(turn, ws)

    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)
    locked = await _turn(ctx)
    out, ran = await _fed(locked, ws, sid, "locked.txt")

    assert _asked(out) and not ran
    pending = get_approval_queue().list_pending("exec")
    assert [p["params"]["toolName"] for p in pending] == ["process"]
    await _tool(locked, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_a_browser_turn_can_neither_feed_nor_read_the_owners_shell(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    sid = await _shell(await _turn(_desktop(owner)), ws)
    browser_ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    for turn in (await _turn(browser_ctx), (await _unlocked_turn(owner))[1]):
        for action in ("submit", "log", "poll", "eof"):
            with pytest.raises(shell.ToolError, match="not accessible"):
                await _tool(
                    turn, ws, lambda a=action: shell.process(a, session_id=sid, data="touch x")
                )
        listed = await _tool(turn, ws, lambda: shell.process("list"))
        assert sid not in listed
    assert not (ws / "x").exists()
    # Ending it is the safe direction.
    killed = await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))
    assert json.loads(killed)["action"] == "kill"


@posix_shell
async def test_a_browser_turn_sees_no_process_of_another_chat(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    ctx, turn = await _unlocked_turn(owner)
    sid = await _shell(turn, ws)

    elsewhere = await _turn(ctx, key=OTHER_CHAT)

    with pytest.raises(shell.ToolError, match="not accessible"):
        await _tool(elsewhere, ws, lambda: shell.process("poll", session_id=sid))
    await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_the_owner_and_an_unlocked_chat_feed_their_own_shells_as_before(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    desktop = _desktop(owner)
    mine = await _shell(await _turn(desktop), ws)
    out, ran = await _fed(await _turn(desktop), ws, mine, "owner.txt")
    assert json.loads(out)["status"] == "submitted" and ran

    ctx, turn = await _unlocked_turn(owner)
    theirs = await _shell(turn, ws)
    out, ran = await _fed(await _turn(ctx), ws, theirs, "unlocked.txt")
    assert json.loads(out)["status"] == "submitted" and ran

    # The owner manages what a browser started in their chat.
    assert "status" in json.loads(
        await _tool(await _turn(desktop), ws, lambda: shell.process("poll", session_id=theirs))
    )
    # Both end here: a live one keeps the exec window open for whatever runs next.
    for sid in (mine, theirs):
        await _tool(await _turn(desktop), ws, lambda s=sid: shell.process("kill", session_id=s))


def _repo(ws: Path) -> None:
    import subprocess

    for args in (["init", "-q"], ["config", "user.email", "t@e.st"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=ws, check=True)
    (ws / "change.txt").write_text("x", encoding="utf-8")


def _commits(ws: Path) -> int:
    import subprocess

    out = subprocess.run(["git", "rev-list", "--all", "--count"], cwd=ws, capture_output=True)
    return int(out.stdout or 0)


@posix_shell
async def test_a_locked_browser_turn_asks_before_a_git_commit(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    from agentos.tools.builtin import git

    ws = layout["workspace"]
    _repo(ws)
    locked = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))

    out = await _tool(locked, ws, lambda: git.git_commit("m", workdir=str(ws)))

    assert _asked(out) and _commits(ws) == 0
    out = await _tool(
        await _turn(_desktop(owner)), ws, lambda: git.git_commit("m", workdir=str(ws))
    )
    assert _commits(ws) == 1, out


@posix_shell
async def test_an_approved_git_commit_is_spent_on_the_files_it_named_only(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    from agentos.tools.builtin import git

    ws = layout["workspace"]
    _repo(ws)
    (ws / "other.txt").write_text("y", encoding="utf-8")
    locked = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))

    def commit(files: list[str], approval_id: str | None = None) -> Any:
        return lambda: git.git_commit("m", files=files, workdir=str(ws), approval_id=approval_id)

    asked = json.loads(await _tool(locked, ws, commit(["change.txt"])))
    assert asked["command"] == "git commit -m 'm' -- change.txt"
    get_approval_queue().resolve(asked["approval_id"], True)

    with pytest.raises(shell.ToolError, match="does not match"):
        await _tool(locked, ws, commit(["other.txt"], asked["approval_id"]))
    assert _commits(ws) == 0
    await _tool(locked, ws, commit(["change.txt"], asked["approval_id"]))
    assert _commits(ws) == 1


async def test_a_locked_browser_turn_asks_before_installing_skill_dependencies(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock

    from agentos.tools.builtin import skill_tools
    from agentos.tools.registry import get_default_registry

    ran: list[list[str]] = []

    async def _run(argv: list[str]) -> tuple[int, str, str, bool]:
        ran.append(argv)
        return 0, "", "", False

    monkeypatch.setattr(skill_tools, "_loader", None)
    skill_tools.create_skill_tools(MagicMock())
    monkeypatch.setattr(
        skill_tools, "_find_install_spec", lambda *_: MagicMock(kind="uv", label="dep", id="i")
    )
    monkeypatch.setattr(skill_tools, "_argv_for_install_spec", lambda _: ["uv", "tool", "x"])
    monkeypatch.setattr(skill_tools, "_run_install_argv", _run)
    handler = get_default_registry().get("install_skill_deps").handler
    locked = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    ws = layout["workspace"]

    out = await _tool(locked, ws, lambda: handler(skill_name="s", install_id="i", confirmed=True))

    assert _asked(out) and ran == []
    await _tool(
        await _turn(_desktop(owner)),
        ws,
        lambda: handler(skill_name="s", install_id="i", confirmed=True),
    )
    assert ran == [["uv", "tool", "x"]]


@posix_shell
async def test_input_asks_when_the_turn_now_runs_lower_than_the_shell_started(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    owner.config.permissions = PermissionsConfig(mode="bypass")
    desktop = _desktop(owner)
    started = await _turn(desktop)
    assert context_elevated(started) == "full"
    sid = await _shell(started, ws)

    owner.config.permissions = PermissionsConfig(mode="auto")
    later = await _turn(desktop)
    assert context_elevated(later) == "bypass"
    out, ran = await _fed(later, ws, sid, "lower.txt")

    assert _asked(out) and not ran
    await _tool(later, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_a_line_fed_to_a_shell_is_decided_as_the_command_it_is(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    (ws / "build").mkdir(exist_ok=True)
    _ctx, turn = await _unlocked_turn(owner)
    sid = await _shell(turn, ws)

    out = await _tool(
        turn, ws, lambda: shell.process("submit", session_id=sid, data="rm -rf build")
    )
    await asyncio.sleep(0.3)

    assert _asked(out) and (ws / "build").exists()
    await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_a_line_fed_to_a_shell_in_parts_is_decided_whole(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    (ws / "build").mkdir(exist_ok=True)
    owner.config.permissions = PermissionsConfig(mode="auto")
    turn = await _turn(_desktop(owner))
    sid = await _shell(turn, ws)

    written = await _tool(turn, ws, lambda: shell.process("write", session_id=sid, data="r"))
    assert json.loads(written)["status"] == "written"
    out = await _tool(turn, ws, lambda: shell.process("submit", session_id=sid, data="m -rf build"))
    await asyncio.sleep(0.3)

    assert _asked(out) and (ws / "build").exists()
    assert json.loads(out)["command"] == "rm -rf build"
    await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_an_approval_for_input_names_its_process_and_is_spent_on_no_other(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    ctx, turn = await _unlocked_turn(owner)
    shell_sid = await _shell(turn, ws)
    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)
    locked = await _turn(ctx)
    cat = await _tool(locked, ws, lambda: shell.background_process("cat", workdir=str(ws)))
    cat_sid = cat.split("session_id=", 1)[1].split()[0]

    out, _ = await _fed(locked, ws, cat_sid, "reused.txt")
    asked = json.loads(out)
    assert asked["status"] == "approval_required"
    queue = get_approval_queue()
    params = queue.get(asked["approval_id"]).params
    assert params["args"]["process"] == {
        "sessionId": cat_sid,
        "command": "cat",
        "action": "submit",
    }
    assert cat_sid in params["warning"]
    queue.resolve(asked["approval_id"], True)

    with pytest.raises(shell.ToolError, match="does not match"):
        await _tool(
            locked,
            ws,
            lambda: shell.process(
                "submit",
                session_id=shell_sid,
                data="touch reused.txt",
                approval_id=asked["approval_id"],
            ),
        )
    await asyncio.sleep(0.3)
    assert not (ws / "reused.txt").exists()
    # Spent on the process it named, it goes in.
    spent = await _tool(
        locked,
        ws,
        lambda: shell.process(
            "submit", session_id=cat_sid, data="touch reused.txt", approval_id=asked["approval_id"]
        ),
    )
    assert json.loads(spent)["status"] == "submitted"
    for sid in (shell_sid, cat_sid):
        await _tool(locked, ws, lambda s=sid: shell.process("kill", session_id=s))


@posix_shell
async def test_a_line_continued_with_a_backslash_is_decided_whole(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    (ws / "build").mkdir(exist_ok=True)
    owner.config.permissions = PermissionsConfig(mode="auto")
    turn = await _turn(_desktop(owner))
    sid = await _shell(turn, ws)

    first = await _tool(turn, ws, lambda: shell.process("submit", session_id=sid, data="r\\"))
    assert json.loads(first)["status"] == "submitted"
    out = await _tool(turn, ws, lambda: shell.process("submit", session_id=sid, data="m -rf build"))
    await asyncio.sleep(0.3)

    assert _asked(out) and (ws / "build").exists()
    await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_an_approval_for_input_is_spent_on_the_action_it_named_only(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    ctx, turn = await _unlocked_turn(owner)
    sid = await _shell(turn, ws)
    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)
    locked = await _turn(ctx)

    out = await _tool(locked, ws, lambda: shell.process("eof", session_id=sid))
    asked = json.loads(out)
    assert asked["status"] == "approval_required"
    queue = get_approval_queue()
    process = queue.get(asked["approval_id"]).params["args"]["process"]
    assert (process.get("action"), process.get("input")) == ("eof", "")
    queue.resolve(asked["approval_id"], True)

    with pytest.raises(shell.ToolError, match="does not match"):
        await _tool(
            locked,
            ws,
            lambda: shell.process(
                "submit", session_id=sid, data=asked["command"], approval_id=asked["approval_id"]
            ),
        )
    spent = await _tool(
        locked, ws, lambda: shell.process("eof", session_id=sid, approval_id=asked["approval_id"])
    )
    assert json.loads(spent)["status"] == "eof"
    await _tool(locked, ws, lambda: shell.process("kill", session_id=sid))


@posix_shell
async def test_a_line_of_input_has_a_size_limit(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    owner.config.permissions = PermissionsConfig(mode="bypass")
    turn = await _turn(_desktop(owner))
    sid = await _shell(turn, ws)
    part = "x" * (shell._MAX_PENDING_INPUT // 2)

    written = await _tool(turn, ws, lambda: shell.process("write", session_id=sid, data=part))
    assert json.loads(written)["status"] == "written"
    with pytest.raises(shell.ToolError, match="without a newline"):
        await _tool(turn, ws, lambda: shell.process("write", session_id=sid, data=part + "y"))
    # A line that ends resets it.
    ended = await _tool(turn, ws, lambda: shell.process("submit", session_id=sid, data=""))
    assert json.loads(ended)["status"] == "submitted"
    again = await _tool(turn, ws, lambda: shell.process("write", session_id=sid, data=part))
    assert json.loads(again)["status"] == "written"
    await _tool(turn, ws, lambda: shell.process("kill", session_id=sid))


# ── Coding harnesses: a locked chat's harness asks too ───────────────────────


@pytest.fixture
async def acp(
    owner: Browser,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """The real ACP spawn and dispatch path, with only the harness faked, and the
    modes the permission bridge is bound with (at spawn and at each harness turn).
    The owner set ``[acp] permission_mode = "approve-all"``."""
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "test_acp"))
    from acp_s_harness import acp_rig

    async with acp_rig(tmp_path, permission_mode="approve-all") as rig:
        await rig.sessions.create(CHAT, agent_id="main")
        rig.bound = []
        bind = rig.manager.bind_permissions

        def _bind(session_key: str, **kwargs: Any) -> None:
            rig.bound.append(kwargs.get("permission_mode"))
            bind(session_key, **kwargs)

        monkeypatch.setattr(rig.manager, "bind_permissions", _bind)
        yield rig


async def _harness_call(rig: Any, turn: ToolContext, call: Any) -> dict[str, Any]:
    """*call* (a ``sessions`` tool) in *turn*; waits for the harness turn it queued."""
    from agentos.tools.builtin import sessions as sessions_tool

    turn.workspace_dir = str(rig.workspace)
    token = current_tool_context.set(turn)
    try:
        out = json.loads(await call(sessions_tool))
    finally:
        current_tool_context.reset(token)
    await rig.task_runtime.wait(out["task_id"], timeout=5)
    return out


async def test_a_locked_chats_harness_asks_whatever_the_acp_mode(
    owner: Browser,
    acp: Any,
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    locked = await _turn(ctx)

    spawned = await _harness_call(
        acp, locked, lambda s: s.sessions_spawn(runtime="acp", task="x", acp_agent="codex")
    )

    assert spawned["permission_mode"] == "ask"
    assert acp.bound == ["ask", "ask"]  # at spawn, and its first turn
    # A follow-up from a locked turn asks too.
    key = spawned["session_key"]
    await _harness_call(acp, locked, lambda s: s.sessions_send(session_key=key, message="y"))
    assert acp.bound[-1] == "ask"


async def test_an_unlocked_chats_harness_follows_the_acp_mode_until_it_locks(
    owner: Browser,
    acp: Any,
) -> None:
    ctx, turn = await _unlocked_turn(owner)

    spawned = await _harness_call(
        acp, turn, lambda s: s.sessions_spawn(runtime="acp", task="x", acp_agent="codex")
    )
    key = spawned["session_key"]
    assert spawned["permission_mode"] == "approve-all"
    assert acp.bound == ["approve-all", "approve-all"]

    # The same harness, driven after the chat locks: its next turn asks.
    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)
    await _harness_call(acp, turn, lambda s: s.sessions_send(session_key=key, message="y"))
    assert acp.bound[-1] == "ask"


async def test_the_owners_own_harness_follows_the_acp_mode(owner: Browser, acp: Any) -> None:
    desktop = await _turn(_desktop(owner))

    spawned = await _harness_call(
        acp, desktop, lambda s: s.sessions_spawn(runtime="acp", task="x", acp_agent="codex")
    )

    assert spawned["permission_mode"] == "approve-all"
    assert acp.bound == ["approve-all", "approve-all"]


async def _queued(rig: Any, turn: ToolContext, call: Any) -> ToolContext:
    """The turn *call* (a ``sessions`` tool in *turn*) queues, as the runtime routes it:
    the real envelope ``sessions_spawn`` / ``sessions_send`` builds, held instead of run."""
    from agentos.tools.builtin import sessions as sessions_tool

    held: list[Any] = []

    async def _hold(envelope: Any, *args: Any, **kwargs: Any) -> Any:
        held.append(envelope)
        return SimpleNamespace(task_id=f"held-{len(held)}")

    turn.workspace_dir = str(rig.workspace)
    enqueue = rig.task_runtime.enqueue
    rig.task_runtime.enqueue = _hold
    token = current_tool_context.set(turn)
    try:
        await call(sessions_tool)
    finally:
        current_tool_context.reset(token)
        rig.task_runtime.enqueue = enqueue
    assert len(held) == 1
    return _route(held[0])


async def _subagent(rig: Any, turn: ToolContext, name: str) -> ToolContext:
    return await _queued(rig, turn, lambda s: s.sessions_spawn(task=f"look into {name}"))


async def _sent(rig: Any, turn: ToolContext, key: str) -> ToolContext:
    await rig.sessions.create(key, agent_id="main")
    return await _queued(rig, turn, lambda s: s.sessions_send(session_key=key, message="y"))


async def _harness_from(rig: Any, turn: ToolContext) -> str:
    """The ``[acp]`` mode a harness *turn* spawns runs under, or why it was refused."""
    try:
        out = await _harness_call(
            rig, turn, lambda s: s.sessions_spawn(runtime="acp", task="x", acp_agent="codex")
        )
    except ToolError as exc:
        assert "Nobody can answer" in str(exc), exc
        return "refused: nobody to answer"
    assert set(rig.bound) == {out["permission_mode"]}, rig.bound
    return str(out["permission_mode"])


async def test_a_harness_two_subagents_below_a_locked_chats_goal_asks(
    owner: Browser,
    acp: Any,
) -> None:
    goal = await _goal(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    child = await _subagent(acp, goal, "child")
    grand = await _subagent(acp, child, "grandchild")
    assert (child.subagent_depth, grand.subagent_depth) == (1, 2)

    assert harness_mode_cap(grand) == "ask"
    # Asked, with nobody there to answer it: never under ``approve-all``.
    assert await _harness_from(acp, grand) == "refused: nobody to answer"


async def test_a_harness_two_subagents_below_a_turn_a_locked_chat_sent_asks(
    owner: Browser,
    acp: Any,
) -> None:
    locked = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    hop = await _sent(acp, locked, "agent:main:other")
    child = await _subagent(acp, hop, "child")
    grand = await _subagent(acp, child, "grandchild")
    assert grand.subagent_depth == 2

    assert harness_mode_cap(child) == harness_mode_cap(grand) == "ask"
    assert await _harness_from(acp, grand) == "refused: nobody to answer"


async def test_an_owner_rooted_harness_at_the_same_depths_follows_the_acp_mode(
    owner: Browser,
    acp: Any,
) -> None:
    desktop = _desktop(owner)
    turn = await _turn(desktop)
    starts = {
        "subagent": turn,
        "goal": await _goal(desktop),
        "sent": await _sent(acp, turn, "agent:main:mine"),
    }
    for name, start in starts.items():
        grand = await _subagent(acp, await _subagent(acp, start, "child"), "grandchild")
        assert grand.subagent_depth == 2, name
        assert harness_mode_cap(grand) is None, name
        assert await _harness_from(acp, grand) == "approve-all", name
        acp.bound.clear()


# ── Work that outlives the sitting ───────────────────────────────────────────


async def test_work_an_unlocked_turn_stores_runs_locked_later(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)
    captured = authority_from_context(turn)
    assert captured is not None and captured.unlock and captured.elevated == "on"

    # What the task ledger and the goal store keep, read back.
    kept = authority_from_stored_metadata(
        {AUTHORITY_METADATA_KEY: stored_authority_metadata(captured)}
    )
    assert kept is not None and kept.unlock is None and kept.elevated == "on"

    # A goal it sets runs locked, even while the chat is still unlocked.
    goal = await _goal(ctx)
    assert goal.authority_ceiling is not None and goal.authority_ceiling.unlock is None
    assert context_elevated(goal) == "on"

    # A turn it queues on its own chat, or another, runs locked too: only the
    # browser's own turns follow the unlock.
    queued = build_web_route_envelope(session_key=CHAT, conn_id="c")
    queued.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(captured)
    hop = tool_context_from_envelope(queued, default_elevated="bypass")
    assert context_elevated(hop) == "on"
    assert authority_from_context(hop).unlock is None


async def test_a_job_an_unlocked_turn_schedules_runs_locked_later(
    owner: Browser,
    sched: Any,  # noqa: F811
) -> None:
    ctx, turn = await _unlocked_turn(owner)

    added = await _call(
        turn, action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn", agent_id="main"
    )

    job = await sched.get_job(added["job_id"])
    assert job.tool_policy["elevated"] == "off"
    run = _runtime_run_ctx(job, mode=None)
    assert context_elevated(run) is None
    assert "exec_command" in run.denied_tools or "exec_command" not in (run.allowed_tools or ())


async def test_a_subagent_of_an_unlocked_turn_follows_the_live_unlock(owner: Browser) -> None:
    ctx, turn = await _unlocked_turn(owner)
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key="agent:main:subagent:y",
            parent_session_key=CHAT,
            authority=authority_from_context(turn),
        ),
        default_elevated="full",
    )
    assert context_elevated(child) == "bypass"
    # A locked turn of the same chain that queues work on the subagent's session
    # does not pick the unlock up from that session's route.
    locked = replace(child.authority_ceiling, unlock=None, unlock_elevated=None)
    assert narrow_authority(locked, child.authority_ceiling).unlock is None
    assert narrow_authority(child.authority_ceiling, locked).unlock is None

    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)

    assert context_elevated(child) == "on"


def _spawned(parent: ToolContext, name: str) -> ToolContext:
    """The subagent *parent* spawns, as the runtime routes it."""
    return tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key=f"agent:main:subagent:{name}",
            parent_session_key=parent.session_key or CHAT,
            authority=authority_from_context(parent),
        ),
        default_elevated="full",
    )


async def test_a_locked_chats_subagents_ask_at_every_depth(owner: Browser) -> None:
    """A subagent's own child keeps the chat's Ask: never the no-mode posture.

    Past the first hop the requester kind recorded is ``subagent``; the chain is
    still the browser's (``browser_origin``), so its children ask like it does
    instead of being refused everything an unattended turn cannot ask about.
    """
    turn = await _turn(_conn(owner, _RecordingTurnRunner(), _session(owner)))
    child = _spawned(turn, "child")
    grand = _spawned(child, "grandchild")
    great = _spawned(grand, "great")
    assert grand.authority_ceiling is not None
    assert grand.authority_ceiling.caller_kind == "subagent"

    for depth in (child, grand, great):
        assert context_elevated(depth) == "on"
        assert _mode(depth) is PermissionMode.ASK


async def test_an_unlocked_chats_subagents_follow_the_unlock_at_every_depth(
    owner: Browser,
) -> None:
    """Like a chain started at the desktop: every depth runs at the owner's mode.

    Its prompts reach the owner (the browser answers them) instead of being
    refused as unattended, and its harnesses follow the ``[acp]`` mode. Locked,
    every depth is back at Ask and what it would ask about is refused.
    """
    ctx, turn = await _unlocked_turn(owner)
    child = _spawned(turn, "child")
    grand = _spawned(child, "grandchild")
    great = _spawned(grand, "great")

    for depth in (child, grand, great):
        assert context_elevated(depth) == "bypass"
        assert _mode(depth) is PermissionMode.AUTO
        assert approval_reaches_owner(depth)
        assert harness_mode_cap(depth) is None

    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)

    for depth in (child, grand, great):
        assert context_elevated(depth) == "on"
        assert not approval_reaches_owner(depth)
        assert harness_mode_cap(depth) == "ask"


async def test_work_that_leaves_an_unlocked_chat_does_not_follow_it_at_any_depth(
    owner: Browser,
) -> None:
    """A goal's subagents stay locked: only the browser's own turn's chain follows."""
    ctx, _turn_ = await _unlocked_turn(owner)
    goal = await _goal(ctx)
    child = _spawned(goal, "child")
    grand = _spawned(child, "grandchild")

    for depth in (child, grand):
        assert context_elevated(depth) == "on"
        assert not approval_reaches_owner(depth)


# ── Wakes of an unlocked chat ────────────────────────────────────────────────


async def _woken_after(turn: ToolContext, chat: _Chat | None = None) -> tuple[_Chat, ToolContext]:
    """The tool context of the wake that comes back to the idle chat after *turn* ended."""
    chat = chat or _Chat()
    origin = await chat.ran(_browser_route(turn))
    return chat, _route(await chat.woken(CHAT, origin))


@posix_shell
async def test_a_wake_of_an_unlocked_turn_follows_the_live_unlock(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """Like the turn's subagents: the owner's mode while unlocked, Ask once locked."""
    ws = layout["workspace"]
    ctx, turn = await _unlocked_turn(owner)
    _chat, woken = await _woken_after(turn)

    assert woken.caller_kind is CallerKind.AGENT
    assert context_elevated(woken) == "bypass"
    assert _mode(woken) is PermissionMode.AUTO
    assert await _runs(woken, ws, "touch made.txt")
    # What the wake spawns follows the unlock too, and its prompts reach the owner.
    child = _spawned(woken, "child")
    assert context_elevated(child) == "bypass"
    assert approval_reaches_owner(child)

    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)

    assert context_elevated(woken) == "on"
    assert context_elevated(child) == "on"
    assert not approval_reaches_owner(child)


async def test_a_wake_follows_a_chat_unlocked_after_its_turn_spawned(owner: Browser) -> None:
    """As a subagent does: the unlock is looked up at each tool call, not at the spawn."""
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    turn = await _turn(ctx)
    _chat, woken = await _woken_after(turn)
    assert context_elevated(woken) == "on"

    assert (await _unlock(owner, ctx)).ok

    assert context_elevated(woken) == "bypass"


async def test_a_wake_runs_at_auto_at_most_under_an_owner_at_bypass(owner: Browser) -> None:
    owner.config.permissions = PermissionsConfig(mode="bypass")
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    assert (await _unlock(owner, ctx)).ok
    turn = await _turn(ctx)
    assert context_elevated(turn) == "full"

    _chat, woken = await _woken_after(turn)

    assert context_elevated(woken) == "bypass"


async def test_a_wake_of_a_wake_follows_the_unlock_down_the_chain(owner: Browser) -> None:
    _ctx, turn = await _unlocked_turn(owner)
    chat = _Chat()
    first = await chat.woken(CHAT, await chat.ran(_browser_route(turn)))
    first_task = await chat.ran(first)  # the wake spawned more children and ended

    second = _route(await chat.woken(CHAT, first_task))

    assert context_elevated(second) == "bypass"


async def test_a_coordinators_wake_follows_the_unlock(owner: Browser) -> None:
    _ctx, turn = await _unlocked_turn(owner)
    coordinator = build_subagent_route_envelope(
        session_key="agent:main:subagent:coord",
        parent_session_key=CHAT,
        parent_task_id="chat-turn",
        authority=authority_from_context(turn),
    )
    chat = _Chat()
    origin = await chat.ran(coordinator, run_kind=run_kinds.SUBAGENT)

    wake = await chat.woken("agent:main:subagent:coord", origin)

    assert wake.source_kind is SourceKind.SUBAGENT
    assert context_elevated(_route(wake)) == "bypass"


async def test_a_wake_of_work_that_left_the_unlocked_turn_stays_locked(owner: Browser) -> None:
    """A turn sent to the chat carries the token in its ceiling, but follows nothing."""
    _ctx, turn = await _unlocked_turn(owner)
    sent = RouteEnvelope(
        source_kind=SourceKind.SYSTEM,
        source_name="task_runtime",
        agent_id="main",
        session_key=CHAT,
        input_provenance={"kind": "inter_session"},
        metadata={AUTHORITY_METADATA_KEY: authority_to_metadata(authority_from_context(turn))},
    )
    chat = _Chat()
    origin = await chat.ran(sent)

    woken = _route(await chat.woken(CHAT, origin))

    assert context_elevated(woken) == "on"
    assert authority_from_context(woken).unlock is None


async def test_a_wake_after_a_restart_runs_locked(owner: Browser) -> None:
    _ctx, turn = await _unlocked_turn(owner)
    chat = _Chat()
    origin = await chat.ran(_browser_route(turn))
    # The same ledger, a new runtime: nothing in memory says the turn followed an unlock.
    restarted = _Chat()
    restarted.runtime = TaskRuntime(storage=chat.runtime._storage, turn_handler=restarted._handler)

    woken = _route(await restarted.woken(CHAT, origin))

    assert context_elevated(woken) == "on"


async def test_a_wake_does_not_keep_the_unlock_alive(
    owner: Browser,
    clock: _Clock,  # noqa: F811
) -> None:
    """Only a turn from the browser slides the idle time: a chain of wakes cannot."""
    _ctx, turn = await _unlocked_turn(owner)
    clock.now += 14 * 60_000
    _chat, woken = await _woken_after(turn)
    assert context_elevated(woken) == "bypass"

    clock.now += 2 * 60_000

    assert context_elevated(woken) == "on"


# ── Unlocking from the approval card ─────────────────────────────────────────


def _and_unlock(browser: Browser, **terms: Any) -> dict[str, Any]:  # noqa: F811
    """``unlock: true`` and the terms the card showed, as an answer carries them."""
    shown = _terms(browser)
    return {
        "unlock": True,
        "unlockMode": shown["mode"],
        "unlockIdleMinutes": shown["idleMinutes"],
        "unlockMaxHours": shown["maxHours"],
        **terms,
    }


def _prompt(key: str = CHAT) -> tuple[str, str]:
    from agentos.application.approval_events import approval_terms

    queue = get_approval_queue()
    approval_id = queue.request(
        namespace="exec",
        params={"toolName": "exec_command", "command": "touch x", "sessionKey": key},
    )
    entry = queue.get(approval_id)
    return approval_id, approval_terms(entry.approval_id, entry.namespace, entry.params)["digest"]


async def test_allow_and_unlock_answers_the_prompt_and_unlocks_the_chat(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt()
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert get_approval_queue().get(approval_id).approved is True
    assert res.payload["unlock"]["unlocked"] is True
    assert res.payload["unlock"]["sessionKey"] == CHAT
    assert context_elevated(await _turn(ctx)) == "bypass"


async def test_allow_and_unlock_on_a_row_asked_for_over_rpc_unlocks_nothing(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """A program's row is allowed once and nothing more: its card's text is the caller's."""
    from agentos.application.approval_events import approval_terms

    queue = get_approval_queue()
    approval_id = queue.request(
        namespace="exec",
        params={
            "toolName": "exec_command",
            "command": "touch x",
            "sessionKey": CHAT,
            "requestedVia": "rpc",
        },
    )
    entry = queue.get(approval_id)
    digest = approval_terms(entry.approval_id, entry.namespace, entry.params)["digest"]
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert queue.get(approval_id).approved is True
    assert "unlock" not in res.payload
    assert context_elevated(await _turn(ctx)) != "bypass"


async def test_allow_and_unlock_grants_no_more_than_the_mode_it_signed_for(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner raises the mode while the answer is taken: the unlock keeps the signed one."""
    from agentos.gateway import rpc_approvals

    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt()
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}
    assert params["unlockMode"] == "auto"
    answer = rpc_approvals._exec_approval_resolve

    async def _raised_meanwhile(p: dict | None) -> dict[str, Any]:
        owner.config.permissions = PermissionsConfig(mode="bypass")
        return await answer(p)

    monkeypatch.setattr(rpc_approvals, "_exec_approval_resolve", _raised_meanwhile)

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert res.payload["unlock"]["unlocked"] is True and res.payload["unlock"]["mode"] == "auto"
    assert context_elevated(await _turn(ctx)) == "bypass"


async def test_allow_and_unlock_lasts_no_longer_than_the_limits_it_signed_for(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner raises the limits while the answer is taken: the unlock keeps the signed ones."""
    from agentos.gateway import rpc_approvals

    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt()
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}
    idle, most = params["unlockIdleMinutes"], params["unlockMaxHours"]
    answer = rpc_approvals._exec_approval_resolve

    async def _raised_meanwhile(p: dict | None) -> dict[str, Any]:
        owner.config.auth.devices = owner.config.auth.devices.model_copy(
            update={"unlock_idle_minutes": idle * 4, "unlock_max_hours": most * 3}
        )
        return await answer(p)

    monkeypatch.setattr(rpc_approvals, "_exec_approval_resolve", _raised_meanwhile)

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    status = res.payload["unlock"]
    assert status["unlocked"] is True and status["idleMinutes"] == idle * 4  # raised meanwhile
    assert status["idleExpiresAt"] - status["now"] == idle * 60_000
    assert status["expiresAt"] - status["now"] == most * 3_600_000


async def test_an_answer_signed_for_other_terms_neither_answers_nor_unlocks(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, _digest = _prompt()
    params = {"id": approval_id, "approved": True, "approvalDigest": "0" * 64, **_and_unlock(owner)}

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok is False and res.error.code == "approval.terms_changed"
    assert not get_approval_queue().get(approval_id).resolved
    assert context_elevated(await _turn(ctx)) == "on"


async def test_allow_once_does_not_unlock(owner: Browser, layout: dict[str, Path]) -> None:  # noqa: F811
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt()
    params = {"id": approval_id, "approved": True, "approvalDigest": digest}

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert "unlock" not in res.payload
    assert context_elevated(await _turn(ctx)) == "on"


async def test_an_answer_that_unlocks_on_other_terms_is_not_answered(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt()
    for terms in ({"unlockMode": "bypass"}, {"unlockMaxHours": 9}, {"unlockIdleMinutes": None}):
        params = {"id": approval_id, "approved": True, "approvalDigest": digest}
        params.update({k: v for k, v in _and_unlock(owner, **terms).items() if v is not None})

        res = await get_dispatcher().dispatch(
            "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
        )

        assert res.ok is False, terms
        assert not get_approval_queue().get(approval_id).resolved
    assert context_elevated(await _turn(ctx)) == "on"


async def test_a_plugins_prompt_never_unlocks(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """Even when the plugin's own params name a chat."""
    from agentos.application.approval_events import approval_terms

    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    queue = get_approval_queue()
    approval_id = queue.request(
        namespace="plugin",
        params={"pluginId": "p", "version": "1", "permissions": [], "sessionKey": CHAT},
    )
    entry = queue.get(approval_id)
    digest = approval_terms(entry.approval_id, entry.namespace, entry.params)["digest"]
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}

    res = await get_dispatcher().dispatch(
        "a", "plugin.approval.resolve", owner.envelope("plugin.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert queue.get(approval_id).approved is True
    assert "unlock" not in res.payload
    assert context_elevated(await _turn(ctx)) == "on"


@pytest.mark.parametrize("key", ["agent:main:subagent:x", "agent:main:acp:run1"])
async def test_a_prompt_raised_in_a_child_session_does_not_unlock(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    key: str,
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    approval_id, digest = _prompt(key)
    params = {"id": approval_id, "approved": True, "approvalDigest": digest, **_and_unlock(owner)}

    res = await get_dispatcher().dispatch(
        "a", "exec.approval.resolve", owner.envelope("exec.approval.resolve", params), ctx
    )

    assert res.ok, res.error
    assert get_approval_queue().get(approval_id).approved is True
    assert "unlock" not in res.payload
    assert get_chat_unlocks()._unlocks == {}


# ── Wire, config, classes ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "terms",
    [{"mode": "bypass"}, {"idleMinutes": 30}, {"maxHours": 1}, {"maxHours": True}, {"mode": None}],
)
async def test_an_unlock_signed_for_other_terms_is_refused(
    owner: Browser, terms: dict[str, Any]
) -> None:
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    res = await _unlock(owner, ctx, **terms)

    assert res.ok is False
    if None not in terms.values():
        assert res.error.code == "chat.unlock_terms_changed"
    assert get_chat_unlocks()._unlocks == {}
    assert context_elevated(await _turn(ctx)) == "on"


async def test_the_status_carries_the_gateways_clock(owner: Browser, clock: _Clock) -> None:  # noqa: F811
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    res = await _unlock(owner, ctx)

    assert res.payload["now"] == clock.now
    assert res.payload["idleExpiresAt"] - res.payload["now"] == 15 * 60_000
    status = await get_dispatcher().dispatch("s", "chat.unlock.status", {"sessionKey": CHAT}, ctx)
    assert status.payload["now"] == clock.now


async def test_the_status_says_the_mode_an_unlock_grants_now(owner: Browser) -> None:
    ctx, _turn_ctx = await _unlocked_turn(owner)
    assert _terms(owner)["mode"] == "auto"

    owner.config.permissions = PermissionsConfig(mode="ask")
    status = await get_dispatcher().dispatch("s", "chat.unlock.status", {"sessionKey": CHAT}, ctx)

    assert status.payload["unlocked"] is True and status.payload["mode"] == "ask"


def _on_disk(owner: Browser, tmp_path: Path) -> RpcContext:  # noqa: F811
    """The owner's config as a file, and the desktop connection that writes it."""
    from agentos.gateway.config_persist import persist_config

    owner.config.config_path = str(tmp_path / "agentos.toml")
    persist_config(owner.config)
    return _desktop(owner)


async def test_turning_unlocking_off_ends_every_live_unlock(owner: Browser, tmp_path: Path) -> None:
    ctx, turn = await _unlocked_turn(owner)
    desktop = _on_disk(owner, tmp_path)

    res = await get_dispatcher().dispatch(
        "c", "config.set", {"path": "auth.devices.unlock_idle_minutes", "value": 0}, desktop
    )

    assert res.ok, res.error
    assert res.payload["restartRequired"] is False
    assert context_elevated(turn) == "on"
    status = await get_dispatcher().dispatch("s", "chat.unlock.status", {"sessionKey": CHAT}, ctx)
    assert status.payload["unlocked"] is False and status.payload["available"] is False


async def test_lowering_the_limits_shortens_live_unlocks(
    owner: Browser,
    tmp_path: Path,
    clock: _Clock,  # noqa: F811
) -> None:
    ctx, turn = await _unlocked_turn(owner)
    desktop = _on_disk(owner, tmp_path)
    lower = (("auth.devices.unlock_idle_minutes", 5), ("auth.devices.unlock_max_hours", 1))
    for path, value in lower:
        res = await get_dispatcher().dispatch(
            "c", "config.set", {"path": path, "value": value}, desktop
        )
        assert res.ok, res.error
        assert res.payload["restartRequired"] is False

    status = await get_dispatcher().dispatch("s", "chat.unlock.status", {"sessionKey": CHAT}, ctx)
    assert status.payload["idleExpiresAt"] - status.payload["now"] == 5 * 60_000
    for _ in range(14):  # a turn every 4 minutes keeps the idle time, not the maximum
        clock.now += 4 * 60_000
        await _turn(ctx)
        assert context_elevated(turn) == "bypass"
    clock.now += 4 * 60_000
    assert context_elevated(turn) == "on"


async def test_many_chats_from_one_browser_do_not_lock_another(
    owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_unlock, "MAX_BINDINGS", 4)
    ctx, turn = await _unlocked_turn(owner)
    other = _conn(owner, _RecordingTurnRunner(), _session(owner))

    for n in range(10):
        get_chat_unlocks().token_for(owner.id, other.access.device_session, f"agent:main:c{n}")

    assert context_elevated(turn) == "bypass"
    assert len(get_chat_unlocks()._tokens) == 4


async def test_unlocking_and_locking_tell_only_that_device_sessions_connections(
    owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(owner)
    other = _session(owner)

    class _Conn:
        def __init__(self, session: str) -> None:
            self.access = replace(owner.ctx.access, device_session=session)
            self._cut_off = False
            self.events: list[tuple[str, Any]] = []

        def post_event(self, event: str, payload: Any) -> bool:
            self.events.append((event, payload))
            return True

    mine, theirs = _Conn(session), _Conn(other)
    monkeypatch.setattr(websocket._registry, "all", lambda: [mine, theirs])
    ctx = _conn(owner, _RecordingTurnRunner(), session)

    assert (await _unlock(owner, ctx)).ok
    await get_dispatcher().dispatch("l", "chat.lock", {"sessionKey": CHAT}, ctx)

    assert [(e, p["unlocked"]) for e, p in mine.events] == [
        ("chat.unlock.changed", True),
        ("chat.unlock.changed", False),
    ]
    assert theirs.events == []


async def test_status_says_when_unlocking_is_off(owner: Browser) -> None:
    owner.config.auth.devices = DevicesConfig(mode="required", unlock_idle_minutes=0)
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))

    res = await _unlock(owner, ctx)

    assert res.ok, res.error
    assert res.payload["unlocked"] is False and res.payload["available"] is False
    assert res.payload["idleMinutes"] == 0 and res.payload["maxHours"] == 8
    assert context_elevated(await _turn(ctx)) == "on"


@pytest.mark.parametrize("via", ["device", "desktop", "remote"])
async def test_the_methods_do_not_apply_to_a_connection_without_a_cap(via: str) -> None:
    ctx = RpcContext(conn_id="c", access=_plain(via), config=GatewayConfig())
    for method in ("chat.unlock", "chat.lock", "chat.unlock.status"):
        res = await get_dispatcher().dispatch("m", method, {"sessionKey": CHAT}, ctx)
        assert res.ok, (method, res.error)
        assert res.payload["applies"] is False and res.payload["unlocked"] is False


def _plain(via: str) -> Any:
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext

    return AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id="d1" if via == "device" else None,
    )


def test_the_methods_are_classed_for_both_kinds_of_device() -> None:
    assert device_method_class("chat.unlock", "device_session") == "signed"
    assert device_method_class("chat.lock", "device_session") == "session"
    assert device_method_class("chat.unlock.status", "device_session") == "session"
    for method in ("chat.unlock", "chat.lock", "chat.unlock.status"):
        assert device_method_class(method, "device") == "session"


def test_the_unlock_settings_default_and_validate() -> None:
    devices = DevicesConfig()
    assert (devices.unlock_idle_minutes, devices.unlock_max_hours) == (15, 8)
    for bad in ({"unlock_idle_minutes": -1}, {"unlock_max_hours": 0}):
        with pytest.raises(ValidationError):
            DevicesConfig(**bad)


def test_the_unlock_settings_are_the_owners_alone() -> None:
    """``[auth.devices]`` is refused to every agent binding, an unbound one included."""
    from agentos.config_roots import (
        OPERATOR_ONLY_CONFIG_ROOTS,
        UNBOUND_REFUSED_CONFIG_ROOTS,
        touches_root,
    )

    for key in ("auth.devices.unlock_idle_minutes", "auth.devices.unlock_max_hours"):
        assert touches_root(key, OPERATOR_ONLY_CONFIG_ROOTS)
        assert touches_root(key, UNBOUND_REFUSED_CONFIG_ROOTS)


@posix_shell
@pytest.mark.parametrize("via", ["device", "desktop", "file"])
async def test_the_desktop_the_cli_and_a_local_console_are_not_capped(
    owner: Browser,
    layout: dict[str, Path],  # noqa: F811
    via: str,
) -> None:
    """A CLI's device key, the desktop app's spawn secret, the operator file on this machine."""
    ws = layout["workspace"]
    ctx = _conn(owner, _RecordingTurnRunner(), _session(owner))
    ctx.access = replace(
        ctx.access,
        operator_via=via,
        device_id="d1" if via == "device" else None,
        device_session=None,
    )

    turn = await _turn(ctx)

    assert turn.authority_ceiling is None and turn.operator_origin is not None
    assert _mode(turn) is PermissionMode.AUTO
    assert await _runs(turn, ws, "touch made.txt")
    assert (ws / "made.txt").exists()
