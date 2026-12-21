"""Discord reply mode and the default gateway intents.

Discord used to live-edit every reply, because ``send_streaming`` is always
present. Like Telegram it now shows typing for the whole turn and sends the
finished reply at once, unless the channel sets ``stream_replies = true``.
"""

from __future__ import annotations

from agentos.channels.discord import GATEWAY_INTENTS, DiscordChannel, DiscordChannelConfig
from agentos.channels.registry import build_managed_channel
from agentos.channels.stream_policy import resolve_channel_stream_policy
from agentos.gateway.config import DiscordChannelEntry
from agentos.onboarding.channel_specs import get_channel_setup_spec

DIRECT_MESSAGES = 1 << 12


def test_discord_defaults_to_one_finished_reply() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="t"))

    policy = resolve_channel_stream_policy(channel)

    assert policy.mode == "typing_final"
    assert policy.relay_stream is False
    assert policy.typing_keepalive is True


def test_discord_stream_replies_selects_adapter_stream_policy() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="t", stream_replies=True))

    policy = resolve_channel_stream_policy(channel)

    assert policy.mode == "adapter_stream"
    assert policy.relay_stream is True


def test_discord_entry_stream_replies_reaches_the_adapter() -> None:
    entry = DiscordChannelEntry(name="d", token="t", stream_replies=True)

    adapter = build_managed_channel(entry)

    assert isinstance(adapter, DiscordChannel)
    assert adapter.config.stream_replies is True


def test_discord_default_intents_match_the_adapter_and_receive_dms() -> None:
    entry = DiscordChannelEntry(name="d", token="t")
    fields = get_channel_setup_spec("discord").fields
    spec_default = next(f.default for f in fields if f.name == "intents")

    assert entry.intents == GATEWAY_INTENTS
    assert spec_default == GATEWAY_INTENTS
    assert GATEWAY_INTENTS & DIRECT_MESSAGES
