"""``/permissions`` and "Allow for this session" in your own direct message.

End to end on the gateway's real turn path: a real ``TaskRuntime``, session store,
RPC dispatcher and channel command registry, the real Telegram adapter (raw updates
and button presses; only its HTTP calls are faked), the real approval queue and the
real ``exec_command`` tool. The model is a scripted stand-in: on any message it runs
its ``command`` (``rm target.txt``, which is on the warnlist, unless a test sets an
ordinary one), and on your press it retries with the approval id.

Only your own direct message may change its permissions or stop the asking for the
session, never above the console's default; everywhere else ``/permissions`` is
refused and the prompts stay Approve / Deny (or none), as before.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.channels.command_registry import build_channel_rpc_context
from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.manager import ChannelManager
from agentos.channels.registry import build_managed_channel
from agentos.channels.slack import SlackChannel
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.engine.types import ToolResultEvent
from agentos.gateway import approval_custody as custody
from agentos.gateway import channel_dispatch, chat_permissions
from agentos.gateway.approval_queue import get_approval_queue
from agentos.gateway.channel_dispatch import run_channel_dispatch
from agentos.gateway.config import SlackChannelEntry
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import get_dispatcher
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.gateway.task_runtime import TaskRuntime
from agentos.permission_modes import elevation_from_public
from agentos.permissions import configured_default_elevated
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    authority_from_context,
    authority_to_metadata,
)
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.types import CallerKind, ToolAuthority
from agentos.util.bounded_registry import drop_session_state
from tests.test_gateway.test_owner_dm_runtime import (  # noqa: F401 - fixtures
    OWNER,
    STRANGER,
    _exec_env,
    _group_update,
    _Telegram,
    _until,
    _update,
)

DM_KEY = f"agent:main:tg:direct:{OWNER}"
ALLOW = "Allow for this session"
#: A command the warnlist does not name: Ask asks about it, Auto runs it.
ORDINARY = "touch made.txt"
INACTIVE = "This prompt is no longer active."


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


@pytest.fixture(autouse=True)
def _fresh_chat_permissions():
    chat_permissions._overrides.clear()
    yield
    chat_permissions._overrides.clear()


# ── A gateway with your own DM on Telegram ───────────────────────────────────


class _Model:
    """The agent loop's part: run ``command``, hand the result to the stream sink."""

    def __init__(self, manager: SessionManager, workspace: Path, config: Any) -> None:
        self.manager = manager
        self.workspace = workspace
        self.config = config
        self.results: list[dict[str, Any]] = []
        self.elevations: list[str | None] = []
        self.approval_id: str | None = None
        #: What every turn runs. ``rm`` is on the warnlist; ``ORDINARY`` is not.
        self.command = "rm target.txt"

    async def __call__(self, run: Any) -> None:
        # What boot.dispatch_task_runtime_turn builds for a channel turn.
        ctx = tool_context_from_envelope(
            run.envelope,
            owner_dm_mode=self.config.permissions.owner_dm_mode,
            default_elevated=configured_default_elevated(self.config),
            workspace_dir=str(self.workspace),
        )
        ctx.task_id = run.task_id
        self.elevations.append(ctx.elevated)
        arguments: dict[str, Any] = {"command": self.command}
        if self.approval_id and run.message.strip() == "Approve":
            arguments["approval_id"] = self.approval_id
            self.approval_id = None
        call_id = f"call-{len(self.results)}"
        handler = build_tool_handler(get_default_registry(), ctx)
        result = await handler(
            ToolCall(tool_use_id=call_id, tool_name="exec_command", arguments=arguments)
        )
        if run.stream_event_sink is not None:
            await run.stream_event_sink(
                ToolResultEvent(
                    tool_use_id=call_id, tool_name="exec_command", result=result.content
                )
            )
        try:
            payload = json.loads(result.content)
        except json.JSONDecodeError:
            payload = {"status": "ran", "output": result.content}
        self.results.append(payload)
        if payload.get("status") == "approval_required":
            self.approval_id = payload["approval_id"]
            return  # a pending approval ends a chat turn
        reply = "Done." if payload.get("status") == "ran" else "I could not run that."
        await self.manager.append_message(run.session_key, role="assistant", content=reply)


async def _gateway(
    storage: SessionStorage,
    tmp_path: Path,
    *,
    default_mode: str = "bypass",
    owner_dm_mode: str = "on",
) -> Any:
    manager = SessionManager(storage, inject_time_prefix=False)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "target.txt").write_text("x")
    config = SimpleNamespace(
        permissions=SimpleNamespace(owner_dm_mode=owner_dm_mode, default_mode=default_mode)
    )
    model = _Model(manager, workspace, config)
    runtime = TaskRuntime(
        storage=storage, turn_handler=model, max_concurrency=1, running_heartbeat_interval_s=None
    )
    channel = _Telegram(streaming=False)
    loop = asyncio.create_task(
        run_channel_dispatch(
            channel,
            turn_runner=None,
            session_manager=manager,
            session_key_builder=lambda m: ChannelManager._build_session_key("tg", m),
            session_prefix="tg",
            task_runtime=runtime,
            config=config,
            rpc_dispatcher=get_dispatcher(),
            channel_rpc_context_factory=lambda envelope: build_channel_rpc_context(
                envelope,
                gateway_config=config,
                session_manager=manager,
                task_runtime=runtime,
            ),
        )
    )
    return SimpleNamespace(
        manager=manager,
        workspace=workspace,
        model=model,
        runtime=runtime,
        channel=channel,
        loop=loop,
    )


async def _stop(gw: Any) -> None:
    gw.loop.cancel()
    await asyncio.gather(gw.loop, return_exceptions=True)
    await gw.runtime.shutdown()


_message_ids = iter(range(1000, 100000))


async def _say(gw: Any, update: dict[str, Any]) -> str:
    """Send one message; return the reply text the chat got for it."""
    before = len(gw.channel.sent())
    gw.channel.enqueue(gw.channel.parse_incoming(update))
    await _until(lambda: len(gw.channel.sent()) > before, "a reply")
    return str(gw.channel.sent()[before].get("text"))


