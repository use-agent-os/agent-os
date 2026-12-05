"""Your own DM's approval prompt while the command waits for it, on the real turn path.

The engine's tool batch (``ToolBatchExecutor``) waits for a pending approval inside the
turn and runs the call the moment it is answered. These tests drive that: a real
``TaskRuntime``, session store, approval queue, ``exec_command`` tool and the engine's
own tool batch, with the real adapters (only their HTTP calls are faked). The model's
part is scripted: "delete <file>" asks for ``rm <file>`` (on the warnlist) and
"rename <file>" for ``mv <file> <file>.bak`` (an ordinary command), and the turn's reply
says how the call ended.

The prompt must reach the chat while the turn waits, once; a press must let that same
turn go on without starting another; and a press counts only in the chat the prompt
was sent to.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.manager import ChannelManager
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import OutgoingMessage
from agentos.engine.approval_port import default_approval_waiter, wait_for_pending_approval
from agentos.engine.tool_batch import ToolBatchExecutor
from agentos.engine.tool_projection import _pending_approval_payload
from agentos.engine.types import ToolResultEvent
from agentos.gateway import approval_custody as custody
from agentos.gateway import channel_dispatch as dispatch
from agentos.gateway import chat_permissions
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.channel_dispatch import run_channel_dispatch
from agentos.gateway.routing import tool_context_from_envelope
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.gateway.task_runtime import TaskRuntime
from agentos.sandbox.integration import reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.dispatch import build_tool_handler

OWNER = 42
STRANGER = 99
GROUP = -100500
DM_KEY = f"agent:main:tg:direct:{OWNER}"
SLACK_TEAM = "T0OWN"
SLACK_OWNER = "U0OWNER"
SLACK_DM = "D0IM"
DC_OWNER = "222000000000000001"
DC_DM = "dm-1"
UNAUTHORIZED = "Unauthorized: Approval does not belong to this chat."


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


@pytest.fixture(autouse=True)
def _exec_env(monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    # Windows ships an empty default warnlist: pin one that warns on rm.
    warn_rm = shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"])
    monkeypatch.setattr(shell_policy, "_policy", warn_rm)
    elevate = shell._elevate_current_call.set(False)
    entries = [
        SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=[str(OWNER)]),
        SimpleNamespace(name="slack", type="slack", enabled=True, setup_approvers=[SLACK_OWNER]),
        SimpleNamespace(name="dc", type="discord", enabled=True, setup_approvers=[DC_OWNER]),
    ]
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )
    yield
    shell._elevate_current_call.reset(elevate)
    chat_permissions.forget_session(DM_KEY)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


class _EngineModel:
    """The agent loop's tool step, run by the engine's own ``ToolBatchExecutor``.

    Like ``Agent`` it hands every event to the turn's stream sink and, on a pending
    approval, waits for it inside the turn, then retries the call with the approval id.
    """

    def __init__(self, manager: SessionManager, workspace: Path) -> None:
        self.manager = manager
        self.workspace = workspace
        #: Per turn: (message, the statuses of the tool results it saw, in order).
        self.turns: list[tuple[str, list[str]]] = []
        self.waits = 0
        self.waiting = asyncio.Event()
        self.approval_wait = 10.0

    async def __call__(self, run: Any) -> None:
        # What boot.dispatch_task_runtime_turn builds for a channel turn.
        ctx = tool_context_from_envelope(
            run.envelope,
            owner_dm_mode="on",
            default_elevated="bypass",
            workspace_dir=str(self.workspace),
        )
        ctx.task_id = run.task_id
        statuses: list[str] = []
        self.turns.append((run.message, statuses))
        verb, _, target = run.message.strip().partition(" ")
        target = target.strip()
        if verb not in ("delete", "rename") or not target:
            await self.manager.append_message(run.session_key, role="assistant", content="OK.")
            return
        command = f"rm {target}" if verb == "delete" else f"mv {target} {target}.bak"
        loop = asyncio.get_running_loop()

        async def _project(result: Any, **_: Any) -> Any:
            return result

        async def _wait(payload: dict[str, Any], *, timeout: float) -> None:
            self.waits += 1
            self.waiting.set()
            await wait_for_pending_approval(default_approval_waiter(), payload, timeout=timeout)

        batch = ToolBatchExecutor(
            execute=build_tool_handler(get_default_registry(), ctx),
            project=_project,
            timeout_for=lambda _call: 30.0,
            spec_for=lambda _name: None,
            deadline=loop.time() + 30.0,
            iteration_timeout=30.0,
            session_key=run.session_key,
            approval_wait_timeout=self.approval_wait,
            pending_approval=_pending_approval_payload,
            wait_for_approval=_wait,
            clock=loop.time,
        )
        call = ToolCall(
            tool_use_id=f"call-{len(self.turns)}",
            tool_name="exec_command",
            arguments={"command": command},
        )
        async for event in batch.run([call]):
            if isinstance(event, ToolResultEvent):
                statuses.append(_status(event.result))
            if run.stream_event_sink is not None:
                await run.stream_event_sink(event)
        reply = f"EXEC-RESULT: {statuses[-1] if statuses else 'none'}"
        await self.manager.append_message(run.session_key, role="assistant", content=reply)


def _status(content: Any) -> str:
    try:
        payload = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return "ran"  # the command's own output
    return str(payload.get("status") or "ran") if isinstance(payload, dict) else "ran"


async def _until(predicate: Callable[[], bool], what: str, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.01)


async def _gateway(
    storage: SessionStorage, tmp_path: Path, channel: Any, *, prefix: str
) -> SimpleNamespace:
    manager = SessionManager(storage, inject_time_prefix=False)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for name in ("a.txt", "b.txt"):
        (workspace / name).write_text("x")
    model = _EngineModel(manager, workspace)
    runtime = TaskRuntime(
        storage=storage, turn_handler=model, max_concurrency=1, running_heartbeat_interval_s=None
    )
    config = SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="on", default_mode="bypass"))
    loop = asyncio.create_task(
        run_channel_dispatch(
            channel,
            turn_runner=None,
            session_manager=manager,
            session_key_builder=lambda m: ChannelManager._build_session_key(prefix, m),
            session_prefix=prefix,
            task_runtime=runtime,
            config=config,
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


async def _settled(gw: Any, turns: int) -> None:
    """Wait for *turns* turns to have ended, then make sure no other one starts."""
    await _until(lambda: len(gw.model.turns) >= turns, f"{turns} turn(s)")
    for task in await gw.runtime.list():
        await gw.runtime.wait(task.task_id, timeout=10)
    await asyncio.sleep(0.2)  # a press that queued a message would have started a turn
    assert len(gw.model.turns) == turns, gw.model.turns
    assert gw.channel._queue.qsize() == 0


# ── Telegram ─────────────────────────────────────────────────────────────────


class _Telegram(TelegramChannel):
    """The real adapter; its Bot API calls are recorded and answered like Telegram does."""

    def __init__(self, *, streaming: bool = False) -> None:
        super().__init__(TelegramChannelConfig(name="tg", token="123:dummy"))
        if not streaming:
            self.STREAM_UPDATE_STRATEGY = "final_only"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._next_id = 100

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        # Everyone here is paired: this is about who is *you*, not who may write.
        return SimpleNamespace(admit=True, reason="dm_admitted", admission=None)

    async def _api(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, dict(payload or {})))
        self._next_id += 1
        return {"message_id": self._next_id, "chat": {"id": (payload or {}).get("chat_id")}}

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [payload for name, payload in self.calls if name == method]

    def texts(self) -> list[str]:
        """Every message text the chat shows: sent, or edited into a streamed message."""
        return [str(p.get("text")) for p in self.sent() + self.sent("editMessageText")]

    def buttons(self) -> list[dict[str, Any]]:
        return [p for p in self.sent() if p.get("reply_markup")]

    def refusals(self) -> list[str]:
        return [str(p.get("text")) for p in self.sent("answerCallbackQuery") if p.get("show_alert")]


def _update(sender: int, text: str, message_id: int, *, chat: int | None = None) -> dict:
    chat_id = sender if chat is None else chat
    chat_type = "private" if chat is None else "supergroup"
    return {
        "update_id": message_id,
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": sender, "is_bot": False, "first_name": "Dummy"},
            "text": text,
        },
    }


def _callback(prompt: dict[str, Any], action: str) -> str:
    return next(
        button["callback_data"]
        for row in prompt["reply_markup"]["inline_keyboard"]
        for button in row
        if button["callback_data"].startswith(f"{action}:")
    )


def _press(prompt: dict[str, Any], action: str, *, sender: int = OWNER, chat: int = OWNER) -> dict:
    return {
        "id": "cb-1",
        "data": _callback(prompt, action),
        "from": {"id": sender, "is_bot": False},
        "message": {
            "message_id": 555,
            "chat": {"id": chat, "type": "private" if chat == sender else "supergroup"},
            # Telegram hands a message back as plain text.
            "text": html.unescape(re.sub(r"<[^>]+>", "", prompt["text"])),
        },
    }


async def _prompted_while_waiting(gw: Any) -> dict[str, Any]:
    """The prompt, sent while the turn is still waiting for it."""
    await _until(gw.model.waiting.is_set, "the turn to wait for the approval")
    await _until(lambda: bool(gw.channel.buttons()), "the approval prompt")
    assert len(gw.model.turns) == 1 and gw.model.turns[0][1] == ["approval_required"]
    (task,) = await gw.runtime.list()
    assert task.status == "running"  # the same turn is still waiting
    return gw.channel.buttons()[0]


@pytest.mark.parametrize("streaming", [True, False], ids=["streaming", "non-streaming"])
async def test_approve_runs_the_command_in_the_same_turn(
    storage: SessionStorage, tmp_path: Path, streaming: bool
) -> None:
    gw = await _gateway(storage, tmp_path, _Telegram(streaming=streaming), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)
        assert prompt["chat_id"] == str(OWNER)
        assert "rm a.txt" in prompt["text"]
        assert (gw.workspace / "a.txt").exists()

        await channel._handle_telegram_callback(_press(prompt, "approve"))

        await _settled(gw, turns=1)
        assert not (gw.workspace / "a.txt").exists()
        assert gw.model.turns == [("delete a.txt", ["approval_required", "ran"])]
        await _until(lambda: any("EXEC-RESULT: ran" in t for t in channel.texts()), "reply")
        assert len(channel.buttons()) == 1  # exactly one prompt, also after the turn
        assert get_approval_queue().list_pending("exec") == []
    finally:
        await _stop(gw)


async def test_deny_keeps_the_file_and_the_same_turn_says_so(
    storage: SessionStorage, tmp_path: Path
) -> None:
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)

        await channel._handle_telegram_callback(_press(prompt, "deny"))

        await _settled(gw, turns=1)
        assert (gw.workspace / "a.txt").exists()
        assert gw.model.turns == [("delete a.txt", ["approval_required", "approval_denied"])]
        await _until(
            lambda: any("EXEC-RESULT: approval_denied" in t for t in channel.texts()), "reply"
        )
        assert len(channel.buttons()) == 1
    finally:
        await _stop(gw)


async def test_allow_for_this_session_runs_it_then_ordinary_commands_do_not_ask(
    storage: SessionStorage, tmp_path: Path
) -> None:
    """The button sets the session to Auto: ordinary commands stop asking, and a
    command on the warnlist (``rm``) still asks, as Auto does everywhere."""
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)
        approval_id = _callback(prompt, "allow_session").partition(":")[2]
        assert approval_id in custody._OWNER_DM_PROMPTS  # recorded when it was sent

        await channel._handle_telegram_callback(_press(prompt, "allow_session"))

        await _settled(gw, turns=1)
        assert channel.refusals() == []
        assert not (gw.workspace / "a.txt").exists()
        assert chat_permissions.session_mode(DM_KEY) == "bypass"

        channel.enqueue(channel.parse_incoming(_update(OWNER, "rename b.txt", 2)))
        await _settled(gw, turns=2)
        assert not (gw.workspace / "b.txt").exists()
        assert (gw.workspace / "b.txt.bak").exists()
        assert gw.model.turns[1] == ("rename b.txt", ["ran"])
        assert gw.model.waits == 1
        assert len(channel.buttons()) == 1  # the second command asked nothing

        # Auto still asks before a warned command; nothing runs until it is answered.
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete b.txt.bak", 3)))
        await _until(lambda: len(channel.buttons()) == 2, "the prompt for the warned command")
        await _until(lambda: gw.model.waits == 2, "the turn to wait for the approval")
        assert (gw.workspace / "b.txt.bak").exists()
        await channel._handle_telegram_callback(_press(channel.buttons()[1], "deny"))
        await _settled(gw, turns=3)
        assert gw.model.turns[2] == (
            "delete b.txt.bak",
            ["approval_required", "approval_denied"],
        )
        assert (gw.workspace / "b.txt.bak").exists()
    finally:
        await _stop(gw)


async def test_when_the_wait_runs_out_a_late_press_still_reaches_the_chat(
    storage: SessionStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing waits any more: the press is passed on as a message, as before."""
    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 0.2)
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    gw.model.approval_wait = 0.2
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)

        await _settled(gw, turns=1)
        assert gw.model.turns == [("delete a.txt", ["approval_required", "approval_pending"])]
        assert len(channel.buttons()) == 1  # the end of the turn sent no second prompt
        assert (gw.workspace / "a.txt").exists()

        await channel._handle_telegram_callback(_press(prompt, "approve"))

        await _settled(gw, turns=2)
        assert gw.model.turns[1][0] == "Approve"
        assert get_approval_queue().get(_callback(prompt, "approve")[8:]).approved
    finally:
        await _stop(gw)


