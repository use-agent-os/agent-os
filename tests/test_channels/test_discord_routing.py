from __future__ import annotations

from unittest.mock import AsyncMock

from agentos.channels.contract import ChannelCapabilities
from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.manager import ChannelManager


def test_discord_profile_declares_precise_implemented_capabilities() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    assert channel.capability_profile.supports(ChannelCapabilities.INBOUND_REACTIONS)
    assert not channel.capability_profile.supports(ChannelCapabilities.THREAD_MESSAGES)
    assert channel.capability_profile.supports(ChannelCapabilities.GROUP_DM)
    assert not channel.capability_profile.supports(ChannelCapabilities.THREAD_LIFECYCLE)
    assert not channel.capability_profile.supports(ChannelCapabilities.CARD_ACTIONS)


def test_discord_parse_event_distinguishes_dm_group_dm_and_guild_group() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    dm_msg = channel.parse_event(
        {
            "id": "msg-dm",
            "channel_id": "dm-channel",
            "channel_type": 1,
            "author": {"id": "user-1"},
            "content": "dm",
        }
    )
    group_dm_msg = channel.parse_event(
        {
            "id": "msg-group-dm",
            "channel_id": "group-dm-channel",
            "channel_type": 3,
            "author": {"id": "user-2"},
            "content": "group dm",
        }
    )
    guild_msg = channel.parse_event(
        {
            "id": "msg-guild",
            "channel_id": "guild-channel",
            "guild_id": "guild-1",
            "channel_type": 0,
            "author": {"id": "user-3"},
            "content": "guild",
        }
    )

    assert dm_msg.metadata["conversation_kind"] == "dm"
    assert dm_msg.metadata["is_group"] is False
    assert ChannelManager._build_session_key("discord", dm_msg) == (
        "agent:main:discord:direct:user-1"
    )

    assert group_dm_msg.metadata["conversation_kind"] == "group_dm"
    assert group_dm_msg.metadata["is_group"] is True
    assert ChannelManager._build_session_key("discord", group_dm_msg) == (
        "agent:main:discord:group:group-dm-channel"
    )

    assert guild_msg.metadata["conversation_kind"] == "group"
    assert guild_msg.metadata["is_group"] is True
    assert ChannelManager._build_session_key("discord", guild_msg) == (
        "agent:main:discord:group:guild-channel"
    )


def test_discord_parse_event_preserves_thread_native_metadata() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    msg = channel.parse_event(
        {
            "id": "msg-thread",
            "channel_id": "thread-channel",
            "guild_id": "guild-1",
            "channel_type": 11,
            "author": {"id": "user-1"},
            "content": "thread reply",
            "message_reference": {
                "message_id": "parent-message",
                "channel_id": "parent-channel",
                "guild_id": "guild-1",
            },
        }
    )

    assert msg.metadata["conversation_kind"] == "thread"
    assert msg.metadata["message_id"] == "msg-thread"
    assert msg.metadata["channel_id"] == "thread-channel"
    assert msg.metadata["guild_id"] == "guild-1"
    assert msg.metadata["channel_type"] == 11
    assert msg.metadata["native_message_id"] == "msg-thread"
    assert msg.metadata["native_chat_id"] == "thread-channel"
    assert msg.metadata["native_thread_id"] == "thread-channel"
    assert msg.metadata["native_parent_id"] == "parent-message"
    assert msg.metadata["native_root_id"] == "parent-message"
    assert msg.metadata["reply_target_id"] == "msg-thread"
    assert msg.metadata["referenced_message_id"] == "parent-message"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:thread-channel:thread:thread-channel"
    )


