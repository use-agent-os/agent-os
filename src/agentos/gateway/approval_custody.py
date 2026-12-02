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

"Allow for this session" (:data:`ALLOW_SESSION_ACTION`) is offered only on a prompt
sent to your own direct message (:func:`record_owner_dm_prompt`), and a press of it
stands only for that same sender, in that same chat, on that prompt's own session
(:func:`session_grant_custody`). It approves the prompt and stops the asking for the
rest of that session, as ``/permissions bypass`` typed there would
(``chat_permissions``): never above the console's own default, and only that one
session's key ever reads it.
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
from agentos.tools.types import ToolContext, TurnRequester

log = structlog.get_logger(__name__)

_PEER_KINDS = frozenset({"direct", "dm", "group", "channel"})
_SHARED_KINDS = frozenset({"group", "channel"})
_DIRECT_KINDS = _PEER_KINDS - _SHARED_KINDS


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
#: child session -> (its chain's root, the session that spawned it) (:func:`operator_root`).
_OPERATOR_ROOTS: OrderedDict[str, tuple[str, str]] = OrderedDict()
#: approval id -> the (channel entry, chat) pairs its Approve / Deny buttons were sent to.
_PROMPT_CHATS: OrderedDict[str, frozenset[tuple[str, str]]] = OrderedDict()
#: approval id -> (channel entry, chat, sender) of a prompt sent in a proven 1:1 DM.
_DIRECT_1TO1_PROMPTS: OrderedDict[str, tuple[str, str, str]] = OrderedDict()
#: approval id -> (channel entry, chat, sender, session) of a prompt in your own DM.
_OWNER_DM_PROMPTS: OrderedDict[str, tuple[str, str, str, str]] = OrderedDict()
#: The same, for a prompt whose record was used by a press or dropped by a reset.
_RETIRED_OWNER_DM_PROMPTS: OrderedDict[str, tuple[str, str, str, str]] = OrderedDict()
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


#: A chain you started yourself (:func:`operator_root`): at the console (Web, desktop or
#: CLI), or in your own direct message.
CONSOLE_ROOT = "console"
OWNER_DM_ROOT = "owner_dm"


def operator_root(ctx: ToolContext | None) -> str | None:
    """How *ctx*'s chain started, when you started it yourself; ``None`` otherwise.

    :data:`CONSOLE_ROOT` for an interactive console, desktop or CLI turn that speaks
    for the operator (``authority.operator_caller``: no ceiling, or one captured from
    the operator), the same turn whose own harness prompts already go to the approval
    queue. The browser console on loopback is ``unbound`` and has no
    ``operator_origin``, yet it is yours (``rpc_approvals.require_human``); a turn a
    channel, an API request or a subagent queued on a console session carries that
    caller's ceiling and is not. :data:`OWNER_DM_ROOT` for your own direct message
    (``authority.owner_dm``). A
    subagent has the root recorded when it was spawned (:func:`note_child_operator_root`),
    and only while it runs under the ceiling of the session that spawned it, so a turn
    another session queued on it does not count. Nothing a model writes is read here.
    Work an OpenAI-compatible API turn started, a scheduled run and everything under
    it, a channel turn that is not your own DM, and any child after a restart (the
    record is in memory) have no root.
    """
    from agentos.tools.authority import api_restricted, operator_caller, owner_dm
    from agentos.tools.types import CallerKind, InteractionMode

    if ctx is None or api_restricted(ctx) or ctx.scheduled_run:
        return None
    if owner_dm(ctx):
        return OWNER_DM_ROOT
    if ctx.caller_kind in (CallerKind.WEB, CallerKind.CLI):
        if ctx.interaction_mode is InteractionMode.INTERACTIVE and operator_caller(ctx):
            return CONSOLE_ROOT
        return None
    if ctx.caller_kind is CallerKind.SUBAGENT and ctx.session_key:
        record = _OPERATOR_ROOTS.get(ctx.session_key)
        ceiling = ctx.authority_ceiling
        if record is not None and ceiling is not None and ceiling.session_key == record[1]:
            return record[0]
    return None


def note_child_operator_root(child_key: str, parent_key: str, ctx: ToolContext | None) -> None:
    """Record, at spawn time, that ``child_key`` belongs to a chain you started yourself.

    Recorded only when the spawning turn (*ctx*, running on *parent_key*) has a root
    (:func:`operator_root`); a child's child inherits it the same way.
    """
    if not child_key:
        return
    root = operator_root(ctx) if ctx is not None and ctx.session_key == parent_key else None
    if root is None:
        _OPERATOR_ROOTS.pop(child_key, None)
    else:
        _remember(_OPERATOR_ROOTS, child_key, (root, parent_key))