def _replies(channel: Any, text: str) -> int:
    """How many messages the chat got with exactly this text."""
    return sum(1 for p in channel.sent() if str(p.get("text")) == text)


def _dm(text: str, sender: int = OWNER) -> dict[str, Any]:
    return _update(sender, text, next(_message_ids))


def _press_data(sender: int, prompt: dict[str, Any], data: str) -> dict[str, Any]:
    return {
        "id": "cb-1",
        "data": data,
        "from": {"id": sender, "is_bot": False},
        "message": {
            "message_id": 555,
            "chat": {"id": sender, "type": "private"},
            "text": html.unescape(re.sub(r"<[^>]+>", "", prompt["text"])),
        },
    }


def _rows(prompt: dict[str, Any]) -> list[list[str]]:
    return [[b["text"] for b in row] for row in prompt["reply_markup"]["inline_keyboard"]]


def _callback(prompt: dict[str, Any], action: str) -> str:
    return next(
        b["callback_data"]
        for row in prompt["reply_markup"]["inline_keyboard"]
        for b in row
        if b["callback_data"].startswith(f"{action}:")
    )


async def _prompted(gw: Any, count: int = 1) -> dict[str, Any]:
    await _until(lambda: len(gw.channel.buttons()) >= count, "the approval prompt")
    return gw.channel.buttons()[count - 1]


# ── /permissions ─────────────────────────────────────────────────────────────


async def test_permissions_in_your_dm_sets_this_session(storage, tmp_path) -> None:
    gw = await _gateway(storage, tmp_path)
    try:
        reply = await _say(gw, _dm("/permissions auto"))
        assert "Session mode set to auto" in reply
        # Auto travels as the ``bypass`` elevation token.
        assert chat_permissions.session_mode(DM_KEY) == "bypass"

        # Your next message runs an ordinary command without asking.
        gw.model.command = ORDINARY
        await _say(gw, _dm("make a file"))
        assert gw.model.elevations == ["bypass"]
        assert gw.model.results[0]["status"] == "ran", gw.model.results[0]
        assert (gw.workspace / "made.txt").exists()
        assert gw.channel.buttons() == []

        # A warned command still asks under Auto, and does not run.
        gw.model.command = "rm target.txt"
        gw.channel.enqueue(gw.channel.parse_incoming(_dm("delete target.txt")))
        await _prompted(gw)
        await _until(lambda: len(gw.model.results) == 2, "the asking turn")
        assert gw.model.results[1]["status"] == "approval_required", gw.model.results[1]
        assert (gw.workspace / "target.txt").exists()

        assert "no session mode" not in await _say(gw, _dm("/permissions"))
        reply = await _say(gw, _dm("/elevated off"))  # the CLI's alias, the CLI's words
        assert "your default applies" in reply
        assert chat_permissions.session_mode(DM_KEY) is None
        assert "no session mode" in await _say(gw, _dm("/permissions status"))
    finally:
        await _stop(gw)


@pytest.mark.parametrize(
    ("console", "asked", "expected"),
    [
        ("bypass", "auto", "bypass"),  # Auto travels as the ``bypass`` token
        ("on", "auto", "on"),  # never above the console's default
        ("off", "auto", None),  # the sandbox on: the chat runs sandboxed
        ("full", "auto", "bypass"),  # a Bypass console gives the chat Auto, not Bypass
        ("bypass", "ask", "on"),
        ("full", "ask", "on"),
    ],
)
async def test_permissions_never_lifts_your_dm_above_your_console(
    storage, tmp_path, console, asked, expected
) -> None:
    gw = await _gateway(storage, tmp_path, default_mode=console)
    try:
        reply = await _say(gw, _dm(f"/permissions {asked}"))
        if expected != elevation_from_public(asked):
            assert "Capped at your default mode" in reply
        else:
            assert f"Session mode set to {asked}" in reply
            assert "Capped" not in reply
        gw.channel.enqueue(gw.channel.parse_incoming(_dm("delete target.txt")))
        await _until(lambda: len(gw.model.results) == 1, "the turn")
        assert gw.model.elevations == [expected]
    finally:
        await _stop(gw)


async def test_permissions_full_is_refused_in_a_chat(storage, tmp_path) -> None:
    gw = await _gateway(storage, tmp_path, default_mode="full")
    try:
        for word in ("full", "bypass", "FULL", "Bypass"):
            reply = await _say(gw, _dm(f"/permissions {word}"))
            assert "not available in a chat" in reply, word
            assert chat_permissions.session_mode(DM_KEY) is None, word
        assert dict(chat_permissions._overrides.items()) == {}
        assert "Unknown permissions mode" in await _say(gw, _dm("/permissions sudo"))
    finally:
        await _stop(gw)


@pytest.mark.parametrize("where", ["stranger-dm", "owner-in-group", "dm-mode-off"])
async def test_permissions_anywhere_else_is_refused(storage, tmp_path, where) -> None:
    gw = await _gateway(storage, tmp_path, owner_dm_mode="off" if where == "dm-mode-off" else "on")
    update = {
        "stranger-dm": _update(STRANGER, "/permissions auto", 1),
        "owner-in-group": _group_update(OWNER, "/permissions auto", 2),
        "dm-mode-off": _update(OWNER, "/permissions auto", 3),
    }[where]
    try:
        assert await _say(gw, update) == chat_permissions.REFUSAL
        assert dict(chat_permissions._overrides.items()) == {}
        # Nothing changed for that chat: its next warned command still fails.
        gw.channel.enqueue(gw.channel.parse_incoming({**update, "update_id": 9}))
        follow = dict(update["message"], text="delete target.txt", message_id=9)
        gw.channel.enqueue(gw.channel.parse_incoming({"update_id": 10, "message": follow}))
        await _until(lambda: len(gw.model.results) >= 1, "the turn")
        assert gw.model.results[-1]["status"] == "error"
        assert gw.model.elevations[-1] is None
    finally:
        await _stop(gw)


