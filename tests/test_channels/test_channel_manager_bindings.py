"""ChannelManager routes inbound messages through ``[[bindings]]``.

With no bindings the session keys must be exactly what they were before
bindings existed: the channel entry's ``agent_id`` in every key.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.channels.manager import ChannelManager
from agentos.channels.slack import SlackChannel
from agentos.gateway.config import (
    AgentBinding,
    AgentEntryConfig,
    BindingMatch,
    GatewayConfig,
    SlackChannelEntry,
    TelegramChannelEntry,
)


class _Adapter:
    async def start(self) -> None:
        return None


def _manager(
    entries: dict[str, tuple[str, str]], bindings: list[AgentBinding] | None = None
) -> ChannelManager:
    """``entries``: name -> (type, agent_id)."""
    return ChannelManager(
        {name: _Adapter() for name in entries},  # type: ignore[misc]
        None,
        None,
        _agent_ids={name: agent for name, (_, agent) in entries.items()},
        _channel_types={name: kind for name, (kind, _) in entries.items()},
        _bindings=tuple(bindings or ()),
    )


async def _key_builder(manager: ChannelManager, name: str) -> Any:
    captured: dict[str, Any] = {}

    async def fake_dispatch(_name: str, key_builder: Any, in_flight: Any = None) -> None:
        captured["key_builder"] = key_builder

    manager._dispatch_with_retry = fake_dispatch  # type: ignore[method-assign]
    await manager._safe_start(name)
    await manager._tasks[name]
    return captured["key_builder"]


def _b(agent: str, **match: Any) -> AgentBinding:
    return AgentBinding(agent_id=agent, match=BindingMatch(**match))


TG_GROUP = SimpleNamespace(
    sender_id="42", channel_id="-100123", metadata={"is_group": True, "thread_id": "7"}
)
TG_TOPIC_ONLY = SimpleNamespace(sender_id="42", channel_id="-100999", metadata={"is_group": True})
TG_DM = SimpleNamespace(sender_id="42", channel_id="42", metadata={"is_group": False})
SLACK_THREAD = SimpleNamespace(
    sender_id="U1",
    channel_id="C1",
    metadata={"channel_type": "channel", "thread_ts": "171.0", "team": "T1"},
)
SLACK_DM = SimpleNamespace(
    sender_id="U1", channel_id="D1", metadata={"channel_type": "im", "team": "T1"}
)
DISCORD_GUILD = SimpleNamespace(sender_id="u", channel_id="C1", metadata={"guild_id": "G1"})
DISCORD_DM = SimpleNamespace(
    sender_id="u", channel_id="D1", metadata={"guild_id": None, "is_group": False}
)
TEAMS_GROUP = SimpleNamespace(
    sender_id="29:user", channel_id="19:room@thread.tacv2", metadata={"is_group": True}
)
TEAMS_DM = SimpleNamespace(sender_id="29:user", channel_id="a:1", metadata={"is_group": False})
EMAIL_DM = SimpleNamespace(
    sender_id="me@example.com", channel_id="me@example.com", metadata={"is_group": False}
)

# Keys as built before bindings existed, per (entry name, message).
LEGACY_KEYS = [
    ("personal", TG_GROUP, "agent:main:personal:group:-100123:thread:7"),
    ("personal", TG_DM, "agent:main:personal:direct:42"),
    ("team", SLACK_THREAD, "agent:ops:team:group:C1:thread:171.0"),
    ("team", SLACK_DM, "agent:ops:team:direct:U1"),
    ("bot", DISCORD_GUILD, "agent:main:bot:group:C1"),
    ("bot", DISCORD_DM, "agent:main:bot:direct:u"),
    # Adapters bindings do not special-case keep their keys too.
    ("teams", TEAMS_GROUP, "agent:main:teams:group:19:room@thread.tacv2"),
    ("teams", TEAMS_DM, "agent:main:teams:direct:29:user"),
    ("mail", EMAIL_DM, "agent:helper:mail:direct:me@example.com"),
]
ENTRIES = {
    "personal": ("telegram", "main"),
    "team": ("slack", "ops"),
    "bot": ("discord", "main"),
    "teams": ("msteams", "main"),
    "mail": ("email", "helper"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "msg", "expected"), LEGACY_KEYS)
async def test_no_bindings_keeps_session_keys_identical(name: str, msg: Any, expected: str) -> None:
    builder = await _key_builder(_manager(ENTRIES), name)
    key = builder(msg)
    assert key == ChannelManager._build_session_key(name, msg, agent_id=ENTRIES[name][1])
    assert key == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "msg", "expected"), LEGACY_KEYS)
async def test_bindings_that_match_nothing_keep_session_keys_identical(
    name: str, msg: Any, expected: str
) -> None:
    unrelated = [
        _b("x", channel="matrix"),
        _b("x", channel="telegram", account="other"),
        _b("x", channel="email", account="other"),
        _b("x", channel="slack", team_id="T-other"),
        _b("x", channel="discord", guild_id="G-other"),
    ]
    builder = await _key_builder(_manager(ENTRIES, unrelated), name)
    assert builder(msg) == ChannelManager._build_session_key(name, msg, agent_id=ENTRIES[name][1])


@pytest.mark.asyncio
async def test_telegram_group_binding_routes_group_and_keeps_thread_suffix() -> None:
    bindings = [
        _b("acct", channel="telegram", account="personal"),
        _b("ops", channel="telegram", peer_kind="group", peer_id="-100123"),
    ]
    builder = await _key_builder(_manager(ENTRIES, bindings), "personal")
    assert builder(TG_GROUP) == "agent:ops:personal:group:-100123:thread:7"
    assert builder(TG_TOPIC_ONLY) == "agent:acct:personal:group:-100999"
    assert builder(TG_DM) == "agent:acct:personal:direct:42"


@pytest.mark.asyncio
async def test_slack_team_and_discord_guild_bindings() -> None:
    bindings = [
        _b("support", channel="slack", team_id="T1"),
        _b("guild", channel="discord", guild_id="G1"),
    ]
    manager = _manager(ENTRIES, bindings)
    slack = await _key_builder(manager, "team")
    discord = await _key_builder(manager, "bot")
    assert slack(SLACK_THREAD).startswith("agent:support:team:group:")
    assert slack(SLACK_DM) == "agent:support:team:direct:U1"
    assert discord(DISCORD_GUILD) == "agent:guild:bot:group:C1"
    # A DM carries no guild: the entry agent answers.
    assert discord(DISCORD_DM) == "agent:main:bot:direct:u"


def test_from_config_snapshots_bindings_and_logs_problems() -> None:
    cfg = GatewayConfig(
        agents=[
            AgentEntryConfig(id="ops"),
            AgentEntryConfig(id="off", enabled=False),
        ],
        bindings=[
            _b("ghost", channel="telegram", account="personal"),
            _b("off", channel="telegram", peer_kind="group"),
        ],
    )
    entries = [
        TelegramChannelEntry(name="personal", token="123:abc"),
        SlackChannelEntry(name="work", token="xoxb-test", signing_secret="s"),
    ]
    with capture_logs() as logs:
        manager = ChannelManager.from_config(
            entries, turn_runner=None, session_manager=None, config=cfg
        )
    assert manager._bindings == tuple(cfg.bindings)
    assert manager.running_bindings == tuple(cfg.bindings)
    assert manager._unusable_binding_agents == {"ghost", "off"}
    # A later in-memory edit (an RPC write) does not re-route until restart.
    cfg.bindings.append(_b("ops", channel="slack"))
    assert len(manager._bindings) == 2
    events = {(e["event"], str(e.get("agent_id") or e.get("channels"))) for e in logs}
    assert ("routing.binding_unknown_agent", "ghost") in events
    assert ("routing.binding_disabled_agent", "off") in events
    # Slack "work" defaults to main with several agents and no binding.
    assert ("routing.channels_default_to_main", "['work']") in events


def test_slack_event_callback_carries_envelope_team_id() -> None:
    channel = SlackChannel(token="test-token", slack_channel_id="")
    channel._ingest_event_callback(
        {
            "type": "event_callback",
            "team_id": "THOME",
            "event": {
                "type": "message",
                "user": "U1",
                "channel": "C1",
                "text": "hi",
                "ts": "1.0",
                "team": "TSENDER",
            },
        }
    )
    msg = channel._queue.get_nowait()
    assert msg.metadata["team_id"] == "THOME"
    assert msg.metadata["team"] == "TSENDER"


# -- review round 1 -------------------------------------------------------------


@pytest.mark.asyncio
async def test_binding_to_unknown_or_disabled_agent_falls_back_to_entry_agent() -> None:
    """From config to session key: the message still lands, on the entry's agent."""
    cfg = GatewayConfig(
        agents=[AgentEntryConfig(id="ops"), AgentEntryConfig(id="off", enabled=False)],
        bindings=[
            _b("ghost", channel="telegram", peer_kind="group", peer_id="-100123"),
            _b("off", channel="telegram", peer_kind="direct"),
            _b("ops", channel="telegram", peer_kind="group", peer_id="-100999"),
        ],
    )
    entries = [TelegramChannelEntry(name="personal", token="123:abc", agent_id="main")]
    with capture_logs() as logs:
        manager = ChannelManager.from_config(
            entries, turn_runner=None, session_manager=None, config=cfg
        )
    manager._channels["personal"] = _Adapter()  # type: ignore[assignment]  # no network
    builder = await _key_builder(manager, "personal")
    # Bound to the unknown "ghost": the entry's agent (main) answers.
    assert builder(TG_GROUP) == "agent:main:personal:group:-100123:thread:7"
    # Bound to the disabled "off": the entry's agent answers.
    assert builder(TG_DM) == "agent:main:personal:direct:42"
    # A binding to a usable agent still routes.
    assert builder(TG_TOPIC_ONLY) == "agent:ops:personal:group:-100999"
    warned = [e for e in logs if e["event"].startswith("routing.binding_")]
    assert sorted((e["event"], e["agent_id"]) for e in warned) == [
        ("routing.binding_disabled_agent", "off"),
        ("routing.binding_unknown_agent", "ghost"),
    ]
    assert all(e["fallback"] == "entry agent_id" for e in warned)


