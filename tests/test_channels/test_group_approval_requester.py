"""#4100: in a group chat only the requester (or a setup approver) may press Approve / Deny."""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import IncomingMessage, OutgoingMessage
from agentos.gateway import approval_custody
from agentos.gateway.approval_channel_relay import ChannelApprovalRelay
from agentos.gateway.approval_custody import channel_custody, child_requester
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.channel_dispatch import (
    _deliver_channel_approval_prompt,
    _should_skip_unmentioned,
)
from agentos.gateway.routing import (
    build_channel_route_envelope,
    tool_context_from_envelope,
    without_operator_origin,
)
from agentos.gateway.setup_channels import SetupChannelApprovals, set_setup_channel_approvals
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import TurnRequester, current_tool_context
from tests.test_tools.test_sessions_spawn_regressions import (
    _ConfigurableConfig,
    _LegacyManagerNoRegistry,
    _StubTaskRuntime,
)

ALICE = "1001"  # asked
BOB = "1002"  # admitted member, did not ask
CAROL = "1003"  # setup approver
GROUP_KEY = {
    "telegram": "agent:main:telegram:group:-100",
    "slack": "agent:main:slack:channel:C1",
    "discord": "agent:main:discord:channel:chan1",
}
GROUP_CHAT = {"telegram": "-100", "slack": "C1", "discord": "chan1"}
PENDING = {"approval_id": "", "command": "rm -rf /tmp/x", "tool_name": "shell"}
PLATFORMS = ["telegram", "slack", "discord"]


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    reset_approval_queue()
    approval_custody._CHILD_REQUESTERS.clear()
    approval_custody._PROMPT_REQUESTERS.clear()
    yield
    set_setup_channel_approvals(None)
    reset_approval_queue()
    sessions_tool.set_session_manager(None)
    sessions_tool.set_task_runtime(None)
    sessions_tool.set_gateway_config(None)
    sessions_tool._spawn_locks.clear()


def _approvers(**by_channel: list[str]) -> None:
    entries = [
        SimpleNamespace(name=name, type=name, enabled=True, setup_approvers=ids)
        for name, ids in by_channel.items()
    ]
    cfg = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    set_setup_channel_approvals(SetupChannelApprovals(lambda: cfg, lambda name: None))


def _channel(kind: str) -> Any:
    admit = SimpleNamespace(admit=True)
    if kind == "telegram":
        channel: Any = TelegramChannel(TelegramChannelConfig(token="t"))
    elif kind == "slack":
        channel = SlackChannel(token="xoxb-t", slack_channel_id="C1")
    else:
        channel = DiscordChannel(DiscordChannelConfig(token="t"))
    channel.evaluate_access = lambda *a, **k: admit
    return channel


def _sent(channel: Any) -> list[OutgoingMessage]:
    sent: list[OutgoingMessage] = []

    async def send(message: OutgoingMessage) -> None:
        sent.append(message)

    channel.send = send
    return sent


def _request(kind: str, *, dm: bool = False, sender: str = ALICE) -> str:
    key = f"agent:main:{kind}:direct:{sender}" if dm else GROUP_KEY[kind]
    return get_approval_queue().request("exec", {"argv": ["sh"], "sessionKey": key})


async def _prompt(
    kind: str, approval_id: str, *, sender: str = ALICE, dm: bool = False
) -> tuple[list[OutgoingMessage], Any]:
    channel = _channel(kind)
    sent = _sent(channel)
    # The DM's own chat: the one :func:`_press` presses from.
    dm_chat = {"telegram": sender, "slack": "D9"}.get(kind, "dm1")
    chat = dm_chat if dm else GROUP_CHAT[kind]
    key = f"agent:main:{kind}:direct:{sender}" if dm else GROUP_KEY[kind]
    inbound = IncomingMessage(
        sender_id=sender,
        channel_id=chat,
        content="run it",
        metadata={"is_group": not dm, "sender_display_name": "Alice <@everyone> *Smith*"},
    )
    await _deliver_channel_approval_prompt(
        channel, inbound, {**PENDING, "approval_id": approval_id}, key
    )
    return sent, channel