def _install_approvers(monkeypatch: pytest.MonkeyPatch, approvers: list[str]) -> None:
    entries = [SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=approvers)]
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


class _Admitted:
    name = "tg"

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, admission=None, admission_validator=None)


def _owner_route(sender_ids: frozenset[str] | None = None) -> Any:
    msg = IncomingMessage(
        sender_id=str(OWNER),
        channel_id=str(OWNER),
        content="/permissions auto",
        metadata={"is_group": False, DIRECT_1TO1_METADATA_KEY: True},
    )
    envelope = build_channel_route_envelope(msg, session_key=DM_KEY, session_prefix="tg")
    channel_dispatch._should_skip_unmentioned(
        _Admitted(), msg, DM_KEY, envelope, sender_ids=sender_ids
    )
    return envelope


async def _permissions_rpc(envelope: Any) -> dict[str, Any]:
    config = SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="on", default_mode="bypass"))
    ctx = build_channel_rpc_context(envelope, gateway_config=config)
    res = await get_dispatcher().dispatch("r1", "permissions.chat", {"args": "auto"}, ctx)
    assert res.ok, res.error
    return dict(res.payload)


@pytest.mark.parametrize("route", ["merged-batch", "queued-turn", "woken-turn"])
async def test_permissions_from_a_batch_or_a_queued_turn_is_refused(monkeypatch, route) -> None:
    _install_approvers(monkeypatch, [str(OWNER)])
    if route == "merged-batch":
        # A debounce window merged your message with a stranger's.
        envelope = _owner_route(sender_ids=frozenset({str(OWNER), str(STRANGER)}))
    elif route == "queued-turn":
        # Work another turn queued on your DM session carries its ceiling.
        envelope = _owner_route()
        ceiling = ToolAuthority(caller_kind="channel", restricted=True)
        envelope.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(ceiling)
    else:
        # A wake or goal continuation never carries your message's origin.
        envelope = _owner_route()
        envelope.runtime_state.operator_origin = None

    payload = await _permissions_rpc(envelope)

    assert payload == {"ok": False, "refused": True, "text": chat_permissions.REFUSAL}
    assert chat_permissions.session_mode(DM_KEY) is None


async def test_permissions_takes_the_session_from_the_route_not_params(monkeypatch) -> None:
    _install_approvers(monkeypatch, [str(OWNER)])
    config = SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="on", default_mode="bypass"))
    ctx = build_channel_rpc_context(_owner_route(), gateway_config=config)
    params = {"args": "auto", "key": "agent:main:main", "sessionKey": "agent:main:main"}

    res = await get_dispatcher().dispatch("r1", "permissions.chat", params, ctx)

    assert res.ok and res.payload["ok"]
    assert dict(chat_permissions._overrides.items()) == {DM_KEY: "bypass"}


async def test_permissions_is_not_reachable_from_the_console() -> None:
    from agentos.gateway.access import ConnectionSurface

    entry = get_dispatcher().get_entry("permissions.chat")
    assert entry is not None
    assert entry.audiences == frozenset({ConnectionSurface.CHANNEL})


# ── The session mode stays with that one session ────────────────────────────


def test_the_session_mode_is_read_only_by_your_own_dm(monkeypatch) -> None:
    _install_approvers(monkeypatch, [str(OWNER)])
    chat_permissions.set_session_mode(DM_KEY, "bypass")
    own = tool_context_from_envelope(_owner_route(), owner_dm_mode="on", default_elevated="bypass")
    assert own.elevated == "bypass"

    # A turn another turn queued on the same DM session: not you, not elevated.
    queued = _owner_route()
    queued.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(
        ToolAuthority(caller_kind="web")
    )
    ctx = tool_context_from_envelope(queued, owner_dm_mode="on", default_elevated="bypass")
    assert ctx.elevated is None

    # owner_dm_mode "off" ignores it.
    off = tool_context_from_envelope(_owner_route(), owner_dm_mode=None, default_elevated="bypass")
    assert off.elevated is None

    # Another session key that names the same chat (after /new) starts at the mode.
    fresh = replace(_owner_route(), session_key=f"{DM_KEY}:new:abcd1234")
    assert (
        tool_context_from_envelope(fresh, owner_dm_mode="on", default_elevated="bypass").elevated
        == "on"
    )

    # A console session with the same key text never reads it either.
    chat_permissions.set_session_mode("agent:main:main", "bypass")
    web = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    assert tool_context_from_envelope(web, default_elevated=None).elevated is None


def test_a_subagent_gets_no_more_than_a_console_parent_would(monkeypatch) -> None:
    """The child of your DM is capped by its ceiling, like a console session's child."""
    _install_approvers(monkeypatch, [str(OWNER)])
    chat_permissions.set_session_mode(DM_KEY, "bypass")
    parent = tool_context_from_envelope(
        _owner_route(), owner_dm_mode="on", default_elevated="bypass"
    )
    console = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    console = replace(console, interaction_mode=parent.interaction_mode)
    console.metadata["elevated"] = "bypass"
    console_parent = tool_context_from_envelope(console, default_elevated="bypass")
    assert parent.elevated == console_parent.elevated == "bypass"

    def child_of(ctx: Any, key: str) -> Any:
        child = build_subagent_route_envelope(
            session_key=key,
            parent_session_key=ctx.session_key,
            run_id="r1",
            authority=authority_from_context(ctx),
        )
        return tool_context_from_envelope(child, owner_dm_mode="on", default_elevated="bypass")

    from_dm = child_of(parent, "agent:main:subagent:dm")
    from_console = child_of(console_parent, "agent:main:subagent:web")

    assert from_dm.caller_kind is CallerKind.SUBAGENT
    assert from_dm.elevated == from_console.elevated
    assert chat_permissions.session_mode("agent:main:subagent:dm") is None


