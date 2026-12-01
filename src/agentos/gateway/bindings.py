"""Agent routing bindings: which agent answers an inbound channel message.

A channel entry names one ``agent_id`` for everything it receives. A
``[[bindings]]`` rule overrides that for part of the traffic: one Telegram
group, every DM of one bot, one Discord guild, one Slack workspace. All the
fields a rule's ``match`` sets must match the message; unset fields match
anything.

Rules are ranked by tier, most specific first, and by config order inside a
tier; the first that matches wins:

1. ``peer`` -- ``peer_kind`` + ``peer_id``: one chat, channel or DM sender.
   Inside this tier a rule naming the message's own chat wins over one naming
   the parent channel of the Discord thread it was posted in.
2. ``peer_kind`` -- every group, or every direct message
3. ``guild`` -- one Discord guild
4. ``team`` -- one Slack workspace
5. ``account`` -- one channel entry (``account`` is the entry's ``name``)
6. ``channel`` -- every entry of that channel type

When nothing matches, the channel entry's ``agent_id`` answers, as it did
before bindings existed. Everything here is pure: no config loading, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from agentos.gateway.config import AgentBinding, BindingMatch
from agentos.session.keys import normalize_agent_id

#: Tier names, most specific first. A rule's tier is its most specific field.
BINDING_TIERS: tuple[str, ...] = ("peer", "peer_kind", "guild", "team", "account", "channel")

_MATCH_FIELDS: tuple[str, ...] = (
    "channel",
    "account",
    "peer_kind",
    "peer_id",
    "guild_id",
    "team_id",
)


class BindingExistsError(ValueError):
    """Another binding already has this exact match."""


class UnknownBindingAgentError(ValueError):
    """A binding would route to an agent no ``[[agents]]`` entry defines."""


@dataclass(frozen=True)
class RouteFacts:
    """What a binding can match on, read from one inbound message."""

    channel: str
    account: str
    peer_kind: str
    peer_id: str
    parent_peer_id: str | None = None
    guild_id: str | None = None
    team_id: str | None = None


def is_group_message(msg: Any) -> bool:
    """Group vs direct, by the same rule the session-key builder uses."""
    meta = getattr(msg, "metadata", {}) or {}
    flag = meta.get("is_group")
    if flag is not None:
        return bool(flag)
    # Adapter metadata fallback for events that do not yet carry the
    # ``metadata['is_group']`` contract documented in ``channels/types.py``.
    return (
        meta.get("guild_id") is not None  # Discord
        or meta.get("channel_type") in ("channel", "group")  # Slack
    )


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _thread_parent_id(meta: dict[str, Any], peer_id: str) -> str | None:
    """The parent channel of a thread message, or ``None`` outside a thread.

    ``native_parent_channel_id`` is only trusted on a thread message: an
    adapter may set it from a message reference, which outside a thread names
    the channel the quoted message came from, not the one this message is in.
    """
    if meta.get("conversation_kind") != "thread" and not meta.get("native_thread_id"):
        return None
    parent = _text(meta.get("native_parent_channel_id"))
    return parent if parent != peer_id else None


def route_facts(channel_type: str, account: str, msg: Any) -> RouteFacts:
    """Read the matchable facts of *msg* received on entry *account*."""
    meta = getattr(msg, "metadata", {}) or {}
    group = is_group_message(msg)
    raw_peer = getattr(msg, "channel_id", "") if group else getattr(msg, "sender_id", "")
    peer_id = str(raw_peer or "")
    return RouteFacts(
        channel=str(channel_type or "").strip().lower(),
        account=str(account or ""),
        peer_kind="group" if group else "direct",
        peer_id=peer_id,
        # A Discord thread arrives on its own channel id; a rule for the
        # parent channel covers its threads too.
        parent_peer_id=_thread_parent_id(meta, peer_id) if group else None,
        guild_id=_text(meta.get("guild_id")),
        # ``team_id`` is the workspace that delivered the event (Events API
        # envelope); ``team`` is what the event itself carries.
        team_id=_text(meta.get("team_id")) or _text(meta.get("team")),
    )


def binding_tier(match: BindingMatch) -> str:
    """The tier name of *match*: its most specific field."""
    if match.peer_id is not None:
        return "peer"
    if match.peer_kind is not None:
        return "peer_kind"
    if match.guild_id is not None:
        return "guild"
    if match.team_id is not None:
        return "team"
    if match.account is not None:
        return "account"
    return "channel"


def binding_matches(match: BindingMatch, facts: RouteFacts) -> bool:
    """Whether every field *match* sets agrees with *facts*."""
    if match.channel != facts.channel:
        return False
    if match.account is not None and match.account != facts.account:
        return False
    if match.peer_kind is not None and match.peer_kind != facts.peer_kind:
        return False
    if match.peer_id is not None and match.peer_id not in {facts.peer_id, facts.parent_peer_id}:
        return False
    if match.guild_id is not None and match.guild_id != facts.guild_id:
        return False
    return match.team_id is None or match.team_id == facts.team_id


def ranked_bindings(bindings: Sequence[AgentBinding]) -> list[tuple[int, AgentBinding]]:
    """``(config index, binding)`` in the order they are tried."""
    return sorted(
        enumerate(bindings),
        key=lambda item: (BINDING_TIERS.index(binding_tier(item[1].match)), item[0]),
    )


class BindingTable:
    """*bindings* ranked once, for resolving many messages."""

    def __init__(self, bindings: Sequence[AgentBinding]) -> None:
        self.bindings: tuple[AgentBinding, ...] = tuple(bindings)
        self.ranked: tuple[tuple[int, AgentBinding], ...] = tuple(ranked_bindings(bindings))

    def __bool__(self) -> bool:
        return bool(self.bindings)

    def resolve(self, facts: RouteFacts) -> tuple[int, AgentBinding] | None:
        """The winning ``(config index, binding)`` for *facts*, or ``None``."""
        parent_hit: tuple[int, AgentBinding] | None = None
        for index, binding in self.ranked:
            match = binding.match
            if match.peer_id is None and parent_hit is not None:
                # The peer tier is over: no rule named this chat itself.
                return parent_hit
            if not binding_matches(match, facts):
                continue
            if match.peer_id is not None and match.peer_id != facts.peer_id:
                # Matched through the thread's parent channel: a rule for the
                # thread itself, later in the peer tier, still wins.
                parent_hit = parent_hit or (index, binding)
                continue
            return index, binding
        return parent_hit

    def agent_for(self, *, channel_type: str, account: str, msg: Any) -> str | None:
        """The agent a binding routes *msg* to, or ``None`` to keep the entry's."""
        if not self.bindings:
            return None
        hit = self.resolve(route_facts(channel_type, account, msg))
        return hit[1].agent_id if hit is not None else None