async def _press(
    kind: str,
    approval_id: str,
    sender: str,
    *,
    dm: bool = False,
    approve: bool = True,
) -> str | None:
    """Press a button the way the platform delivers it; return the refusal shown, if any."""
    channel = _channel(kind)
    act = f"{'approve' if approve else 'deny'}:{approval_id}"
    shown: list[str] = []
    if kind == "telegram":
        chat = {"id": int(sender), "type": "private"} if dm else {"id": -100, "type": "supergroup"}

        async def api(method: str, payload: dict | None = None) -> Any:
            if method == "answerCallbackQuery" and (payload or {}).get("text"):
                shown.append(payload["text"])  # type: ignore[index]
            return True

        channel._api = api
        await channel._handle_telegram_callback(
            {
                "id": "cb",
                "from": {"id": int(sender)},
                "message": {"message_id": 1, "chat": chat, "text": "?"},
                "data": act,
            }
        )
    elif kind == "slack":

        async def post(url: str, json: dict | None = None, **kw: Any) -> Any:
            shown.append((json or {}).get("text", ""))
            return SimpleNamespace(raise_for_status=lambda: None)

        with patch("httpx.AsyncClient.post", side_effect=post):
            await channel._handle_slack_interactive(
                {
                    "user": {"id": sender},
                    "channel": {"id": "D9" if dm else "C1"},
                    "response_url": "https://hooks.slack.test/x",
                    "message": {"text": "?", "blocks": []},
                    "actions": [{"value": act}],
                }
            )
    else:

        async def dpost(path: str, json: dict | None = None, **kw: Any) -> Any:
            shown.append((json or {}).get("data", {}).get("content", ""))
            return SimpleNamespace(raise_for_status=lambda: None)

        channel._get_client = lambda: AsyncMock(post=dpost)
        data = {
            "id": "i",
            "token": "tk",
            "channel_id": "dm1" if dm else "chan1",
            "user": {"id": sender},
            "message": {"content": "?"},
            "data": {"custom_id": act},
        }
        if not dm:
            data["guild_id"] = "g1"
        else:
            data["channel"] = {"id": "dm1", "type": 1}
        await channel._handle_discord_component_interaction(data)
    refusals = [t for t in shown if t.startswith(("Only", "Unauthorized"))]
    return refusals[0] if refusals else None