def test_the_session_mode_goes_with_the_session() -> None:
    chat_permissions.set_session_mode(DM_KEY, "bypass")
    chat_permissions.set_session_mode("agent:main:tg:direct:7", "on")

    drop_session_state(DM_KEY)  # the session is deleted, archived or killed

    assert chat_permissions.session_mode(DM_KEY) is None
    assert chat_permissions.session_mode("agent:main:tg:direct:7") == "on"


# ── "Allow for this session" ─────────────────────────────────────────────────


async def test_allow_for_this_session_stops_the_asking_until_reset(storage, tmp_path) -> None:
    """The button sets the session to Auto: ordinary commands stop asking until
    ``/reset``. A warned command still asks, as it does under Auto everywhere."""
    gw = await _gateway(storage, tmp_path)
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_dm("delete target.txt")))
        prompt = await _prompted(gw)
        assert _rows(prompt) == [["Approve", "Deny"], [ALLOW]]
        assert _callback(prompt, "allow_session").startswith("allow_session:")

        await channel._handle_telegram_callback(
            _press_data(OWNER, prompt, _callback(prompt, "allow_session"))
        )
        await _until(lambda: len(gw.model.results) == 2, "the press to start the next turn")
        assert gw.model.results[1]["status"] == "ran"
        assert not (gw.workspace / "target.txt").exists()
        assert any(
            "Allowed for this session" in str(p.get("text"))
            for p in channel.sent("editMessageText")
        )
        assert chat_permissions.session_mode(DM_KEY) == "bypass"

        # For the rest of the session an ordinary command does not ask.
        (gw.workspace / "target.txt").write_text("x")
        gw.model.command = ORDINARY
        await _say(gw, _dm("make a file"))
        await _until(lambda: len(gw.model.results) == 3, "the third turn")
        assert gw.model.results[2]["status"] == "ran"
        assert (gw.workspace / "made.txt").exists()
        assert len(channel.buttons()) == 1
        # Both turns' "Done." replies land after their results: wait for them, or
        # ``_say("/reset")`` below can read a late "Done." instead of the reset's reply.
        await _until(lambda: _replies(channel, "Done.") == 2, "both turns' replies")

        # The session is Auto, not Bypass: a warned command still asks.
        gw.model.command = "rm target.txt"
        channel.enqueue(channel.parse_incoming(_dm("delete it again")))
        await _prompted(gw, 2)
        await _until(lambda: len(gw.model.results) == 4, "the asking turn")
        assert gw.model.results[3]["status"] == "approval_required"
        assert (gw.workspace / "target.txt").exists()

        # /reset starts over: the next ordinary command asks again.
        assert "reset" in (await _say(gw, _dm("/reset"))).lower()
        assert chat_permissions.session_mode(DM_KEY) is None
        (gw.workspace / "made.txt").unlink()
        gw.model.command = ORDINARY
        channel.enqueue(channel.parse_incoming(_dm("and again")))
        await _prompted(gw, 3)
        assert not (gw.workspace / "made.txt").exists()
    finally:
        await _stop(gw)


async def test_new_also_forgets_the_grant(storage, tmp_path) -> None:
    gw = await _gateway(storage, tmp_path)
    try:
        await _say(gw, _dm("/permissions auto"))
        await _say(gw, _dm("/new"))
        assert dict(chat_permissions._overrides.items()) == {}
    finally:
        await _stop(gw)


async def test_no_session_button_when_your_console_could_not_stop_asking(storage, tmp_path) -> None:
    gw = await _gateway(storage, tmp_path, default_mode="on")
    try:
        gw.channel.enqueue(gw.channel.parse_incoming(_dm("delete target.txt")))
        prompt = await _prompted(gw)
        assert _rows(prompt) == [["Approve", "Deny"]]
        # A forged press on that prompt does not stand.
        await gw.channel._handle_telegram_callback(
            _press_data(OWNER, prompt, f"allow_session:{gw.model.approval_id}")
        )
        assert not get_approval_queue().get(gw.model.approval_id).resolved
        assert chat_permissions.session_mode(DM_KEY) is None
    finally:
        await _stop(gw)


async def test_a_plain_approve_grants_nothing_for_the_session(storage, tmp_path) -> None:
    gw = await _gateway(storage, tmp_path)
    try:
        gw.channel.enqueue(gw.channel.parse_incoming(_dm("delete target.txt")))
        prompt = await _prompted(gw)
        await gw.channel._handle_telegram_callback(
            _press_data(OWNER, prompt, _callback(prompt, "approve"))
        )
        await _until(lambda: len(gw.model.results) == 2, "the retry")
        assert chat_permissions.session_mode(DM_KEY) is None
    finally:
        await _stop(gw)


# ── Who may press it ─────────────────────────────────────────────────────────


def _tg_channel(monkeypatch: pytest.MonkeyPatch, approvers: list[str]) -> _Telegram:
    _install_approvers(monkeypatch, approvers)
    return _Telegram(streaming=False)


def _prompt_in_dm(session_key: str = DM_KEY, *, record: bool = True, **params: Any) -> str:
    approval_id = get_approval_queue().request(
        "exec",
        {
            "command": "rm target.txt",
            "toolName": "exec_command",
            "sessionKey": session_key,
            **params,
        },
    )
    if record:
        custody.record_owner_dm_prompt(
            approval_id,
            channel_name="tg",
            chat_id=str(OWNER),
            sender_id=str(OWNER),
            session_key=session_key,
        )
    return approval_id


def _tg_press(sender: int, chat: int, data: str, *, chat_type: str = "private") -> dict[str, Any]:
    return {
        "id": "cb-9",
        "data": data,
        "from": {"id": sender, "is_bot": False},
        "message": {"message_id": 7, "chat": {"id": chat, "type": chat_type}, "text": "x"},
    }


def _refusals(channel: _Telegram) -> list[str]:
    return [str(p.get("text")) for p in channel.sent("answerCallbackQuery") if p.get("show_alert")]


