"""Each adapter proves a one-to-one direct message itself (``DIRECT_1TO1_METADATA_KEY``).

``is_group: False`` is not that proof: a Slack multi-person DM, an uncached Discord
channel and an unknown Telegram chat type all read as not a group. Only a message the
platform shows is a one-to-one chat with a person in the bot's own workspace carries
the key, and only such a message can be your own direct message
(``agentos.tools.authority.owner_dm``). Absent means unproven.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.session.keys import DmScope, build_direct_key

TEAM = "T0OWN"
OTHER_TEAM = "T0OTHER"
SLACK_USER = "U0OWNER"
TG_USER = 42
DC_USER = "222000000000000001"


def _proven(msg: IncomingMessage) -> bool:
    return msg.metadata.get(DIRECT_1TO1_METADATA_KEY) is True


@pytest.fixture(autouse=True)
def _clean_approval_queue():
    reset_approval_queue()
    yield
    reset_approval_queue()


# ── Slack ────────────────────────────────────────────────────────────────────


def _slack() -> SlackChannel:
    channel = SlackChannel(token="xoxb-test", slack_channel_id="C0ANY")
    channel.team_id = TEAM
    return channel


def _slack_event(channel_id: str, channel_type: str | None, **event: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": "message",
        "user": SLACK_USER,
        "channel": channel_id,
        "text": "hi",
        "ts": "1.0",
        "team": TEAM,
        **event,
    }
    if channel_type is not None:
        body["channel_type"] = channel_type
    return {"type": "event_callback", "team_id": TEAM, "event": body}


def _slack_ingest(channel: SlackChannel, data: dict[str, Any]) -> IncomingMessage:
    channel._ingest_event_callback(data)
    return channel._queue.get_nowait()


def test_a_slack_im_from_your_own_workspace_is_proven() -> None:
    assert _proven(_slack_ingest(_slack(), _slack_event("D0IM", "im")))
    # Slack may leave channel_type out; a D conversation is an im.
    assert _proven(_slack_ingest(_slack(), _slack_event("D0IM2", None)))


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (_slack_event("G0MPIM", "mpim"), "a multi-person DM"),
        (_slack_event("C0MPIM", "mpim"), "a multi-person DM on a C id"),
        (_slack_event("D0IM", "mpim"), "a D id that says mpim"),
        (_slack_event("C0PUB", "channel"), "a channel"),
        (_slack_event("D0IM", "im", team=OTHER_TEAM), "a Slack Connect sender"),
        (_slack_event("D0IM", "im", user_team=OTHER_TEAM), "another user team"),
        (_slack_event("D0IM", "im", source_team=OTHER_TEAM), "another source team"),
        ({**_slack_event("D0IM", "im"), "team_id": OTHER_TEAM}, "another envelope team"),
        (_slack_event("D0IM", "im", team=None), "no sender workspace at all"),
    ],
)
def test_anything_else_on_slack_is_not_proven(data: dict[str, Any], why: str) -> None:
    msg = _slack_ingest(_slack(), data)

    assert not _proven(msg), why


def test_slack_without_a_known_workspace_proves_nothing() -> None:
    channel = _slack()
    channel.team_id = None

    assert not _proven(_slack_ingest(channel, _slack_event("D0IM", "im")))


def _slack_press(approval_id: str, *, user_team: str = TEAM, channel_id: str = "D0IM") -> dict:
    return {
        "type": "block_actions",
        "user": {"id": SLACK_USER, "team_id": user_team},
        "channel": {"id": channel_id},
        "team": {"id": TEAM},
        "message": {"text": "Approval requested", "blocks": []},
        "actions": [{"value": f"approve:{approval_id}"}],
    }


@pytest.mark.parametrize(("user_team", "proven"), [(TEAM, True), (OTHER_TEAM, False)])
async def test_a_slack_press_is_proven_only_from_your_own_workspace(user_team, proven) -> None:
    from agentos.channels.registry import build_managed_channel
    from agentos.gateway.config import SlackChannelEntry

    channel = build_managed_channel(
        SlackChannelEntry(
            name="slack",
            token="xoxb-test",
            slack_channel_id="C0ANY",
            allowed_user_ids=[SLACK_USER],
        )
    )
    assert isinstance(channel, SlackChannel)
    channel.team_id = TEAM
    key = build_direct_key(
        agent_id="main", channel="slack", peer_id=SLACK_USER, dm_scope=DmScope.PER_CHANNEL_PEER
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["rm"], "action_kind": "exec", "sessionKey": key}
    )

    await channel._handle_slack_interactive(_slack_press(approval_id, user_team=user_team))

    assert _proven(channel._queue.get_nowait()) is proven


# ── Telegram ─────────────────────────────────────────────────────────────────


def _tg_message(chat: dict[str, Any], sender: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "message_id": 7,
        "chat": chat,
        "from": sender if sender is not None else {"id": TG_USER, "is_bot": False},
        "text": "hi",
    }


_PRIVATE = {"id": TG_USER, "type": "private"}


def test_a_telegram_private_chat_with_the_sender_is_proven() -> None:
    channel = TelegramChannel(TelegramChannelConfig(name="tg"))

    assert _proven(channel.parse_incoming({"update_id": 1, "message": _tg_message(_PRIVATE)}))


@pytest.mark.parametrize(
    ("update", "why"),
    [
        ({"edited_message": _tg_message(_PRIVATE)}, "an edited message"),
        ({"channel_post": _tg_message({"id": -100, "type": "channel"})}, "a channel post"),
        ({"message": _tg_message({"id": -100, "type": "group"})}, "a group"),
        ({"message": _tg_message({"id": -100, "type": "supergroup"})}, "a supergroup"),
        ({"message": _tg_message({"id": TG_USER, "type": ""})}, "no chat type"),
        ({"message": _tg_message({"id": TG_USER, "type": "future"})}, "an unknown chat type"),
        ({"message": _tg_message({"id": 7, "type": "private"})}, "someone else's chat"),
        (
            {"message": _tg_message(_PRIVATE, {"id": TG_USER, "is_bot": True})},
            "a bot sender",
        ),
    ],
)
def test_anything_else_on_telegram_is_not_proven(update: dict[str, Any], why: str) -> None:
    channel = TelegramChannel(TelegramChannelConfig(name="tg"))

    assert not _proven(channel.parse_incoming({"update_id": 1, **update})), why


@pytest.mark.parametrize(
    ("chat", "proven"),
    [(_PRIVATE, True), ({"id": TG_USER, "type": "group"}, False)],
)
async def test_a_telegram_press_is_proven_only_in_the_private_chat(chat, proven) -> None:
    channel = TelegramChannel(TelegramChannelConfig(name="tg"))
    # Admitted (paired): this is about the proof, not admission.
    channel.evaluate_access = lambda *_a, **_k: SimpleNamespace(admit=True)  # type: ignore[method-assign]
    channel._api = AsyncMock(return_value={})  # type: ignore[method-assign]
    key = build_direct_key(
        agent_id="main", channel="tg", peer_id=str(TG_USER), dm_scope=DmScope.PER_CHANNEL_PEER
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["rm"], "action_kind": "exec", "sessionKey": key}
    )
    callback = {
        "id": "cb1",
        "data": f"approve:{approval_id}",
        "from": {"id": TG_USER, "is_bot": False},
        "message": {"message_id": 9, "chat": chat, "text": "Approval requested"},
    }

    await channel._handle_telegram_callback(callback)

    queued = [channel._queue.get_nowait() for _ in range(channel._queue.qsize())]
    assert [_proven(m) for m in queued] == ([True] if proven else [False] * len(queued))


# ── Discord ──────────────────────────────────────────────────────────────────


_ok = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {})


def _discord(lookup: dict[str, Any] | None = None, *, fail: bool = False) -> DiscordChannel:
    channel = DiscordChannel(
        DiscordChannelConfig(token="token", name="dc", allowed_user_ids=[DC_USER])
    )
    lookups: list[str] = []

    async def fake_get(path: str, **_kwargs: Any) -> Any:
        lookups.append(path)
        if fail:
            raise RuntimeError("discord is down")

        class _Resp:
            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict[str, Any]:
                return lookup or {}

        return _Resp()

    channel._get_client = lambda: AsyncMock(get=fake_get, post=AsyncMock(return_value=_ok))  # type: ignore[method-assign]
    channel.lookups = lookups  # type: ignore[attr-defined]
    return channel


def _dc_message(channel_id: str = "dm-1", **data: Any) -> dict[str, Any]:
    return {
        "id": "m1",
        "channel_id": channel_id,
        "author": {"id": DC_USER},
        "content": "hi",
        **data,
    }


async def _dc_receive(channel: DiscordChannel, data: dict[str, Any]) -> IncomingMessage:
    await channel._handle_dispatch("MESSAGE_CREATE", data)
    return await channel.receive()


async def test_a_discord_dm_the_lookup_says_is_type_1_is_proven() -> None:
    channel = _discord({"id": "dm-1", "type": 1})

    assert _proven(await _dc_receive(channel, _dc_message()))
    # Cached: the next message needs no lookup.
    second = await _dc_receive(channel, _dc_message(id="m2"))
    assert _proven(second)
    assert channel.lookups == ["/channels/dm-1"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("channel", "data", "why"),
    [
        (_discord({"id": "dm-1", "type": 3}), _dc_message(), "a group DM, uncached"),
        (_discord(fail=True), _dc_message(), "an unknown type (lookup failed)"),
        (_discord({"id": "other", "type": 1}), _dc_message(), "a lookup for another channel"),
        (
            _discord({"id": "dm-1", "type": 1}),
            _dc_message(author={"id": DC_USER, "bot": True}),
            "a bot",
        ),
        (_discord({"id": "dm-1", "type": 1}), _dc_message(webhook_id="w1"), "a webhook"),
        (_discord(), _dc_message(guild_id="g1", channel_type=0), "a guild channel"),
    ],
)
async def test_anything_else_on_discord_is_not_proven(
    channel: DiscordChannel, data: dict[str, Any], why: str
) -> None:
    assert not _proven(await _dc_receive(channel, data)), why


async def test_a_failed_discord_lookup_is_not_retried_for_every_message() -> None:
    channel = _discord(fail=True)

    for n in range(3):
        assert not _proven(await _dc_receive(channel, _dc_message(id=f"m{n}")))

    assert channel.lookups == ["/channels/dm-1"]  # type: ignore[attr-defined]


async def test_a_failed_discord_lookup_is_retried_after_the_backoff() -> None:
    from agentos.channels import discord as discord_module
    from agentos.util.bounded_registry import BoundedRegistry

    now = [0.0]
    channel = _discord(fail=True)
    channel._channel_type_lookup_failed = BoundedRegistry(
        name="test",
        ttl_seconds=discord_module._CHANNEL_TYPE_LOOKUP_BACKOFF_S,
        time_source=lambda: now[0],
        register=False,
    )
    await _dc_receive(channel, _dc_message())
    now[0] = discord_module._CHANNEL_TYPE_LOOKUP_BACKOFF_S - 1
    await _dc_receive(channel, _dc_message(id="m2"))
    now[0] = discord_module._CHANNEL_TYPE_LOOKUP_BACKOFF_S + 1
    await _dc_receive(channel, _dc_message(id="m3"))

    assert channel.lookups == ["/channels/dm-1", "/channels/dm-1"]  # type: ignore[attr-defined]


async def test_a_guild_message_needs_no_lookup() -> None:
    channel = _discord({"id": "c1", "type": 1})

    await _dc_receive(channel, _dc_message("c1", guild_id="g1"))

    assert channel.lookups == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(("channel_type", "proven"), [(1, True), (3, False), (None, False)])
async def test_a_discord_press_is_proven_only_in_a_type_1_dm(channel_type, proven) -> None:
    channel = _discord()
    channel.policy = replace(channel.policy, allowlist=frozenset(), allowlist_enabled=False)
    key = build_direct_key(
        agent_id="main", channel="dc", peer_id=DC_USER, dm_scope=DmScope.PER_CHANNEL_PEER
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["rm"], "action_kind": "exec", "sessionKey": key}
    )
    data: dict[str, Any] = {
        "type": 3,
        "id": "int1",
        "token": "tok",
        "channel_id": "dm-1",
        "user": {"id": DC_USER},
        "message": {"content": "Approval requested"},
        "data": {"custom_id": f"approve:{approval_id}"},
    }
    if channel_type is not None:
        data["channel"] = {"id": "dm-1", "type": channel_type}

    await channel._handle_discord_component_interaction(data)

    queued = [channel._queue.get_nowait() for _ in range(channel._queue.qsize())]
    assert [_proven(m) for m in queued] == ([True] if proven else [False] * len(queued))


def _dc_press(approval_id: str, channel_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": 3,
        "id": f"int-{approval_id}",
        "token": "tok",
        "channel_id": "dm-1",
        "user": {"id": DC_USER},
        "message": {"content": "Approval requested"},
        "data": {"custom_id": f"approve:{approval_id}"},
    }
    if channel_payload is not None:
        data["channel"] = channel_payload
    return data


@pytest.mark.parametrize(
    ("prompted_in", "proven"),
    [
        (("dm-1", DC_USER), True),
        (None, False),
        (("dm-2", DC_USER), False),
        (("dm-1", "222000000000000009"), False),
    ],
    ids=["prompt-sent-to-this-1to1", "no-prompt-on-record", "other-chat", "other-sender"],
)
async def test_a_discord_press_without_the_channel_type_uses_the_prompts_proof(
    prompted_in: tuple[str, str] | None, proven: bool
) -> None:
    """Discord may omit ``channel`` on a press: the prompt's own record decides."""
    from agentos.gateway.channel_dispatch import _deliver_channel_approval_prompt

    channel = _discord()
    channel.policy = replace(channel.policy, allowlist=frozenset(), allowlist_enabled=False)
    key = build_direct_key(
        agent_id="main", channel="dc", peer_id=DC_USER, dm_scope=DmScope.PER_CHANNEL_PEER
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["rm"], "action_kind": "exec", "sessionKey": key}
    )
    if prompted_in is not None:
        chat, sender = prompted_in
        inbound = IncomingMessage(
            sender_id=sender,
            channel_id=chat,
            content="delete it",
            metadata={DIRECT_1TO1_METADATA_KEY: True},
        )
        await _deliver_channel_approval_prompt(
            channel, inbound, {"approval_id": approval_id, "command": "rm"}, key
        )

    await channel._handle_discord_component_interaction(_dc_press(approval_id))

    queued = [channel._queue.get_nowait() for _ in range(channel._queue.qsize())]
    assert [_proven(m) for m in queued] == ([True] if proven else [False] * len(queued))