def record_prompt_requester(approval_id: str, requester: Requester | None) -> None:
    """Record who may decide ``approval_id`` in a shared chat (None: nobody but approvers)."""
    if approval_id:
        _remember(_PROMPT_REQUESTERS, str(approval_id), requester)


def prompt_requester(approval_id: str) -> Requester | None:
    return _PROMPT_REQUESTERS.get(str(approval_id))


def record_prompt_chat(approval_id: str, *, channel_name: str, chat_id: str) -> None:
    """Record that ``approval_id``'s buttons were sent to ``chat_id`` on ``channel_name``.

    Once a prompt is on record, a press counts only in a chat it was sent to
    (:func:`channel_custody`).
    """
    if approval_id and channel_name and chat_id:
        chats = _PROMPT_CHATS.get(str(approval_id), frozenset())
        _remember(_PROMPT_CHATS, str(approval_id), chats | {(channel_name, chat_id)})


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


#: The press that approves and remembers the intent for the prompt's session.
ALLOW_SESSION_ACTION = "allow_session"
_PRESS_ACTIONS = frozenset({"approve", "deny", ALLOW_SESSION_ACTION})


def parse_approval_press(data: str) -> tuple[str, str] | None:
    """``(action, approval_id)`` from a button's callback data / value / custom id."""
    action, separator, approval_id = str(data or "").partition(":")
    if not separator or not approval_id or action not in _PRESS_ACTIONS:
        return None
    return action, approval_id


def offers_session_grant(entry: Any) -> bool:
    """Whether "Allow for this session" may be offered on ``entry``.

    Only a command prompt (``exec`` with a command), as the console's **Always allow**
    and **Bypass**; a skill command that signs with a hot-wallet key is approved one
    by one, whatever the session's mode.
    """
    params = getattr(entry, "params", None)
    params = params if isinstance(params, Mapping) else {}
    return (
        getattr(entry, "namespace", "") == "exec"
        and bool(params.get("command"))
        and not params.get("signing")
    )


def record_owner_dm_prompt(
    approval_id: str, *, channel_name: str, chat_id: str, sender_id: str, session_key: str
) -> None:
    """Record that ``approval_id``'s prompt, raised by ``session_key``, went to your own DM.

    Only the turn of your own direct message calls this, for an approval its own session
    raised, so this record is what lets a press of "Allow for this session" stand.
    """
    if approval_id and channel_name and chat_id and sender_id and session_key:
        _remember(
            _OWNER_DM_PROMPTS,
            str(approval_id),
            (channel_name, chat_id, sender_id, session_key),
        )


def forget_owner_dm_prompts(session_key: str) -> None:
    """Drop the records of ``session_key``'s prompts: its conversation started over.

    A prompt from before ``/reset`` may still show "Allow for this session"; without its
    record a press on it grants nothing (:func:`session_grant_custody`).
    """
    for approval_id, recorded in list(_OWNER_DM_PROMPTS.items()):
        if recorded[3] == session_key:
            _retire_owner_dm_prompt(approval_id)


def _retire_owner_dm_prompt(approval_id: str) -> tuple[str, str, str, str] | None:
    """Take ``approval_id``'s record, keeping it only to explain a later press."""
    recorded = _OWNER_DM_PROMPTS.pop(approval_id, None)
    if recorded is not None:
        _remember(_RETIRED_OWNER_DM_PROMPTS, approval_id, recorded)
    return recorded


def session_grant_custody(
    entry: Any, *, channel_name: str, sender_id: str, chat_id: str
) -> CustodyDecision:
    """Whether ``sender_id`` may press "Allow for this session" on ``entry`` here.

    All of these hold: the prompt went to your own direct message on this channel entry
    and chat (:func:`record_owner_dm_prompt`), the presser is the sender it went to and
    still a ``setup_approvers`` sender of the entry, the approval is the prompt's own
    session's, and the console would offer **Always allow** on it. A group prompt, a
    stranger's, a relayed child prompt or a forged callback never qualifies.

    A press by that same sender, in that same chat, on a prompt already answered or
    from before ``/reset`` is refused as ``inactive``: the prompt, not the presser, is
    the reason. So is a press with no prompt on record by the gateway owner on their own
    direct message's approval (a prompt from before a restart).
    """
    params = getattr(entry, "params", None)
    params = params if isinstance(params, Mapping) else {}
    own = str(params.get("sessionKey") or "").strip()
    approval_id = str(getattr(entry, "approval_id", "") or "")
    recorded = _OWNER_DM_PROMPTS.get(approval_id)
    if (
        not own
        or recorded != (channel_name, chat_id, sender_id, own)
        or not offers_session_grant(entry)
        or not is_setup_approver(channel_name, sender_id)
    ):
        if recorded is None and (
            _RETIRED_OWNER_DM_PROMPTS.get(approval_id) == (channel_name, chat_id, sender_id, own)
            or _is_own_direct_session(own, channel_name, sender_id)
        ):
            return CustodyDecision(False, "inactive", own)
        return CustodyDecision(False, "not-owner-dm", own)
    return CustodyDecision(True, "owner-dm", own)