async def test_only_you_may_press_it(monkeypatch) -> None:
    channel = _tg_channel(monkeypatch, [str(OWNER), "77"])
    approval_id = _prompt_in_dm()

    # A stranger, and another setup approver, each pressing from their own DM.
    for presser in (STRANGER, 77):
        await channel._handle_telegram_callback(
            _tg_press(presser, presser, f"allow_session:{approval_id}")
        )
    assert len(_refusals(channel)) == 2
    assert not get_approval_queue().get(approval_id).resolved
    assert chat_permissions.session_mode(DM_KEY) is None

    await channel._handle_telegram_callback(_tg_press(OWNER, OWNER, f"allow_session:{approval_id}"))
    assert get_approval_queue().get(approval_id).approved
    assert chat_permissions.session_mode(DM_KEY) == "bypass"


async def test_you_no_longer_listed_may_not_press_it(monkeypatch) -> None:
    channel = _tg_channel(monkeypatch, [])
    approval_id = _prompt_in_dm()

    await channel._handle_telegram_callback(_tg_press(OWNER, OWNER, f"allow_session:{approval_id}"))

    assert _refusals(channel)
    assert not get_approval_queue().get(approval_id).resolved


@pytest.mark.parametrize("command", ["/reset", "/clear", "/new"])
async def test_a_prompt_from_before_reset_allows_nothing_for_the_new_session(
    storage, tmp_path, command
) -> None:
    gw = await _gateway(storage, tmp_path)
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_dm("delete target.txt")))
        prompt = await _prompted(gw)
        approval_id = gw.model.approval_id
        assert approval_id in custody._OWNER_DM_PROMPTS

        await _say(gw, _dm(command))
        assert approval_id not in custody._OWNER_DM_PROMPTS

        # The old prompt is still pending and still shows the button.
        await channel._handle_telegram_callback(
            _press_data(OWNER, prompt, _callback(prompt, "allow_session"))
        )
        assert _refusals(channel) == [INACTIVE]
        assert not get_approval_queue().get(approval_id).resolved
        assert dict(chat_permissions._overrides.items()) == {}
    finally:
        await _stop(gw)


@pytest.mark.parametrize("first", ["approve", "deny", "allow_session"])
async def test_a_second_press_grants_nothing(monkeypatch, first) -> None:
    channel = _tg_channel(monkeypatch, [str(OWNER)])
    approval_id = _prompt_in_dm()
    await channel._handle_telegram_callback(_tg_press(OWNER, OWNER, f"{first}:{approval_id}"))
    assert get_approval_queue().get(approval_id).resolved
    chat_permissions.forget_session(DM_KEY)  # whatever the first press set, start clean

    # The button is still on screen (the edit failed), or the callback is replayed.
    await channel._handle_telegram_callback(_tg_press(OWNER, OWNER, f"allow_session:{approval_id}"))

    assert _refusals(channel) == [INACTIVE]
    assert chat_permissions.session_mode(DM_KEY) is None
    assert get_approval_queue().get(approval_id).approved == (first != "deny")


async def test_a_console_reset_forgets_the_chat_grant(storage, tmp_path) -> None:
    """``sessions.reset`` from the console or the CLI, not only ``/reset`` in the chat."""
    from agentos.gateway.rpc.registry import RpcContext

    gw = await _gateway(storage, tmp_path)
    try:
        await _say(gw, _dm("/permissions auto"))
        assert chat_permissions.session_mode(DM_KEY) == "bypass"
        gw.model.command = ORDINARY  # Auto runs it unasked
        assert await _say(gw, _dm("make a file")) == "Done."
        approval_id = _prompt_in_dm()
        # The default access is a control connection: the console or the CLI.
        ctx = RpcContext(conn_id="console", session_manager=gw.manager, task_runtime=gw.runtime)

        res = await get_dispatcher().dispatch("r1", "sessions.reset", {"key": DM_KEY}, ctx)

        assert res.ok, res.error
        assert chat_permissions.session_mode(DM_KEY) is None
        assert approval_id not in custody._OWNER_DM_PROMPTS
    finally:
        await _stop(gw)


GROUP_KEY = "agent:main:tg:group:-100500"


@pytest.mark.parametrize(
    "case", ["group-prompt", "unrecorded-dm-prompt", "child-prompt", "signing", "other-session"]
)
async def test_a_forged_allow_session_press_is_refused(monkeypatch, case) -> None:
    """Editing the callback data to ``allow_session:<id>`` gets nothing a prompt did not offer."""
    channel = _tg_channel(monkeypatch, [str(OWNER)])
    queue = get_approval_queue()
    if case == "group-prompt":
        approval_id = _prompt_in_dm(GROUP_KEY, record=False)
        custody.record_prompt_requester(approval_id, custody.Requester(str(OWNER)))
        press = _tg_press(OWNER, -100500, f"allow_session:{approval_id}", chat_type="supergroup")
        # The same press as Approve stands: the requester may approve their own.
        approve = _tg_press(OWNER, -100500, f"approve:{approval_id}", chat_type="supergroup")
    else:
        if case == "unrecorded-dm-prompt":
            approval_id = _prompt_in_dm(record=False)
        elif case == "child-prompt":  # a subagent's prompt relayed to your DM
            child = "agent:main:subagent:child1"
            approval_id = queue.request("exec", {"command": "rm target.txt", "sessionKey": child})
        elif case == "signing":
            approval_id = _prompt_in_dm(signing=True)
        else:  # the record names your DM session, the approval another session's
            approval_id = _prompt_in_dm(f"{DM_KEY}:new:abcd1234", record=False)
            custody.record_owner_dm_prompt(
                approval_id,
                channel_name="tg",
                chat_id=str(OWNER),
                sender_id=str(OWNER),
                session_key=DM_KEY,
            )
        press = _tg_press(OWNER, OWNER, f"allow_session:{approval_id}")
        approve = _tg_press(OWNER, OWNER, f"approve:{approval_id}")

    await channel._handle_telegram_callback(press)

    assert _refusals(channel)
    assert not queue.get(approval_id).resolved
    assert dict(chat_permissions._overrides.items()) == {}
    if case in {"group-prompt", "unrecorded-dm-prompt", "signing"}:
        await channel._handle_telegram_callback(approve)
        assert queue.get(approval_id).approved
        assert dict(chat_permissions._overrides.items()) == {}