@pytest.mark.asyncio
async def test_resolver_error_falls_back_to_entry_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.gateway.bindings import BindingTable

    def boom(self: Any, **_: Any) -> str:
        raise RuntimeError("bad metadata")

    monkeypatch.setattr(BindingTable, "agent_for", boom)
    manager = _manager(ENTRIES, [_b("ops", channel="telegram")])
    builder = await _key_builder(manager, "personal")
    with capture_logs() as logs:
        assert builder(TG_DM) == "agent:main:personal:direct:42"
    assert [e["event"] for e in logs] == ["routing.binding_resolve_failed"]


@pytest.mark.asyncio
async def test_unusable_winning_rule_does_not_fall_through_to_a_lower_rule() -> None:
    """The winning rule's agent is unknown: the entry's agent answers, not the next rule's.

    Trying the next rule would let a typo in a narrow rule hand the chat to a
    broad one written for other chats; the entry's agent is what the chat had
    before any rule named it.
    """
    cfg = GatewayConfig(
        agents=[AgentEntryConfig(id="ops")],
        bindings=[
            _b("ghost", channel="telegram", peer_kind="group", peer_id="-100123"),
            _b("ops", channel="telegram", peer_kind="group"),
        ],
    )
    entries = [TelegramChannelEntry(name="personal", token="123:abc", agent_id="main")]
    manager = ChannelManager.from_config(
        entries, turn_runner=None, session_manager=None, config=cfg
    )
    manager._channels["personal"] = _Adapter()  # type: ignore[assignment]  # no network
    builder = await _key_builder(manager, "personal")
    assert builder(TG_GROUP) == "agent:main:personal:group:-100123:thread:7"
    # Another group still takes the lower rule.
    assert builder(TG_TOPIC_ONLY) == "agent:ops:personal:group:-100999"