def resolve_binding(
    bindings: Sequence[AgentBinding], facts: RouteFacts
) -> tuple[int, AgentBinding] | None:
    """The winning ``(config index, binding)`` for *facts*, or ``None``."""
    return BindingTable(bindings).resolve(facts)


def resolve_binding_agent(
    bindings: Sequence[AgentBinding],
    *,
    channel_type: str,
    account: str,
    msg: Any,
) -> str | None:
    """The agent a binding routes *msg* to, or ``None`` to keep the entry's."""
    if not bindings:
        return None
    return BindingTable(bindings).agent_for(channel_type=channel_type, account=account, msg=msg)


def _covers(general: BindingMatch, specific: BindingMatch) -> bool:
    """Whether every message *specific* matches is also matched by *general*."""
    return all(
        getattr(general, name) is None or getattr(general, name) == getattr(specific, name)
        for name in _MATCH_FIELDS
    )


def shadowed_bindings(bindings: Sequence[AgentBinding]) -> list[tuple[int, int]]:
    """``(shadowed index, winning index)`` for rules that can never match.

    A rule is shadowed when one tried before it matches every message it does:
    an identical rule earlier in config, or a rule of the same tier that sets a
    subset of its fields.
    """
    ranked = ranked_bindings(bindings)
    result: list[tuple[int, int]] = []
    for position, (index, binding) in enumerate(ranked):
        for earlier_index, earlier in ranked[:position]:
            if _covers(earlier.match, binding.match):
                result.append((index, earlier_index))
                break
    return result


def match_to_dict(match: BindingMatch) -> dict[str, str]:
    """The fields *match* sets, camelCase, for RPC and ``--json`` output."""
    keys = {
        "channel": "channel",
        "account": "account",
        "peer_kind": "peerKind",
        "peer_id": "peerId",
        "guild_id": "guildId",
        "team_id": "teamId",
    }
    return {
        wire: str(getattr(match, name))
        for name, wire in keys.items()
        if getattr(match, name) is not None
    }


def describe_match(match: BindingMatch) -> str:
    """One-line human form, e.g. ``telegram:personal group=-100123``."""
    text = match.channel
    if match.account is not None:
        text += f":{match.account}"
    parts = [text]
    if match.peer_kind is not None:
        parts.append(f"{match.peer_kind}={match.peer_id or '*'}")
    if match.guild_id is not None:
        parts.append(f"guild={match.guild_id}")
    if match.team_id is not None:
        parts.append(f"team={match.team_id}")
    return " ".join(parts)