async def test_a_group_prompt_never_shows_the_button(monkeypatch) -> None:
    """Even asked to, the delivery offers it only in a proven 1:1 DM with you."""
    channel = _tg_channel(monkeypatch, [str(OWNER)])
    approval_id = _prompt_in_dm(GROUP_KEY, record=False)
    inbound = IncomingMessage(
        sender_id=str(OWNER), channel_id="-100500", content="go", metadata={"is_group": True}
    )
    pending = {"approval_id": approval_id, "command": "rm target.txt", "tool_name": "exec"}

    await channel_dispatch._deliver_channel_approval_prompt(
        channel, inbound, pending, GROUP_KEY, session_grant=True
    )

    [prompt] = channel.buttons()
    assert ALLOW not in json.dumps(prompt["reply_markup"])
    assert approval_id not in custody._OWNER_DM_PROMPTS


# ── Slack and Discord ────────────────────────────────────────────────────────

SLACK_USER = "U42"
SLACK_DM = "D42"
SLACK_KEY = f"agent:main:sl:direct:{SLACK_USER}"


def _slack(monkeypatch: pytest.MonkeyPatch) -> SlackChannel:
    entries = [SimpleNamespace(name="sl", type="slack", enabled=True, setup_approvers=[SLACK_USER])]
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )
    entry = SlackChannelEntry(name="sl", token="xoxb-test", allowed_user_ids=[SLACK_USER, "U99"])
    adapter = build_managed_channel(entry)
    assert isinstance(adapter, SlackChannel)
    adapter.send = AsyncMock()  # type: ignore[method-assign]
    return adapter


def _slack_click(user: str, channel_id: str, value: str) -> dict[str, Any]:
    return {
        "type": "block_actions",
        "user": {"id": user},
        "channel": {"id": channel_id},
        "team": {"id": "T1"},
        "message": {"text": "Approval requested", "blocks": []},
        "actions": [{"value": value}],
    }


async def test_slack_dm_prompt_offers_it_and_only_you_may_press(monkeypatch) -> None:
    adapter = _slack(monkeypatch)
    queue = get_approval_queue()
    approval_id = queue.request(
        "exec", {"command": "rm target.txt", "toolName": "exec_command", "sessionKey": SLACK_KEY}
    )
    inbound = IncomingMessage(
        sender_id=SLACK_USER,
        channel_id=SLACK_DM,
        content="go",
        metadata={"is_group": False, DIRECT_1TO1_METADATA_KEY: True},
    )
    pending = {"approval_id": approval_id, "command": "rm target.txt", "tool_name": "exec"}
    await channel_dispatch._deliver_channel_approval_prompt(
        adapter, inbound, pending, SLACK_KEY, session_grant=True
    )
    sent = adapter.send.await_args.args[0]
    actions = next(b for b in sent.metadata["blocks"] if b.get("block_id") == "approval_actions")
    labels = [e["text"]["text"] for e in actions["elements"]]
    assert labels == ["Approve", "Deny", ALLOW]

    # Someone else, in their own DM, with the same value.
    await adapter._handle_slack_interactive(
        _slack_click("U99", "D99", f"allow_session:{approval_id}")
    )
    assert not queue.get(approval_id).resolved

    await adapter._handle_slack_interactive(
        _slack_click(SLACK_USER, SLACK_DM, f"allow_session:{approval_id}")
    )
    assert queue.get(approval_id).approved
    assert chat_permissions.session_mode(SLACK_KEY) == "bypass"


async def test_slack_forged_allow_session_on_a_channel_prompt_is_refused(monkeypatch) -> None:
    adapter = _slack(monkeypatch)
    queue = get_approval_queue()
    key = "agent:main:sl:group:C1"
    approval_id = queue.request("exec", {"command": "rm target.txt", "sessionKey": key})
    custody.record_prompt_requester(approval_id, custody.Requester(SLACK_USER))

    await adapter._handle_slack_interactive(
        _slack_click(SLACK_USER, "C1", f"allow_session:{approval_id}")
    )

    assert not queue.get(approval_id).resolved
    assert dict(chat_permissions._overrides.items()) == {}


DISCORD_USER = "4242"
DISCORD_DM = "9001"
DISCORD_KEY = f"agent:main:dc:direct:{DISCORD_USER}"


def _discord(monkeypatch: pytest.MonkeyPatch) -> tuple[DiscordChannel, list[Any]]:
    entries = [
        SimpleNamespace(name="dc", type="discord", enabled=True, setup_approvers=[DISCORD_USER])
    ]
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )
    channel = DiscordChannel(
        DiscordChannelConfig(token="t", name="dc", allowed_user_ids=[DISCORD_USER, "5555"])
    )
    channel.policy = replace(channel.policy, allowlist=frozenset(), allowlist_enabled=False)
    posts: list[Any] = []

    async def fake_post(path: str, json: Any = None, **_k: Any) -> Any:
        posts.append((path, json))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"id": "1"})

    channel._get_client = lambda: AsyncMock(post=fake_post)  # type: ignore[method-assign]
    channel.send = AsyncMock()  # type: ignore[method-assign]
    return channel, posts


def _discord_press(user: str, channel_id: str, custom_id: str, *, guild: str | None = None):
    data: dict[str, Any] = {
        "type": 3,
        "id": f"int-{user}-{custom_id}",
        "token": "tok",
        "channel_id": channel_id,
        "user": {"id": user},
        "message": {"content": "Approval requested"},
        "data": {"custom_id": custom_id},
    }
    if guild:
        data["guild_id"] = guild
    else:
        data["channel"] = {"id": channel_id, "type": 1}
    return data