def _resolved(approval_id: str) -> bool:
    return bool(get_approval_queue().get(approval_id).resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_requester_may_decide_in_a_group(kind: str) -> None:
    _approvers()
    approval_id = _request(kind)
    await _prompt(kind, approval_id)
    assert await _press(kind, approval_id, ALICE) is None
    assert _resolved(approval_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_another_admitted_member_is_refused_and_the_approval_stays_pending(
    kind: str,
) -> None:
    _approvers()
    approval_id = _request(kind)
    await _prompt(kind, approval_id)
    refusal = await _press(kind, approval_id, BOB)
    assert refusal == "Only Alice everyone Smith can approve this."
    assert not _resolved(approval_id)
    assert await _press(kind, approval_id, ALICE) is None
    assert _resolved(approval_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_a_setup_approver_may_decide_in_a_group(kind: str) -> None:
    _approvers(**{kind: [CAROL]})
    approval_id = _request(kind)
    await _prompt(kind, approval_id)
    assert await _press(kind, approval_id, CAROL, approve=False) is None
    assert _resolved(approval_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_direct_messages_are_unchanged(kind: str) -> None:
    _approvers()
    approval_id = _request(kind, dm=True)
    sent, _ = await _prompt(kind, approval_id, dm=True)
    assert "Only" not in sent[0].content
    assert await _press(kind, approval_id, ALICE, dm=True) is None
    assert _resolved(approval_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_group_prompt_names_who_can_approve_without_markup_or_mentions(kind: str) -> None:
    _approvers()
    sent, _ = await _prompt(kind, _request(kind))
    note = "Only Alice everyone Smith can approve this."
    assert sent[0].content.endswith(note)
    assert "<@" not in sent[0].content and "*Smith*" not in sent[0].content
    meta = sent[0].metadata
    assert "reply_markup" in meta or "blocks" in meta or "components" in meta


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PLATFORMS)
async def test_no_requester_and_no_approvers_shows_no_buttons_and_points_to_the_console(
    kind: str,
) -> None:
    _approvers()
    channel = _channel(kind)
    sent = _sent(channel)
    cron = IncomingMessage(sender_id="", channel_id=GROUP_CHAT[kind], content="")
    await _deliver_channel_approval_prompt(
        channel, cron, {**PENDING, "approval_id": "a1"}, GROUP_KEY[kind]
    )
    assert "console" in sent[0].content
    assert not {"reply_markup", "blocks", "components"} & set(sent[0].metadata)


@pytest.mark.asyncio
async def test_no_requester_with_approvers_keeps_buttons_for_approvers_only() -> None:
    _approvers(telegram=[CAROL])
    approval_id = _request("telegram")
    channel = _channel("telegram")
    sent = _sent(channel)
    cron = IncomingMessage(sender_id="", channel_id="-100", content="")
    await _deliver_channel_approval_prompt(
        channel, cron, {**PENDING, "approval_id": approval_id}, GROUP_KEY["telegram"]
    )
    assert "reply_markup" in sent[0].metadata
    assert "setup approver" in sent[0].content
    assert await _press("telegram", approval_id, ALICE) is not None
    assert not _resolved(approval_id)
    assert await _press("telegram", approval_id, CAROL) is None
    assert _resolved(approval_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [{"id": "gdm1", "type": 3}, None])
async def test_discord_press_without_a_guild_is_a_dm_only_when_discord_says_so(
    channel: dict[str, Any] | None,
) -> None:
    # A group DM (type 3) or an interaction that names no channel is not one-to-one.
    _approvers()
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["sh"], "sessionKey": "agent:main:discord:group:gdm1"}
    )
    approval_custody.record_prompt_requester(approval_id, TurnRequester(ALICE, "Alice"))
    shown: list[str] = []

    async def dpost(path: str, json: dict | None = None, **kw: Any) -> Any:
        shown.append((json or {}).get("data", {}).get("content", ""))
        return SimpleNamespace(raise_for_status=lambda: None)

    discord = _channel("discord")
    discord._get_client = lambda: AsyncMock(post=dpost)
    data: dict[str, Any] = {
        "id": "i",
        "token": "tk",
        "channel_id": "gdm1",
        "user": {"id": BOB},
        "message": {"content": "?"},
        "data": {"custom_id": f"approve:{approval_id}"},
    }
    if channel is not None:
        data["channel"] = channel
    await discord._handle_discord_component_interaction(data)
    assert "Only Alice can approve this." in shown
    assert not _resolved(approval_id)


# -- relayed child prompts: the requester is fixed when the child is spawned ------------------


def _said(sender: str, name: str, chat: str = "-100") -> IncomingMessage:
    return IncomingMessage(
        sender_id=sender,
        channel_id=chat,
        content="go",
        metadata={"is_group": True, "sender_display_name": name},
    )


def _admit(msg: IncomingMessage, sender_ids: frozenset[str] | None = None) -> Any:
    """A group message admitted the way dispatch admits it; returns its route."""
    key = GROUP_KEY["telegram"]
    route = build_channel_route_envelope(msg, session_key=key, session_prefix="telegram")
    assert not _should_skip_unmentioned(
        _channel("telegram"), msg, key, route, sender_ids=sender_ids
    )
    return route


async def _spawn_from(route: Any, parent_key: str | None = None) -> str:
    """``sessions_spawn`` run inside the turn *route* started; returns the child key."""
    sessions_tool.set_gateway_config(_ConfigurableConfig())
    sessions_tool.set_session_manager(_LegacyManagerNoRegistry())
    sessions_tool.set_task_runtime(_StubTaskRuntime())
    ctx = tool_context_from_envelope(route)
    if parent_key is not None:
        ctx.session_key = parent_key
    token = current_tool_context.set(ctx)
    try:
        out = await sessions_tool.sessions_spawn(task="push the branch")
    finally:
        current_tool_context.reset(token)
    return str(json.loads(out)["session_key"])


async def _relay(child: str, *ancestors: str) -> tuple[list[OutgoingMessage], Any]:
    channel = _channel("telegram")
    sent = _sent(channel)
    relay = ChannelApprovalRelay(
        lambda: SimpleNamespace(get=lambda name: channel), index_ref=lambda: None
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["git", "push"], "sessionKey": child}
    )
    entry = get_approval_queue().get(approval_id)
    entry = SimpleNamespace(
        approval_id=approval_id,
        params=entry.params,
        audience_session_keys=(child, *ancestors),
        namespace="exec",
    )
    relay.on_requested(entry)
    await relay.drain()
    return sent, entry


def _may(entry: Any, sender: str) -> bool:
    kwargs = {"channel_name": "telegram", "chat_id": "-100", "index": None, "is_dm": False}
    return channel_custody(entry, sender_id=sender, **kwargs).allowed  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_relayed_child_prompt_belongs_to_who_spawned_it_not_who_spoke_last() -> None:
    _approvers()
    parent = GROUP_KEY["telegram"]
    child = await _spawn_from(_admit(_said(ALICE, "Alice")))
    _admit(_said(BOB, "Bob"))  # Bob speaks in the same group after the spawn
    sent, entry = await _relay(child, parent)
    assert sent[0].content.endswith("Only Alice can approve this.")
    assert "reply_markup" in sent[0].metadata
    assert not _may(entry, BOB)
    assert _may(entry, ALICE)


@pytest.mark.asyncio
async def test_a_nested_child_inherits_its_parent_childs_requester() -> None:
    _approvers()
    parent = GROUP_KEY["telegram"]
    child = await _spawn_from(_admit(_said(ALICE, "Alice")))
    # The child's own turn carries no channel requester; its spawn inherits the record.
    grandchild = await _spawn_from(without_operator_origin(_admit(_said(BOB, "Bob"))), child)
    sent, entry = await _relay(grandchild, child, parent)
    assert sent[0].content.endswith("Only Alice can approve this.")
    assert not _may(entry, BOB)
    assert _may(entry, ALICE)


@pytest.mark.asyncio
async def test_no_spawn_record_leaves_a_relayed_prompt_to_setup_approvers() -> None:
    # A restart since the spawn: nothing on record for the child.
    _approvers(telegram=[CAROL])
    child = await _spawn_from(_admit(_said(ALICE, "Alice")))
    approval_custody._CHILD_REQUESTERS.clear()
    sent, entry = await _relay(child, GROUP_KEY["telegram"])
    assert "setup approver" in sent[0].content
    assert "reply_markup" in sent[0].metadata
    assert not _may(entry, ALICE)
    assert _may(entry, CAROL)


@pytest.mark.asyncio
async def test_no_spawn_record_and_no_approvers_shows_no_buttons() -> None:
    _approvers()
    sent, _ = await _relay("agent:main:subagent:gone", GROUP_KEY["telegram"])
    assert "console" in sent[0].content
    assert "reply_markup" not in sent[0].metadata


@pytest.mark.asyncio
async def test_a_spawn_from_a_turn_with_no_one_sender_records_no_requester() -> None:
    _approvers()
    merged = _admit(_said(ALICE, "Alice"), sender_ids=frozenset({ALICE, BOB}))
    assert merged.runtime_state.requester is None
    child = await _spawn_from(merged)
    assert child in approval_custody._CHILD_REQUESTERS
    assert child_requester(child) is None
    derived = await _spawn_from(without_operator_origin(_admit(_said(ALICE, "Alice"))))
    assert child_requester(derived) is None


def test_admission_records_the_one_sender_on_the_route_and_its_tool_context() -> None:
    route = _admit(_said(ALICE, "Alice"))
    expected = TurnRequester(sender_id=ALICE, name="Alice", is_dm=False)
    assert route.runtime_state.requester == expected
    assert tool_context_from_envelope(route).requester == expected
    assert without_operator_origin(route).runtime_state.requester is None


@pytest.mark.asyncio
async def test_an_acp_spawn_records_the_requester(tmp_path: Any, monkeypatch: Any) -> None:
    import dataclasses
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "test_acp"))
    from acp_s_harness import acp_rig

    alice = TurnRequester(sender_id=ALICE, name="Alice")
    async with acp_rig(tmp_path) as rig:
        token = current_tool_context.set(dataclasses.replace(rig.ctx(), requester=alice))
        try:
            out = await sessions_tool.sessions_spawn(
                runtime="acp", task="write tests", acp_agent="codex"
            )
        finally:
            current_tool_context.reset(token)
        assert child_requester(json.loads(out)["session_key"]) == alice


def test_spawn_records_are_bounded() -> None:
    for i in range(approval_custody._MAX_RECORDS + 10):
        approval_custody.note_child_requester(f"k{i}", "agent:main:main", None)
    assert len(approval_custody._CHILD_REQUESTERS) == approval_custody._MAX_RECORDS