def _is_own_direct_session(session_key: str, channel_name: str, sender_id: str) -> bool:
    """Whether ``session_key`` is ``sender_id``'s direct message here, and they are the owner."""
    named = parse_channel_session_key(session_key)
    return (
        named is not None
        and named.kind in _DIRECT_KINDS
        and named.channel == channel_name
        and named.peer == sender_id
        and is_setup_approver(channel_name, sender_id)
    )


def resolve_press(queue: Any, entry: Any, action: str) -> bool:
    """Answer ``entry`` for a press custody has already admitted.

    Returns whether a turn was waiting on the approval (``ApprovalQueue.is_awaited``):
    that turn takes the answer and goes on, so the press must not start another turn.
    Only when nothing waits (the turn gave up waiting and ended) does the adapter pass
    the answer on as a message of its own.

    "Allow for this session" approves it, then sets the approval's own session (your
    direct message's, :func:`session_grant_custody`) to ``bypass`` in
    ``chat_permissions``, capped at the console's default when the next turn is
    routed. The approval queue's own per-session mode is left alone: a turn that is
    not your own direct message falls back to it.

    The prompt's record is used once: any answer takes it. A second press, a replayed
    callback, or a press after ``/reset`` (:func:`forget_owner_dm_prompts`) finds none,
    or finds the prompt already answered, and raises ``ValueError`` without granting.
    """
    approval_id = str(getattr(entry, "approval_id", "") or "")
    recorded = _retire_owner_dm_prompt(approval_id)
    is_awaited = getattr(queue, "is_awaited", None)
    awaited = bool(is_awaited(approval_id)) if callable(is_awaited) else False
    if action != ALLOW_SESSION_ACTION:
        queue.resolve(approval_id, action == "approve")
        return awaited
    params = getattr(entry, "params", None)
    params = params if isinstance(params, Mapping) else {}
    session_key = str(params.get("sessionKey") or "")
    try:
        answered = queue.get(approval_id).resolved
    except KeyError:
        answered = True
    if recorded is None or recorded[3] != session_key or answered:
        raise ValueError(f"Approval already resolved: {approval_id}")
    queue.resolve(approval_id, True)
    from agentos.gateway.chat_permissions import set_session_mode

    set_session_mode(session_key, "bypass")
    return awaited


def press_outcome_text(action: str) -> str:
    """What the prompt says once it is answered."""
    if action == ALLOW_SESSION_ACTION:
        return "Allowed for this session ✅"
    return "Approved ✅" if action == "approve" else "Denied ❌"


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

    A press counts only in the chat its prompt was sent to (:func:`record_prompt_chat`).
    A direct message's approval is matched on the sender, so with no prompt on record
    a press from a chat the adapter says is not a direct message is refused too.
    """
    decision = _chat_custody(entry, channel_name, sender_id, chat_id, index)
    if not decision.allowed:
        return decision
    approval_id = str(getattr(entry, "approval_id", "") or "")
    sent_to = _PROMPT_CHATS.get(approval_id)
    if sent_to is not None:
        if (channel_name, chat_id) not in sent_to:
            return CustodyDecision(False, "other-chat", decision.session_key)
    elif is_dm is False and _names_direct_session(decision.session_key):
        return CustodyDecision(False, "other-chat", decision.session_key)
    if is_dm is None:
        return decision
    return requester_custody(
        approval_id, channel_name=channel_name, sender_id=sender_id, is_dm=is_dm
    )


def _names_direct_session(session_key: str) -> bool:
    named = parse_channel_session_key(session_key)
    return named is not None and named.kind in _DIRECT_KINDS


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
    if decision.reason == "inactive":
        return "This prompt is no longer active."
    if decision.reason == "not-owner-dm":
        return "Only the gateway owner can allow this for the session, in their own chat."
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
    "ALLOW_SESSION_ACTION",
    "CONSOLE_ROOT",
    "OWNER_DM_ROOT",
    "ChannelKey",
    "CustodyDecision",
    "Requester",
    "channel_custody",
    "child_requester",
    "custody_refusal_text",
    "display_name",
    "forget_owner_dm_prompts",
    "has_setup_approvers",
    "note_child_operator_root",
    "note_child_requester",
    "offers_session_grant",
    "operator_root",
    "parse_approval_press",
    "press_outcome_text",
    "prompt_requester",
    "prompted_in_direct_1to1",
    "record_direct_1to1_prompt",
    "record_owner_dm_prompt",
    "record_prompt_chat",
    "record_prompt_requester",
    "requester_custody",
    "resolve_press",
    "session_grant_custody",
    "log_custody_refusal",
    "parse_channel_session_key",
]