def binding_summary(index: int, binding: AgentBinding) -> dict[str, Any]:
    """Stable wire form of one binding."""
    summary: dict[str, Any] = {
        "index": index,
        "agentId": binding.agent_id,
        "match": match_to_dict(binding.match),
        "tier": binding_tier(binding.match),
    }
    if binding.comment:
        summary["comment"] = binding.comment
    return summary


def binding_doctor_rows(
    config: Any, *, running: Sequence[AgentBinding] | None = None
) -> dict[str, Any]:
    """Keyword arguments for ``agentos.health.evaluator.agent_binding_findings``.

    Turns the config's agents, bindings and channel entries into the plain rows
    the doctor reads, so the health package needs no routing or config types.
    *running* is the set a live gateway routes with; when it differs from the
    config's, the rows say a restart is pending.
    """
    bindings = list(getattr(config, "bindings", None) or [])
    agents = list(getattr(config, "agents", None) or [])
    entries = list(getattr(getattr(config, "channels", None), "channels", None) or [])
    return {
        "agents": [{"id": entry.id, "enabled": entry.enabled} for entry in agents],
        "bindings": [
            {
                "summary": binding_summary(index, binding),
                "description": describe_match(binding.match),
            }
            for index, binding in enumerate(bindings)
        ],
        "channels": [
            {
                "name": entry.name,
                "type": entry.type,
                "enabled": getattr(entry, "enabled", True),
                "agentId": normalize_agent_id(getattr(entry, "agent_id", "main")),
            }
            for entry in entries
        ],
        "shadowed": shadowed_bindings(bindings),
        "pending": running is not None and not routes_alike(running, bindings),
    }


_Rule = tuple[tuple[str | None, ...], str]


def _rule(binding: AgentBinding) -> _Rule:
    match = binding.match
    return tuple(getattr(match, name) for name in _MATCH_FIELDS), binding.agent_id


def _order_matters(first: _Rule, second: _Rule) -> bool:
    """Whether two rules of one tier route some message differently by which is tried first.

    Only when they send it to different agents and one message can match both:
    no field both set to different values. Two rules for different peers never
    compete: a rule for the chat itself beats one for its thread's parent
    whatever their order (``BindingTable.resolve``).
    """
    if first[1] == second[1]:
        return False
    return all(a is None or b is None or a == b for a, b in zip(first[0], second[0], strict=True))


def routes_alike(old: Sequence[AgentBinding], new: Sequence[AgentBinding]) -> bool:
    """Whether *old* and *new* route every message to the same agent.

    Each tier must hold the same rules (match and agent; a ``comment`` is not
    read), and any two of them whose order matters must keep it. Moving a rule
    past one of another tier, or past one it cannot compete with, changes
    nothing. Conservative: a rule no message can reach (shadowed) still counts.
    """
    tiers_old: dict[str, list[_Rule]] = {}
    tiers_new: dict[str, list[_Rule]] = {}
    for bindings, tiers in ((old, tiers_old), (new, tiers_new)):
        for _, binding in ranked_bindings(bindings):
            tiers.setdefault(binding_tier(binding.match), []).append(_rule(binding))
    if tiers_old.keys() != tiers_new.keys():
        return False
    for tier, rules in tiers_old.items():
        other = tiers_new[tier]
        if sorted(rules, key=repr) != sorted(other, key=repr):
            return False
        # Two orders are the same up to swapping rules that do not compete
        # exactly when every competing pair keeps its relative order.
        distinct = list(dict.fromkeys(rules))
        for index, first in enumerate(distinct):
            for second in distinct[index + 1 :]:
                if not _order_matters(first, second):
                    continue
                pair = (first, second)
                if [r for r in rules if r in pair] != [r for r in other if r in pair]:
                    return False
    return True


def unknown_agent_ids(
    agent_ids: Iterable[str], known: Iterable[str], disabled: Iterable[str]
) -> tuple[list[str], list[str]]:
    """``(unknown, disabled)`` among *agent_ids*, each sorted and unique."""
    known_set = {"main", *known}
    disabled_set = set(disabled)
    ids = set(agent_ids)
    return sorted(ids - known_set), sorted(ids & disabled_set)


__all__ = [
    "BINDING_TIERS",
    "BindingExistsError",
    "BindingTable",
    "RouteFacts",
    "UnknownBindingAgentError",
    "binding_doctor_rows",
    "binding_matches",
    "binding_summary",
    "binding_tier",
    "describe_match",
    "is_group_message",
    "match_to_dict",
    "ranked_bindings",
    "resolve_binding",
    "resolve_binding_agent",
    "route_facts",
    "shadowed_bindings",
    "unknown_agent_ids",
]