async def test_discord_dm_prompt_offers_it_and_only_you_may_press(monkeypatch) -> None:
    channel, _posts = _discord(monkeypatch)
    queue = get_approval_queue()
    approval_id = queue.request(
        "exec", {"command": "rm target.txt", "toolName": "exec_command", "sessionKey": DISCORD_KEY}
    )
    inbound = IncomingMessage(
        sender_id=DISCORD_USER,
        channel_id=DISCORD_DM,
        content="go",
        metadata={"is_group": False, DIRECT_1TO1_METADATA_KEY: True},
    )
    pending = {"approval_id": approval_id, "command": "rm target.txt", "tool_name": "exec"}
    await channel_dispatch._deliver_channel_approval_prompt(
        channel, inbound, pending, DISCORD_KEY, session_grant=True
    )
    sent = channel.send.await_args.args[0]
    labels = [c["label"] for c in sent.metadata["components"][0]["components"]]
    assert labels == ["Approve", "Deny", ALLOW]

    await channel._handle_discord_component_interaction(
        _discord_press("5555", "5556", f"allow_session:{approval_id}")
    )
    assert not queue.get(approval_id).resolved

    await channel._handle_discord_component_interaction(
        _discord_press(DISCORD_USER, DISCORD_DM, f"allow_session:{approval_id}")
    )
    assert queue.get(approval_id).approved
    assert chat_permissions.session_mode(DISCORD_KEY) == "bypass"


async def test_discord_forged_allow_session_on_a_guild_prompt_is_refused(monkeypatch) -> None:
    channel, _posts = _discord(monkeypatch)
    queue = get_approval_queue()
    key = "agent:main:dc:group:chan1"
    approval_id = queue.request("exec", {"command": "rm target.txt", "sessionKey": key})
    custody.record_prompt_requester(approval_id, custody.Requester(DISCORD_USER))

    await channel._handle_discord_component_interaction(
        _discord_press(DISCORD_USER, "chan1", f"allow_session:{approval_id}", guild="g1")
    )

    assert not queue.get(approval_id).resolved
    assert dict(chat_permissions._overrides.items()) == {}


def test_a_mode_change_forgets_only_this_sessions_remembered_approvals() -> None:
    from agentos.sandbox.intent_cache import get_intent_cache

    cache = get_intent_cache()
    cache.record_always("rm /tmp/a", session_key=DM_KEY)
    cache.record_always("rm /tmp/a", session_key="agent:main:main")

    chat_permissions.apply_command(DM_KEY, "on", owner_dm_mode="on", default_elevated="bypass")

    assert not cache.check("rm /tmp/a", session_key=DM_KEY)
    assert cache.check("rm /tmp/a", session_key="agent:main:main")


@pytest.mark.parametrize(
    ("arg", "token", "mode"),
    [
        ("ask", "on", "ask"),
        ("on", "on", "ask"),
        ("auto", "bypass", "auto"),
        ("default", None, "default"),
        ("off", None, "default"),
        ("reset", None, "default"),
    ],
)
def test_the_command_speaks_the_public_names_and_stores_the_token(arg, token, mode) -> None:
    chat_permissions.set_session_mode(DM_KEY, "on" if token is None else None)

    result = chat_permissions.apply_command(
        DM_KEY, arg, owner_dm_mode="bypass", default_elevated="full"
    )

    assert result["ok"] is True
    assert chat_permissions.session_mode(DM_KEY) == token
    assert result["mode"] == mode
    # A Bypass console still gives the chat Auto at most.
    assert result["effective"] == ("ask" if token == "on" else "auto")
    status = chat_permissions.apply_command(
        DM_KEY, "status", owner_dm_mode="bypass", default_elevated="full"
    )
    assert status["mode"] == mode
    assert chat_permissions.session_mode(DM_KEY) == token


@pytest.mark.parametrize("arg", ["bypass", "full", "BYPASS", "sudo", "yolo"])
def test_no_argument_reaches_bypass_from_a_chat(arg) -> None:
    result = chat_permissions.apply_command(
        DM_KEY, arg, owner_dm_mode="bypass", default_elevated="full"
    )

    assert result["ok"] is False
    assert chat_permissions.session_mode(DM_KEY) is None
    # Even a stored ``full`` (which no command writes) is capped at Auto on the route.
    chat_permissions._overrides[DM_KEY] = "full"
    status = chat_permissions.apply_command(
        DM_KEY, "status", owner_dm_mode="bypass", default_elevated="full"
    )
    assert status["effective"] != "bypass"


def test_a_bypass_session_applies_setup_changes_like_the_bypass_mode(monkeypatch) -> None:
    """What ``owner_dm_mode = "bypass"`` already gives your DM; console-only stays console."""
    from agentos.gateway.setup_auto_apply import decide_auto_apply

    _install_approvers(monkeypatch, [str(OWNER)])

    def decide(requires_console: bool = False) -> Any:
        ctx = tool_context_from_envelope(
            _owner_route(), owner_dm_mode="on", default_elevated="bypass"
        )
        return decide_auto_apply(
            ctx, mode="operator", requires_console=requires_console, sandbox_on=False
        )

    assert not decide().apply
    chat_permissions.set_session_mode(DM_KEY, "bypass")
    assert decide().apply
    assert not decide(requires_console=True).apply


# ── /permissions as a Slack or Discord native slash command ─────────────────


async def _native_permissions(channel: Any, prefix: str, msg: IncomingMessage) -> str:
    """Route a native ``/permissions auto`` as the dispatcher does; return the reply."""
    key = ChannelManager._build_session_key(prefix, msg)
    envelope = build_channel_route_envelope(msg, session_key=key, session_prefix=prefix)
    assert not channel_dispatch._should_skip_unmentioned(channel, msg, key, envelope)
    payload = await _permissions_rpc(envelope)
    return str(payload["text"])


def _slack_slash(channel_id: str, channel_name: str, **extra: Any) -> dict[str, Any]:
    return {
        "command": "/permissions",
        "text": "auto",
        "user_id": SLACK_USER,
        "channel_id": channel_id,
        "channel_name": channel_name,
        "team_id": "T1",
        **extra,
    }


