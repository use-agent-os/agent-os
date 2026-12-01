"""Who may answer an approval from a chat channel.

A paired channel sender may resolve an approval only when the request's
session is delivered on that channel account, in that chat. Pairing admits a
sender to the agent; it does not make them the reviewer of every prompt the
gateway raises -- a Telegram contact must not be able to approve a command
the operator's desktop session queued.

"Delivered here" is established, for the requesting session and -- when it
is a subagent or coding-agent child -- each ancestor in turn, by either:

* the session key naming the channel and the chat:
  ``agent:<id>:<channel>:<direct|group|channel>:<peer>`` (also with an
  account segment before the kind); a DM is matched on the sender, a group or
  channel on the chat; or
* the session's recorded delivery route (``last_channel`` / ``last_to``):
  the shared ``agent:<id>:main`` DM session carries no channel in its key, so
  its route is what says which chat it talks to.

A key that names a different channel or chat ends the walk with a refusal.

In a group, channel or thread chat that is not enough: the prompt sits where
every member can see it, so only the person whose message started the turn
(recorded with the prompt) or a ``setup_approvers`` sender of that channel
entry may press Approve / Deny. A direct message is unchanged.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import structlog

from agentos.gateway.session_index import SessionIndex, get_session_index
from agentos.session.keys import is_child_session_key
from agentos.tools.types import TurnRequester

log = structlog.get_logger(__name__)

_PEER_KINDS = frozenset({"direct", "dm", "group", "channel"})
_SHARED_KINDS = frozenset({"group", "channel"})


@dataclass(frozen=True, slots=True)
class CustodyDecision:
    allowed: bool
    #: ``session-key`` | ``delivery-route`` | ``no-session`` | ``other-channel``
    #: | ``other-chat`` | ``not-delivered-here`` | ``requester`` | ``setup-approver``
    #: | ``not-requester``
    reason: str
    session_key: str = ""
    #: Plain-text name of who may decide, for the refusal shown in the chat.
    requester_name: str = ""


#: The human whose message started a turn (``ToolContext.requester``).
Requester = TurnRequester

_MAX_RECORDS = 4096
_PROMPT_REQUESTERS: OrderedDict[str, Requester | None] = OrderedDict()
_CHILD_REQUESTERS: OrderedDict[str, Requester | None] = OrderedDict()
#: approval id -> (channel entry, chat, sender) of a prompt sent in a proven 1:1 DM.
_DIRECT_1TO1_PROMPTS: OrderedDict[str, tuple[str, str, str]] = OrderedDict()
_UNSAFE_NAME = re.compile(r"[^\w .,'()-]", re.UNICODE)


def display_name(requester: Requester | None) -> str:
    """A name safe to put in chat text: no mentions, markup or control characters."""
    if requester is None:
        return ""
    raw = requester.name or requester.sender_id
    cleaned = " ".join(_UNSAFE_NAME.sub("", raw).split())[:40]
    return cleaned or "the person who asked"


def _remember(store: OrderedDict[str, Any], key: str, value: Any) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > _MAX_RECORDS:
        store.popitem(last=False)


def note_child_requester(child_key: str, parent_key: str, requester: Requester | None) -> None:
    """Record, at spawn time, who may decide the approval prompts ``child_key`` relays.

    A child outlives the turn that spawned it, and later turns of the same group
    session are other people's, so the record is fixed now: ``requester`` is the
    spawning turn's own (``ToolContext.requester``), and a child spawned by a child
    inherits its parent's record. No record -- a turn with no one human sender, or a
    restart since -- leaves the relayed prompt to ``setup_approvers`` only.
    """
    if not child_key:
        return
    if is_child_session_key(parent_key) or parent_key.startswith("subagent:"):
        requester = _CHILD_REQUESTERS.get(parent_key)
    elif requester is not None and not requester.sender_id:
        requester = None
    _remember(_CHILD_REQUESTERS, child_key, requester)


def child_requester(child_key: str) -> Requester | None:
    """Who the spawning turn of ``child_key`` was from (None: not on record)."""
    return _CHILD_REQUESTERS.get(child_key)


def record_prompt_requester(approval_id: str, requester: Requester | None) -> None:
    """Record who may decide ``approval_id`` in a shared chat (None: nobody but approvers)."""
    if approval_id:
        _remember(_PROMPT_REQUESTERS, str(approval_id), requester)


def prompt_requester(approval_id: str) -> Requester | None:
    return _PROMPT_REQUESTERS.get(str(approval_id))


def record_direct_1to1_prompt(
    approval_id: str, *, channel_name: str, chat_id: str, sender_id: str
) -> None:
    """Record that ``approval_id``'s prompt went to a chat the adapter proved one-to-one.

    A press does not always carry that proof again (a Discord button press may omit the
    channel's type): :func:`prompted_in_direct_1to1` lets the adapter use this record.
    """
    if approval_id and channel_name and chat_id and sender_id:
        _remember(_DIRECT_1TO1_PROMPTS, str(approval_id), (channel_name, chat_id, sender_id))


def prompted_in_direct_1to1(
    approval_id: str, *, channel_name: str, chat_id: str, sender_id: str
) -> bool:
    """Whether ``approval_id``'s prompt was sent to this sender's proven 1:1 DM here."""
    return _DIRECT_1TO1_PROMPTS.get(str(approval_id)) == (channel_name, chat_id, sender_id)


def is_setup_approver(channel_name: str, sender_id: str) -> bool:
    from agentos.gateway.setup_channels import get_setup_channel_approvals

    approvals = get_setup_channel_approvals()
    return approvals is not None and approvals.is_approver(channel_name, sender_id)


def has_setup_approvers(channel_name: str) -> bool:
    from agentos.gateway.setup_channels import get_setup_channel_approvals

    approvals = get_setup_channel_approvals()
    return approvals is not None and approvals.has_approvers(channel_name)


def requester_custody(
    approval_id: str, *, channel_name: str, sender_id: str, is_dm: bool
) -> CustodyDecision:
    """Who in a shared chat may press: the requester or a setup approver. DMs are unchanged."""
    if is_dm:
        return CustodyDecision(True, "requester")
    recorded = prompt_requester(approval_id)
    if recorded is not None and recorded.sender_id and recorded.sender_id == sender_id:
        return CustodyDecision(True, "requester")
    if is_setup_approver(channel_name, sender_id):
        return CustodyDecision(True, "setup-approver")
    return CustodyDecision(False, "not-requester", requester_name=display_name(recorded))


@dataclass(frozen=True, slots=True)
class ChannelKey:
    channel: str
    kind: str
    peer: str


def parse_channel_session_key(session_key: str) -> ChannelKey | None:
    """The channel, peer kind and peer a channel session key names, if any."""
    key = session_key.strip()
    if key.startswith("subagent:"):
        key = key[len("subagent:") :]
    parts = key.split(":")
    if len(parts) < 5 or parts[0] != "agent":
        return None
    for index in range(3, len(parts) - 1):
        if parts[index] in _PEER_KINDS:
            return ChannelKey(channel=parts[2], kind=parts[index], peer=parts[index + 1])
    return None


def _candidate_keys(entry: Any) -> list[str]:
    params = getattr(entry, "params", None)
    params = params if isinstance(params, Mapping) else {}
    own = str(params.get("sessionKey") or params.get("session_key") or "").strip()
    audience: Iterable[str] = getattr(entry, "audience_session_keys", ()) or ()
    keys = [own] if own else []
    keys.extend(key for key in audience if key and key not in keys)
    return keys


def channel_custody(
    entry: Any,
    *,
    channel_name: str,
    sender_id: str,
    chat_id: str,
    index: SessionIndex | None = None,
    is_dm: bool | None = None,
) -> CustodyDecision:
    """Decide whether ``sender_id`` in ``chat_id`` on ``channel_name`` may resolve ``entry``.

    ``entry`` is a ``PendingApproval`` (anything with ``params`` and
    ``audience_session_keys``). ``is_dm`` is the adapter's positive direct-message
    signal for the pressed chat; when given, anything but ``True`` also needs the
    sender to be the requester or a setup approver (:func:`requester_custody`).
    """
    decision = _chat_custody(entry, channel_name, sender_id, chat_id, index)
    if not decision.allowed or is_dm is None:
        return decision
    approval_id = str(getattr(entry, "approval_id", "") or "")
    return requester_custody(
        approval_id, channel_name=channel_name, sender_id=sender_id, is_dm=is_dm
    )


def _chat_custody(
    entry: Any,
    channel_name: str,
    sender_id: str,
    chat_id: str,
    index: SessionIndex | None,
) -> CustodyDecision:
    keys = _candidate_keys(entry)
    if not keys:
        return CustodyDecision(False, "no-session")
    lookup = index if index is not None else get_session_index()
    for key in keys:
        named = parse_channel_session_key(key)
        if named is not None:
            if named.channel != channel_name:
                return CustodyDecision(False, "other-channel", key)
            expected = chat_id if named.kind in _SHARED_KINDS else sender_id
            if named.peer == expected:
                return CustodyDecision(True, "session-key", key)
            return CustodyDecision(False, "other-chat", key)
        route = lookup.route(key) if lookup is not None else None
        if route is not None and route.channel:
            if route.channel == channel_name and route.to == chat_id:
                return CustodyDecision(True, "delivery-route", key)
            return CustodyDecision(False, "other-channel", key)
        if not is_child_session_key(key) and not key.startswith("subagent:"):
            # A top-level session that names no channel and was never
            # delivered on one (the web console, the desktop, cron) is not
            # this chat's to answer.
            break
    return CustodyDecision(False, "not-delivered-here", keys[0])


def custody_refusal_text(decision: CustodyDecision) -> str:
    """The short refusal shown to the person who pressed."""
    if decision.reason == "not-requester":
        who = decision.requester_name or "the person who asked or a setup approver"
        return f"Only {who} can approve this."
    return "Unauthorized: Approval does not belong to this chat."


def log_custody_refusal(decision: CustodyDecision, *, channel: str, approval_id: str) -> None:
    log.warning(
        "approval.custody_refused",
        channel=channel,
        approval_id=approval_id,
        reason=decision.reason,
        session_key=decision.session_key,
    )


__all__ = [
    "ChannelKey",
    "CustodyDecision",
    "Requester",
    "channel_custody",
    "child_requester",
    "custody_refusal_text",
    "display_name",
    "has_setup_approvers",
    "note_child_requester",
    "prompt_requester",
    "prompted_in_direct_1to1",
    "record_direct_1to1_prompt",
    "record_prompt_requester",
    "requester_custody",
    "log_custody_refusal",
    "parse_channel_session_key",
]