class _FlakyTelegram(_Telegram):
    """Telegram whose first *failures* approval prompt sends fail, like a 502 would."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures
        self.failed = 0

    async def _api(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        text = str((payload or {}).get("text") or "")
        if method == "sendMessage" and "requires human approval" in text and self.failures:
            self.failures -= 1
            self.failed += 1
            raise RuntimeError("Bad Gateway")
        return await super()._api(method, payload)


async def test_a_prompt_whose_send_failed_is_sent_again_while_the_turn_waits(
    storage: SessionStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Buttons and the plain-text fallback both fail; the prompt goes out shortly after."""
    monkeypatch.setattr(dispatch._RuntimeApprovalPrompts, "RETRY_DELAY_S", 0.05)
    gw = await _gateway(storage, tmp_path, _FlakyTelegram(failures=2), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)
        assert channel.failed == 2

        await channel._handle_telegram_callback(_press(prompt, "approve"))

        await _settled(gw, turns=1)
        assert not (gw.workspace / "a.txt").exists()
        assert gw.model.turns == [("delete a.txt", ["approval_required", "ran"])]
        assert len(channel.buttons()) == 1  # exactly one prompt, also after the turn
    finally:
        await _stop(gw)


async def test_a_prompt_that_still_could_not_be_sent_goes_out_by_the_end_of_the_turn(
    storage: SessionStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every try during the turn fails; the end of the turn sends it, once."""
    monkeypatch.setattr(dispatch._RuntimeApprovalPrompts, "RETRY_DELAY_S", 30.0)
    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 0.2)
    # Two failed sends for the first event, two for the call's retry event.
    gw = await _gateway(storage, tmp_path, _FlakyTelegram(failures=4), prefix="tg")
    gw.model.approval_wait = 0.2
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))

        await _settled(gw, turns=1)
        assert gw.model.turns == [("delete a.txt", ["approval_required", "approval_pending"])]
        await _until(lambda: bool(channel.buttons()), "the approval prompt")
        assert channel.failed == 4
        assert len(channel.buttons()) == 1
        assert (gw.workspace / "a.txt").exists()
    finally:
        await _stop(gw)


async def test_a_press_from_another_chat_is_refused(
    storage: SessionStorage, tmp_path: Path
) -> None:
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)
        approval_id = _callback(prompt, "approve").partition(":")[2]

        # You, pressing a keyboard carrying your DM's approval id in a group.
        await channel._handle_telegram_callback(_press(prompt, "approve", chat=GROUP))

        assert channel.refusals() == [UNAUTHORIZED]
        assert not get_approval_queue().get(approval_id).resolved
        assert (gw.workspace / "a.txt").exists()

        await channel._handle_telegram_callback(_press(prompt, "approve"))
        await _settled(gw, turns=1)
        assert not (gw.workspace / "a.txt").exists()
    finally:
        await _stop(gw)


@pytest.mark.parametrize("who", ["stranger", "owner-in-group"])
async def test_a_turn_that_is_not_your_dm_gets_no_prompt(
    storage: SessionStorage, tmp_path: Path, who: str
) -> None:
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    channel = gw.channel
    update = (
        _update(STRANGER, "delete a.txt", 1)
        if who == "stranger"
        else _update(OWNER, "delete a.txt", 1, chat=GROUP)
    )
    try:
        channel.enqueue(channel.parse_incoming(update))
        await _settled(gw, turns=1)

        assert gw.model.waits == 0
        assert channel.buttons() == []
        assert get_approval_queue().list_pending("exec") == []
        assert (gw.workspace / "a.txt").exists()
    finally:
        await _stop(gw)


async def test_allow_for_this_session_with_no_prompt_on_record_says_the_prompt_is_gone(
    storage: SessionStorage, tmp_path: Path
) -> None:
    """A prompt from before a restart: the owner is told so, not that they are not the owner."""
    gw = await _gateway(storage, tmp_path, _Telegram(), prefix="tg")
    channel = gw.channel
    try:
        channel.enqueue(channel.parse_incoming(_update(OWNER, "delete a.txt", 1)))
        prompt = await _prompted_while_waiting(gw)
        approval_id = _callback(prompt, "allow_session").partition(":")[2]
        custody._OWNER_DM_PROMPTS.pop(approval_id)  # the record is gone

        await channel._handle_telegram_callback(_press(prompt, "allow_session"))

        assert channel.refusals() == ["This prompt is no longer active."]
        assert chat_permissions.session_mode(DM_KEY) is None
        await channel._handle_telegram_callback(_press(prompt, "approve"))
        await _settled(gw, turns=1)
    finally:
        await _stop(gw)


# ── Slack and Discord: a press lets the waiting turn go on, and starts nothing ──


class _Slack(SlackChannel):
    def __init__(self) -> None:
        super().__init__(token="xoxb-dummy", slack_channel_id="C0ANY", name="slack")
        self.team_id = SLACK_TEAM
        self.STREAM_UPDATE_STRATEGY = "final_only"
        self.outgoing: list[OutgoingMessage] = []

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, reason="dm_admitted", admission=None)

    async def send(self, message: OutgoingMessage) -> Any:
        self.outgoing.append(message)
        return None

    def buttons(self) -> list[OutgoingMessage]:
        return [m for m in self.outgoing if (m.metadata or {}).get("blocks")]

    def message(self, text: str) -> Any:
        self._ingest_event_callback(
            {
                "type": "event_callback",
                "team_id": SLACK_TEAM,
                "event": {
                    "type": "message",
                    "user": SLACK_OWNER,
                    "channel": SLACK_DM,
                    "channel_type": "im",
                    "text": text,
                    "ts": "1.0",
                    "team": SLACK_TEAM,
                },
            }
        )

    async def press(self, prompt: OutgoingMessage, chat: str = SLACK_DM) -> list[str]:
        actions = next(b for b in prompt.metadata["blocks"] if b.get("type") == "actions")
        value = next(e["value"] for e in actions["elements"] if e["value"].startswith("approve:"))
        shown: list[str] = []

        async def post(_url: str, json: dict | None = None, **_kw: Any) -> Any:
            shown.append((json or {}).get("text", ""))
            return SimpleNamespace(raise_for_status=lambda: None)

        with patch("httpx.AsyncClient.post", side_effect=post):
            await self._handle_slack_interactive(
                {
                    "type": "block_actions",
                    "user": {"id": SLACK_OWNER, "team_id": SLACK_TEAM},
                    "channel": {"id": chat},
                    "team": {"id": SLACK_TEAM},
                    "response_url": "https://hooks.slack.test/x",
                    "message": {"text": "?", "blocks": []},
                    "actions": [{"value": value}],
                }
            )
        return shown


class _Discord(DiscordChannel):
    def __init__(self) -> None:
        super().__init__(DiscordChannelConfig(token="dummy", name="dc"))
        self._channel_types[DC_DM] = 1
        self.STREAM_UPDATE_STRATEGY = "final_only"
        self.outgoing: list[OutgoingMessage] = []
        self.shown: list[str] = []

        async def post(_path: str, json: dict | None = None, **_kw: Any) -> Any:
            self.shown.append(str(((json or {}).get("data") or {}).get("content", "")))
            return SimpleNamespace(raise_for_status=lambda: None)

        self._get_client = lambda: AsyncMock(post=post)  # type: ignore[method-assign]

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, reason="dm_admitted", admission=None)

    async def send(self, message: OutgoingMessage) -> Any:
        self.outgoing.append(message)
        return None

    def buttons(self) -> list[OutgoingMessage]:
        return [m for m in self.outgoing if (m.metadata or {}).get("components")]

    async def message(self, text: str) -> None:
        await self._handle_dispatch(
            "MESSAGE_CREATE",
            {"id": "m1", "channel_id": DC_DM, "author": {"id": DC_OWNER}, "content": text},
        )

    async def press(self, prompt: OutgoingMessage, chat: str = DC_DM) -> list[str]:
        row = prompt.metadata["components"][0]["components"]
        custom_id = next(c["custom_id"] for c in row if c["custom_id"].startswith("approve:"))
        before = len(self.shown)
        data: dict[str, Any] = {
            "type": 3,
            "id": f"int-{chat}",
            "token": "tok",
            "channel_id": chat,
            "user": {"id": DC_OWNER},
            "message": {"content": "?"},
            "data": {"custom_id": custom_id},
        }
        if chat == DC_DM:
            data["channel"] = {"id": DC_DM, "type": 1}
        else:
            data["guild_id"] = "g1"
            data["member"] = {"user": {"id": DC_OWNER}}
        await self._handle_discord_component_interaction(data)
        return self.shown[before:]


@pytest.mark.parametrize("kind", ["slack", "discord"])
async def test_a_press_lets_the_waiting_turn_go_on_and_starts_no_other(
    storage: SessionStorage, tmp_path: Path, kind: str
) -> None:
    channel: Any = _Slack() if kind == "slack" else _Discord()
    gw = await _gateway(storage, tmp_path, channel, prefix=kind if kind == "slack" else "dc")
    other_chat = "C0PUB" if kind == "slack" else "guild-chan"
    try:
        sent = channel.message("delete a.txt")
        if asyncio.iscoroutine(sent):
            await sent
        await _until(gw.model.waiting.is_set, "the turn to wait for the approval")
        await _until(lambda: bool(channel.buttons()), "the approval prompt")
        prompt = channel.buttons()[0]
        assert "rm a.txt" in prompt.content

        # From another chat the press is refused, and the turn keeps waiting.
        assert await channel.press(prompt, chat=other_chat) == [UNAUTHORIZED]
        assert (gw.workspace / "a.txt").exists()

        assert UNAUTHORIZED not in await channel.press(prompt)

        await _settled(gw, turns=1)
        assert not (gw.workspace / "a.txt").exists()
        assert gw.model.turns == [("delete a.txt", ["approval_required", "ran"])]
        assert len(channel.buttons()) == 1
    finally:
        await _stop(gw)