async def test_discord_gateway_channel_create_cache_classifies_group_dm() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    await channel._handle_dispatch(
        "CHANNEL_CREATE",
        {"id": "group-dm-channel", "type": 3},
    )
    await channel._handle_dispatch(
        "MESSAGE_CREATE",
        {
            "id": "msg-1",
            "channel_id": "group-dm-channel",
            "author": {"id": "user-1"},
            "content": "hello group dm",
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "group_dm"
    assert msg.metadata["is_group"] is True
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:group-dm-channel"
    )


async def test_discord_gateway_thread_create_cache_classifies_thread_message() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    await channel._handle_dispatch(
        "THREAD_CREATE",
        {
            "id": "thread-channel",
            "type": 11,
            "parent_id": "parent-channel",
            "guild_id": "guild-1",
        },
    )
    await channel._handle_dispatch(
        "MESSAGE_CREATE",
        {
            "id": "msg-1",
            "channel_id": "thread-channel",
            "guild_id": "guild-1",
            "author": {"id": "user-1"},
            "content": "hello thread",
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "thread"
    assert msg.metadata["native_thread_id"] == "thread-channel"
    assert msg.metadata["native_parent_channel_id"] == "parent-channel"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:thread-channel:thread:thread-channel"
    )


async def test_discord_thread_list_sync_cache_classifies_existing_thread_message() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    await channel._handle_dispatch(
        "THREAD_LIST_SYNC",
        {
            "guild_id": "guild-1",
            "threads": [
                {
                    "id": "existing-thread",
                    "type": 11,
                    "parent_id": "parent-channel",
                }
            ],
        },
    )
    await channel._handle_dispatch(
        "MESSAGE_CREATE",
        {
            "id": "msg-existing-thread",
            "channel_id": "existing-thread",
            "guild_id": "guild-1",
            "author": {"id": "user-1"},
            "content": "hello existing thread",
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "thread"
    assert msg.metadata["native_thread_id"] == "existing-thread"
    assert msg.metadata["native_parent_channel_id"] == "parent-channel"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:existing-thread:thread:existing-thread"
    )


async def test_discord_guild_create_cache_classifies_active_thread_message() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    await channel._handle_dispatch(
        "GUILD_CREATE",
        {
            "id": "guild-1",
            "channels": [{"id": "parent-channel", "type": 0}],
            "threads": [
                {
                    "id": "startup-thread",
                    "type": 11,
                    "parent_id": "parent-channel",
                }
            ],
        },
    )
    await channel._handle_dispatch(
        "MESSAGE_CREATE",
        {
            "id": "msg-startup-thread",
            "channel_id": "startup-thread",
            "guild_id": "guild-1",
            "author": {"id": "user-1"},
            "content": "hello startup thread",
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "thread"
    assert msg.metadata["native_thread_id"] == "startup-thread"
    assert msg.metadata["native_parent_channel_id"] == "parent-channel"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:startup-thread:thread:startup-thread"
    )


async def test_discord_thread_reaction_uses_cached_thread_session() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))

    await channel._handle_dispatch(
        "THREAD_CREATE",
        {
            "id": "thread-channel",
            "type": 11,
            "parent_id": "parent-channel",
            "guild_id": "guild-1",
        },
    )
    await channel._handle_dispatch(
        "MESSAGE_REACTION_ADD",
        {
            "message_id": "msg-thread",
            "channel_id": "thread-channel",
            "guild_id": "guild-1",
            "user_id": "user-1",
            "emoji": {"name": "thumbsup"},
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "thread"
    assert msg.metadata["native_thread_id"] == "thread-channel"
    assert msg.metadata["native_parent_channel_id"] == "parent-channel"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:thread-channel:thread:thread-channel"
    )


async def test_discord_group_dm_interaction_uses_cached_group_session() -> None:
    channel = DiscordChannel(DiscordChannelConfig(token="token"))
    channel._defer_interaction_response = AsyncMock(return_value=True)

    await channel._handle_dispatch(
        "CHANNEL_CREATE",
        {"id": "group-dm-channel", "type": 3},
    )
    await channel._handle_dispatch(
        "INTERACTION_CREATE",
        {
            "id": "interaction-1",
            "type": 2,
            "token": "interaction-token",
            "channel_id": "group-dm-channel",
            "user": {"id": "user-1"},
            "data": {
                "name": "hello",
                "options": [{"value": "world"}],
            },
        },
    )

    msg = await channel.receive()

    assert msg.metadata["conversation_kind"] == "group_dm"
    assert msg.metadata["is_group"] is True
    assert msg.metadata["native_message_id"] == "interaction-1"
    assert msg.metadata["reply_target_id"] == "interaction-1"
    assert ChannelManager._build_session_key("discord", msg) == (
        "agent:main:discord:group:group-dm-channel"
    )


async def test_discord_uncached_thread_takes_its_parent_only_from_its_starter_message() -> None:
    """A thread the cache never saw: a forward into it does not name its parent."""
    channel = DiscordChannel(DiscordChannelConfig(token="token"))
    base = {
        "channel_id": "thread-x",
        "guild_id": "guild-1",
        "channel_type": 11,
        "author": {"id": "user-1"},
        "content": "hi",
    }

    forwarded = channel.parse_event(
        {
            **base,
            "id": "msg-1",
            "message_reference": {"type": 1, "channel_id": "other-channel", "message_id": "m-9"},
        }
    )
    reply = channel.parse_event(
        {**base, "id": "msg-2", "message_reference": {"channel_id": "thread-x", "message_id": "m"}}
    )
    starter = channel.parse_event(
        {
            **base,
            "id": "msg-3",
            "type": 21,
            "message_reference": {"channel_id": "parent-channel", "message_id": "thread-x"},
        }
    )

    # A forward of the starter message itself, and the same reference on a
    # message outside any thread, name no parent either.
    forwarded_starter = channel.parse_event(
        {
            **base,
            "id": "msg-4",
            "message_reference": {
                "type": 1,
                "channel_id": "parent-channel",
                "message_id": "thread-x",
            },
        }
    )
    not_a_thread = channel.parse_event(
        {
            **base,
            "channel_type": 0,
            "id": "msg-5",
            "message_reference": {"channel_id": "parent-channel", "message_id": "thread-x"},
        }
    )
    no_channel = channel.parse_event(
        {
            **{k: v for k, v in base.items() if k != "channel_id"},
            "id": "msg-6",
            "message_reference": {"channel_id": "parent-channel", "message_id": "unknown"},
        }
    )

    assert forwarded.metadata["conversation_kind"] == "thread"
    assert forwarded.metadata["native_parent_channel_id"] is None
    assert reply.metadata["native_parent_channel_id"] is None
    assert starter.metadata["native_parent_channel_id"] == "parent-channel"
    assert forwarded_starter.metadata["native_parent_channel_id"] is None
    assert not_a_thread.metadata["native_parent_channel_id"] is None
    assert no_channel.metadata["native_parent_channel_id"] is None