async def _slack_native(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    *,
    bot_im: str | None = SLACK_DM,
    adapter: SlackChannel | None = None,
) -> str:
    """Run a native slash command; ``conversations.open`` answers ``bot_im`` (None: fails)."""
    if adapter is None:
        adapter = _slack(monkeypatch)
        adapter.team_id = "T1"
        adapter.policy = replace(adapter.policy, allowlist_enabled=False)

    async def conversations_open(path: str, body: dict[str, Any]) -> dict[str, Any]:
        assert (path, body) == ("/conversations.open", {"users": SLACK_USER})
        if bot_im is None:
            raise RuntimeError("Slack API error: missing_scope")
        return {"ok": True, "channel": {"id": bot_im}}

    monkeypatch.setattr(adapter, "_post_json", conversations_open)
    assert await adapter._ingest_slash_command(payload)
    msg = adapter._queue.get_nowait()
    assert msg.content == "/permissions auto"
    return await _native_permissions(adapter, "sl", msg)


async def test_slack_native_permissions_works_in_your_own_dm(monkeypatch) -> None:
    reply = await _slack_native(monkeypatch, _slack_slash(SLACK_DM, "directmessage"))

    assert "Session mode set to auto" in reply
    assert dict(chat_permissions._overrides.items()) == {SLACK_KEY: "bypass"}


async def test_slack_native_permissions_knows_your_dm_from_your_messages(monkeypatch) -> None:
    adapter = _slack(monkeypatch)
    adapter.team_id = "T1"
    adapter.policy = replace(adapter.policy, allowlist_enabled=False)
    adapter._ingest_event_callback(
        {
            "type": "event_callback",
            "team_id": "T1",
            "event": {
                "type": "message",
                "user": SLACK_USER,
                "channel": SLACK_DM,
                "channel_type": "im",
                "team": "T1",
                "text": "hi",
                "ts": "1.0",
            },
        }
    )
    adapter._queue.get_nowait()
    assert adapter._bot_ims == {SLACK_USER: SLACK_DM}

    # Known from your DM: no lookup at all (``bot_im=None`` would fail it).
    reply = await _slack_native(
        monkeypatch, _slack_slash(SLACK_DM, "directmessage"), bot_im=None, adapter=adapter
    )

    assert "Session mode set to auto" in reply


@pytest.mark.parametrize(
    ("bot_im", "why"),
    [
        (SLACK_DM, "a DM between you and someone else"),
        (None, "the bot's own DM with you cannot be learned"),
    ],
)
async def test_slack_native_permissions_needs_the_bots_own_dm(monkeypatch, bot_im, why) -> None:
    payload = _slack_slash("D777COLLEAGUE", "directmessage")
    reply = await _slack_native(monkeypatch, payload, bot_im=bot_im)

    assert reply == chat_permissions.REFUSAL, why
    assert dict(chat_permissions._overrides.items()) == {}


@pytest.mark.parametrize(
    ("payload", "why"),
    [
        (_slack_slash("G42", "mpdm-u42--u99-1"), "a multi-person DM"),
        (_slack_slash("C42", "general"), "a channel"),
        (_slack_slash("D42", "privategroup"), "a D id Slack does not call a DM"),
        (_slack_slash("D42", "directmessage", team_id="T2"), "another workspace"),
        (_slack_slash("D42", "directmessage", is_ext_shared_channel="true"), "Slack Connect"),
        (_slack_slash("D42", ""), "no channel name"),
    ],
)
async def test_slack_native_permissions_anywhere_else_is_refused(monkeypatch, payload, why) -> None:
    assert await _slack_native(monkeypatch, payload) == chat_permissions.REFUSAL, why
    assert dict(chat_permissions._overrides.items()) == {}


def _discord_slash(channel_payload: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": 2,
        "id": "int-slash",
        "token": "tok",
        "application_id": "app",
        "channel_id": DISCORD_DM,
        "user": {"id": DISCORD_USER},
        "data": {
            "name": "permissions",
            "options": [{"name": "args", "type": 3, "value": "auto"}],
        },
        **extra,
    }
    if channel_payload is not None:
        data["channel"] = channel_payload
    return data


async def _discord_native(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> str:
    channel, _posts = _discord(monkeypatch)
    await channel._handle_interaction(data)
    msg = await channel.receive()
    assert msg.content.startswith("/permissions")
    return await _native_permissions(channel, "dc", msg)


async def test_discord_native_permissions_works_in_your_own_dm(monkeypatch) -> None:
    reply = await _discord_native(monkeypatch, _discord_slash({"id": DISCORD_DM, "type": 1}))

    assert "Session mode set to auto" in reply
    assert dict(chat_permissions._overrides.items()) == {DISCORD_KEY: "bypass"}


async def test_discord_native_permissions_works_in_the_bot_dm_context(monkeypatch) -> None:
    data = _discord_slash({"id": DISCORD_DM, "type": 1}, context=1)
    reply = await _discord_native(monkeypatch, data)

    assert "Session mode set to auto" in reply


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (_discord_slash({"id": DISCORD_DM, "type": 3}), "a group DM"),
        (
            _discord_slash({"id": "dm-with-a-friend", "type": 1}, context=2),
            "a DM between you and someone else, by a user-installed app",
        ),
        (_discord_slash({"id": DISCORD_DM, "type": 1}, context=0), "a guild context"),
        (_discord_slash(None), "no channel type at all"),
        (
            _discord_slash(
                {"id": "chan1", "type": 0},
                guild_id="g1",
                member={"user": {"id": DISCORD_USER}},
                user=None,
            ),
            "a guild channel",
        ),
        (
            _discord_slash({"id": DISCORD_DM, "type": 1}, user={"id": DISCORD_USER, "bot": True}),
            "a bot",
        ),
    ],
)
async def test_discord_native_permissions_anywhere_else_is_refused(monkeypatch, data, why) -> None:
    assert await _discord_native(monkeypatch, data) == chat_permissions.REFUSAL, why
    assert dict(chat_permissions._overrides.items()) == {}