async def test_an_unproven_prompt_is_not_recorded_as_a_1to1() -> None:
    from agentos.gateway.approval_custody import prompted_in_direct_1to1
    from agentos.gateway.channel_dispatch import _deliver_channel_approval_prompt

    channel = _discord()
    inbound = IncomingMessage(sender_id=DC_USER, channel_id="dm-1", content="delete it")

    await _deliver_channel_approval_prompt(channel, inbound, {"approval_id": "a1"}, "")

    assert not prompted_in_direct_1to1("a1", channel_name="dc", chat_id="dm-1", sender_id=DC_USER)


async def test_a_press_naming_a_group_dm_is_not_proven_by_the_record() -> None:
    from agentos.gateway.approval_custody import record_direct_1to1_prompt

    channel = _discord()
    channel.policy = replace(channel.policy, allowlist=frozenset(), allowlist_enabled=False)
    key = build_direct_key(
        agent_id="main", channel="dc", peer_id=DC_USER, dm_scope=DmScope.PER_CHANNEL_PEER
    )
    approval_id = get_approval_queue().request(
        "exec", {"argv": ["rm"], "action_kind": "exec", "sessionKey": key}
    )
    record_direct_1to1_prompt(approval_id, channel_name="dc", chat_id="dm-1", sender_id=DC_USER)

    await channel._handle_discord_component_interaction(
        _dc_press(approval_id, {"id": "dm-1", "type": 3})
    )

    queued = [channel._queue.get_nowait() for _ in range(channel._queue.qsize())]
    assert not any(_proven(m) for m in queued)
