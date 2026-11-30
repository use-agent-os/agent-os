"""The pure binding resolver: tiers, config-order ties, wildcards, shadowing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from agentos.gateway.bindings import (
    binding_summary,
    binding_tier,
    describe_match,
    resolve_binding_agent,
    route_facts,
    shadowed_bindings,
)
from agentos.gateway.config import AgentBinding, BindingMatch


def _b(agent: str, **match: Any) -> AgentBinding:
    return AgentBinding(agent_id=agent, match=BindingMatch(**match))


def _group(chat: str, **meta: Any) -> SimpleNamespace:
    return SimpleNamespace(sender_id="u1", channel_id=chat, metadata={"is_group": True, **meta})


def _dm(sender: str, **meta: Any) -> SimpleNamespace:
    return SimpleNamespace(
        sender_id=sender, channel_id="dm-chat", metadata={"is_group": False, **meta}
    )


def _resolve(bindings: list[AgentBinding], msg: Any, *, channel="telegram", account="personal"):
    return resolve_binding_agent(bindings, channel_type=channel, account=account, msg=msg)


def test_no_bindings_resolves_nothing() -> None:
    assert _resolve([], _group("-100")) is None


@pytest.mark.parametrize(
    ("match", "tier"),
    [
        ({"channel": "telegram", "peer_kind": "group", "peer_id": "-1"}, "peer"),
        ({"channel": "telegram", "peer_kind": "group"}, "peer_kind"),
        ({"channel": "discord", "guild_id": "G"}, "guild"),
        ({"channel": "slack", "team_id": "T"}, "team"),
        ({"channel": "slack", "account": "work"}, "account"),
        ({"channel": "slack"}, "channel"),
        # The most specific field decides, whatever else is set.
        ({"channel": "discord", "guild_id": "G", "peer_kind": "group", "peer_id": "C"}, "peer"),
    ],
)
def test_tier_is_the_most_specific_field(match: dict[str, Any], tier: str) -> None:
    assert binding_tier(BindingMatch(**match)) == tier


def test_telegram_group_peer_beats_account_beats_entry() -> None:
    # Config order is deliberately least specific first: tiers decide, not order.
    bindings = [
        _b("acct", channel="telegram", account="personal"),
        _b("ops", channel="telegram", account="personal", peer_kind="group", peer_id="-100123"),
    ]
    assert _resolve(bindings, _group("-100123")) == "ops"
    assert _resolve(bindings, _group("-100999")) == "acct"
    # A DM on the same account goes to the account rule.
    assert _resolve(bindings, _dm("42")) == "acct"
    # Another account of the same type: nothing matches, entry agent_id applies.
    assert _resolve(bindings, _group("-100123"), account="other") is None


def test_peer_kind_tier_and_direct_peer() -> None:
    bindings = [
        _b("groups", channel="telegram", peer_kind="group"),
        _b("vip", channel="telegram", peer_kind="direct", peer_id="7"),
    ]
    assert _resolve(bindings, _group("-1")) == "groups"
    assert _resolve(bindings, _dm("7")) == "vip"
    assert _resolve(bindings, _dm("8")) is None


def test_account_omitted_matches_every_account_of_the_type() -> None:
    bindings = [_b("tg", channel="telegram")]
    assert _resolve(bindings, _dm("1"), account="personal") == "tg"
    assert _resolve(bindings, _dm("1"), account="work-bot") == "tg"
    assert _resolve(bindings, _dm("1"), channel="slack") is None


def test_slack_team_applies_only_to_that_team() -> None:
    bindings = [_b("support", channel="slack", team_id="T1")]
    msg = SimpleNamespace(
        sender_id="U1", channel_id="C1", metadata={"channel_type": "channel", "team": "T1"}
    )
    other = SimpleNamespace(
        sender_id="U1", channel_id="C1", metadata={"channel_type": "channel", "team": "T2"}
    )
    assert _resolve(bindings, msg, channel="slack", account="team") == "support"
    assert _resolve(bindings, other, channel="slack", account="team") is None


def test_slack_envelope_team_id_wins_over_event_team() -> None:
    # Slack Connect: the event's ``team`` is the sender's workspace, the
    # envelope's ``team_id`` the one that installed the app.
    msg = SimpleNamespace(
        sender_id="U1",
        channel_id="C1",
        metadata={"channel_type": "channel", "team": "TSENDER", "team_id": "THOME"},
    )
    assert route_facts("slack", "team", msg).team_id == "THOME"


def test_discord_guild_beats_account_and_peer_beats_guild() -> None:
    bindings = [
        _b("acct", channel="discord", account="bot"),
        _b("guild", channel="discord", guild_id="G1"),
        _b("room", channel="discord", peer_kind="group", peer_id="C9"),
    ]

    def msg(channel_id: str, guild: str | None, **meta: Any) -> SimpleNamespace:
        return SimpleNamespace(
            sender_id="u", channel_id=channel_id, metadata={"guild_id": guild, **meta}
        )

    assert _resolve(bindings, msg("C1", "G1"), channel="discord", account="bot") == "guild"
    assert _resolve(bindings, msg("C9", "G1"), channel="discord", account="bot") == "room"
    assert _resolve(bindings, msg("C1", "G2"), channel="discord", account="bot") == "acct"
    # A thread inherits its parent channel's peer rule.
    thread = msg(
        "TH1", "G1", is_group=True, conversation_kind="thread", native_parent_channel_id="C9"
    )
    assert _resolve(bindings, thread, channel="discord", account="bot") == "room"


def test_same_tier_earlier_rule_wins_and_later_is_shadowed() -> None:
    bindings = [
        _b("first", channel="slack", account="work"),
        _b("second", channel="slack", account="work"),
    ]
    msg = _dm("U1")
    assert _resolve(bindings, msg, channel="slack", account="work") == "first"
    assert shadowed_bindings(bindings) == [(1, 0)]


def test_subset_rule_of_the_same_tier_shadows() -> None:
    bindings = [
        _b("team", channel="slack", team_id="T1"),
        _b("team-work", channel="slack", account="work", team_id="T1"),
        _b("other-team", channel="slack", team_id="T2"),
    ]
    assert shadowed_bindings(bindings) == [(1, 0)]


def test_more_specific_later_rule_is_not_shadowed() -> None:
    bindings = [
        _b("all", channel="telegram"),
        _b("one", channel="telegram", peer_kind="group", peer_id="-1"),
    ]
    assert shadowed_bindings(bindings) == []


def test_channel_type_is_case_insensitive_and_ids_are_text() -> None:
    binding = AgentBinding.model_validate(
        {
            "agent_id": "Ops",
            "match": {"channel": " Telegram ", "peer_kind": "GROUP", "peer_id": -100123},
        }
    )
    assert binding.agent_id == "ops"
    assert binding.match.channel == "telegram"
    assert binding.match.peer_kind == "group"
    assert binding.match.peer_id == "-100123"
    assert _resolve([binding], _group("-100123"), channel="TELEGRAM") == "ops"


def test_star_and_blank_mean_any() -> None:
    match = BindingMatch(channel="slack", account="*", peer_kind="group", peer_id="*", team_id="")
    assert match.account is None and match.peer_id is None and match.team_id is None
    assert binding_tier(match) == "peer_kind"


def test_peer_id_requires_peer_kind() -> None:
    with pytest.raises(ValidationError, match="peer_kind"):
        BindingMatch(channel="telegram", peer_id="-1")


def test_channel_is_required_and_agent_id_normalised() -> None:
    with pytest.raises(ValidationError):
        BindingMatch(channel=" ")
    assert AgentBinding(agent_id="default", match=BindingMatch(channel="x")).agent_id == "main"


def test_summary_and_description_are_stable() -> None:
    binding = AgentBinding(
        agent_id="ops",
        match=BindingMatch(channel="telegram", account="personal", peer_kind="group", peer_id="-1"),
        comment="ops room",
    )
    assert binding_summary(3, binding) == {
        "index": 3,
        "agentId": "ops",
        "match": {
            "channel": "telegram",
            "account": "personal",
            "peerKind": "group",
            "peerId": "-1",
        },
        "tier": "peer",
        "comment": "ops room",
    }
    assert describe_match(binding.match) == "telegram:personal group=-1"


# -- review round 1 -------------------------------------------------------------


def _discord(channel_id: str, **meta: Any) -> SimpleNamespace:
    return SimpleNamespace(
        sender_id="u",
        channel_id=channel_id,
        metadata={"guild_id": "G1", "is_group": True, "conversation_kind": "group", **meta},
    )


def test_discord_reply_or_forward_from_another_channel_keeps_its_own_route() -> None:
    """``native_parent_channel_id`` from ``message_reference`` is not a thread parent."""
    bindings = [
        _b("x-agent", channel="discord", peer_kind="group", peer_id="CX"),
        _b("y-agent", channel="discord", peer_kind="group", peer_id="CY"),
    ]
    # A reply in X quoting a message of Y, and a forward from Y into X.
    for msg in (
        _discord("CX", native_parent_channel_id="CY", referenced_message_id="m1"),
        _discord("CX", native_parent_channel_id="CY", message_reference_type="forward"),
    ):
        assert _resolve(bindings, msg, channel="discord", account="bot") == "x-agent"
    # Not bound at all: the parent id from the reference is not used either.
    unbound = _discord("CZ", native_parent_channel_id="CY")
    assert _resolve(bindings, unbound, channel="discord", account="bot") is None
    assert route_facts("discord", "bot", unbound).parent_peer_id is None


def test_discord_thread_uses_its_parent_only_inside_a_thread() -> None:
    bindings = [_b("parent", channel="discord", peer_kind="group", peer_id="CP")]
    by_kind = _discord("T1", conversation_kind="thread", native_parent_channel_id="CP")
    by_thread_id = _discord("T2", native_thread_id="T2", native_parent_channel_id="CP")
    for msg in (by_kind, by_thread_id):
        assert _resolve(bindings, msg, channel="discord", account="bot") == "parent"


def test_exact_thread_rule_beats_its_parent_channel_rule() -> None:
    bindings = [
        _b("parent", channel="discord", peer_kind="group", peer_id="CP"),
        _b("thread", channel="discord", peer_kind="group", peer_id="T1"),
    ]
    in_thread = _discord("T1", conversation_kind="thread", native_parent_channel_id="CP")
    other_thread = _discord("T2", conversation_kind="thread", native_parent_channel_id="CP")
    assert _resolve(bindings, in_thread, channel="discord", account="bot") == "thread"
    assert _resolve(bindings, other_thread, channel="discord", account="bot") == "parent"
    assert _resolve(bindings, _discord("CP"), channel="discord", account="bot") == "parent"
    # A parent match still beats every lower tier.
    lower = [*bindings[:1], _b("guild", channel="discord", guild_id="G1")]
    assert _resolve(lower, other_thread, channel="discord", account="bot") == "parent"


def test_binding_table_ranks_once() -> None:
    from agentos.gateway import bindings as module

    rules = [_b("a", channel="telegram"), _b("b", channel="telegram", peer_kind="group")]
    table = module.BindingTable(rules)
    calls: list[int] = []
    original = module.ranked_bindings

    def counting(items: Any) -> Any:
        calls.append(1)
        return original(items)

    module.ranked_bindings = counting  # type: ignore[assignment]
    try:
        for _ in range(3):
            facts = route_facts("telegram", "personal", _group("-1"))
            assert table.resolve(facts) == (1, rules[1])
    finally:
        module.ranked_bindings = original  # type: ignore[assignment]
    assert calls == []
    assert [index for index, _ in table.ranked] == [1, 0]


def test_slack_ids_are_stored_upper_case() -> None:
    match = BindingMatch(channel="slack", team_id="t012345", peer_kind="group", peer_id="c0123")
    assert (match.team_id, match.peer_id) == ("T012345", "C0123")
    msg = SimpleNamespace(
        sender_id="U1", channel_id="C0123", metadata={"channel_type": "channel", "team": "T012345"}
    )
    team_only = [_b("team", channel="slack", team_id="t012345")]
    assert _resolve(team_only, msg, channel="slack", account="work") == "team"
    peer = [_b("room", channel="slack", peer_kind="group", peer_id="c0123")]
    assert _resolve(peer, msg, channel="slack", account="work") == "room"
    # Other channels keep the case they were given (Telegram, Discord ids are numeric,
    # other platforms may be case sensitive).
    assert BindingMatch(channel="matrix", peer_kind="group", peer_id="!aBc").peer_id == "!aBc"
