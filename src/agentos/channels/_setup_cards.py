"""Setup-proposal cards for chat channels: fixed wording, per-platform payloads.

A setup proposal is filed by an agent, so everything in it that is free text
(the summary, an agent's name or description, a route comment) is untrusted. The
card keeps that text apart from the wording the gateway writes:

* the header, the instructions and the button labels are fixed here;
* the proposal id, the operation list and the risk notes are rendered from the
  stored proposal by :func:`format_operation`, never taken from the summary;
* the summary is shown last, under a line that says the agent wrote it, as
  quoted plain text, truncated.

Every platform shows that text literally. Telegram gets no ``parse_mode``;
Slack gets ``plain_text`` objects and an ``mrkdwn: false`` fallback that
carries no agent text at all; Discord gets the agent text inside a code block,
with backticks removed and ``allowed_mentions`` empty. All of them break the
sequences a client turns into a mention, a hashtag or a link (:func:`defang`).

Nothing you are asked to approve is cut. Each operation field is its own line, in full. When the
whole card would not fit a platform's limit, or when the proposal can only be decided in
the console (``requiresConsole``), the card carries no Approve or Deny button and says
where to go instead: an Approve button next to text the operator cannot read in full is
what the card exists to prevent. A closed card adds one bounded line naming the agents the
proposal created (:func:`created_agents_line`).

This module builds payloads. It sends nothing and holds no state.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

#: A button token: ``setup:<a|d>:<proposal id>:<first 16 hex of the content hash>``.
#: Telegram caps ``callback_data`` at 64 bytes; this is at most 44.
TOKEN_PREFIX = "setup:"
HASH_PREFIX_CHARS = 16
_TOKEN_RE = re.compile(r"^setup:([ad]):(sp_[0-9a-f]{16}):([0-9a-f]{16})$")

APPROVE = "a"
DENY = "d"

ZWSP = "\u200b"

#: Hard limits of each platform's text, in UTF-16 units (the strictest of their counts).
TELEGRAM_TEXT_LIMIT = 4096
SLACK_SECTION_LIMIT = 3000
DISCORD_CONTENT_LIMIT = 2000

#: How many created agents a closed card names, and how much of each id it shows.
CREATED_AGENTS_SHOWN = 12
CREATED_AGENT_ID_CHARS = 64

CONSOLE_ONLY_LINE = (
    "This proposal cannot be approved from chat: it changes an agent's own access or "
    "routing, or widens session access. Open it in the AgentOS console."
)
TOO_LARGE_LINE = "This proposal is too large for chat. Open it in the AgentOS console to read it."

#: Unicode categories that draw nothing or reorder text: controls, format characters
#: (zero-width, bidi marks and isolates, soft hyphen, word joiner, BOM, tag characters),
#: and the line and paragraph separators.
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def button_token(decision: str, proposal_id: str, content_hash: str) -> str:
    """The payload of one button: the decision, the proposal and the content it names."""
    return f"{TOKEN_PREFIX}{decision}:{proposal_id}:{content_hash[:HASH_PREFIX_CHARS]}"


@dataclass(frozen=True)
class ButtonPress:
    decision: str  # APPROVE | DENY
    proposal_id: str
    hash_prefix: str


def parse_button_token(value: Any) -> ButtonPress | None:
    """Parse a button payload strictly; anything else is not a setup button."""
    match = _TOKEN_RE.match(value) if isinstance(value, str) else None
    if match is None:
        return None
    return ButtonPress(
        decision=match.group(1), proposal_id=match.group(2), hash_prefix=match.group(3)
    )


def carries_setup_token(payload: Any) -> bool:
    """Whether an interactive payload (keyboard, components, blocks) holds a setup button.

    Only :func:`telegram_card`, :func:`discord_card` and :func:`slack_card` may send one;
    the generic send paths use this to drop it from anything else.
    """
    try:
        return TOKEN_PREFIX in json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return True


def defang(text: str) -> str:
    """Break the sequences a chat client turns into a mention, hashtag or link."""
    return (
        text.replace("@", "@" + ZWSP)
        .replace("#", "#" + ZWSP)
        .replace("://", ":/" + ZWSP + "/")
        .replace("www.", "www" + ZWSP + ".")
    )


def _visible(text: str) -> str:
    """*text* with every control, format and separator character turned into a space."""
    return "".join(
        " " if unicodedata.category(char) in _INVISIBLE_CATEGORIES else char for char in text
    )


def sanitize(text: Any) -> str:
    """One line of plain text: no control, format or bidi characters, defanged. Never cut."""
    return defang(" ".join(_visible(str(text)).split()))


def _value(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}={_value(v)}" for k, v in value.items() if v is not None) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def format_operation_lines(operation: dict[str, Any]) -> list[str]:
    """The op name, then one indented ``field=value`` line per field, each in full.

    A list of objects (a custom team's ``roles``) gets a ``roles[1]:`` line per
    object and one deeper line per field, so every role reads on its own.
    """
    lines = [sanitize(operation.get("op", "?"))]
    for key, value in operation.items():
        if key == "op":
            continue
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            for index, item in enumerate(value, start=1):
                lines.append(f"    {sanitize(f'{key}[{index}]:')}")
                lines.extend(
                    f"        {sanitize(f'{field}={_value(inner)}')}"
                    for field, inner in item.items()
                )
            continue
        lines.append(f"    {sanitize(f'{key}={_value(value)}')}")
    return lines


def format_operation(operation: dict[str, Any]) -> str:
    """``agent.create`` and its fields, one per line."""
    return "\n".join(format_operation_lines(operation))


def _team_lane_lines(view: dict[str, Any], operation: dict[str, Any]) -> list[str]:
    """What a ``team.create`` sets beyond its roles: the coordinator's child limit.

    The value is in the proposal's diff (``changes``), not in the operation, so
    without this the chat card left out what the console card shows.
    """
    if operation.get("op") != "team.create":
        return []
    lines: list[str] = []
    for change in view.get("changes") or []:
        if not isinstance(change, dict):
            continue
        path, after = str(change.get("path") or ""), change.get("after")
        subagents = after.get("subagents") if isinstance(after, dict) else None
        limit = subagents.get("max_concurrent_children") if isinstance(subagents, dict) else None
        if path.startswith("agents.") and isinstance(limit, int):
            agent = path.removeprefix("agents.")
            lines.append(
                sanitize(
                    f"{agent}: subagents.max_concurrent_children={limit} (runs {limit} at once)"
                )
            )
    return lines


def created_agents_line(view: dict[str, Any]) -> str | None:
    """``Created agents (6): cmo, …`` for an applied proposal; ``None`` when it made none.

    Read from the stored diff (an ``agents.<id>`` row with no *before*), never from the
    summary. A closed card is a receipt, so this one line is bounded: the first
    :data:`CREATED_AGENTS_SHOWN` ids, each at most :data:`CREATED_AGENT_ID_CHARS` long,
    then how many more there are.
    """
    if view.get("status") != "applied" or view.get("kind") == "revert":
        return None
    created: list[str] = []
    for change in view.get("changes") or []:
        if not isinstance(change, dict) or change.get("before") is not None:
            continue
        kind, _, agent = str(change.get("path") or "").partition(".")
        if kind == "agents" and agent and "." not in agent:
            created.append(agent)
    if not created:
        return None
    shown = [sanitize(agent)[:CREATED_AGENT_ID_CHARS] for agent in created[:CREATED_AGENTS_SHOWN]]
    more = len(created) - len(shown)
    tail = f", and {more} more (see the AgentOS console)" if more else ""
    return f"Created agents ({len(created)}): {', '.join(shown)}{tail}."


def _expiry(expires_at_ms: Any) -> str:
    try:
        moment = datetime.fromtimestamp(int(expires_at_ms) / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown"
    return moment.strftime("%Y-%m-%d %H:%M UTC")


@dataclass(frozen=True)
class CardText:
    """The card as parts, so each platform can place the agent's words its own way."""

    header: str
    intro: str
    #: Lines rendered from the stored proposal (ids, ops, risks); each is sanitized.
    facts: tuple[str, ...]
    #: The agent's own summary; empty on the short card.
    summary: str
    #: The closing line: expiry while pending, the decision once decided.
    footer: str


def needs_console(view: dict[str, Any]) -> bool:
    """Whether the gateway wants this proposal decided in the console, not in a chat."""
    return bool(view.get("requiresConsole"))


def build_card_text(
    view: dict[str, Any], *, decision_line: str | None = None, short: bool = False
) -> CardText:
    """Compose the card for a proposal ``view`` (the service's camelCase envelope).

    The full card lists every operation field and every risk note. The *short* card is what
    a platform gets when the full one would not fit: the id, who asked, how many changes,
    and where to read them.
    """
    operations = [op for op in (view.get("operations") or []) if isinstance(op, dict)]
    risks = [str(item) for item in (view.get("risks") or [])]
    requester = view.get("requester") or {}
    facts: list[str] = [f"Requested by agent: {sanitize(requester.get('agentId') or 'unknown')}"]
    if short:
        facts.append(f"Changes: {len(operations)}")
    else:
        facts.append(f"Changes ({len(operations)}):")
        for index, operation in enumerate(operations, start=1):
            first, *rest = format_operation_lines(operation)
            facts.append(f"{index}. {first}")
            facts.extend(f"   {line}" for line in rest)
            facts.extend(f"    {line}" for line in _team_lane_lines(view, operation))
        if risks:
            facts.append("Risk notes:")
            facts.extend(f"- {sanitize(item)}" for item in risks)
        else:
            facts.append("Risk notes: none flagged.")
    if short:
        facts.append(f"Risk notes: {len(risks)}")
    pending = decision_line is None
    created = None if pending else created_agents_line(view)
    if created:
        facts.append(created)
    if not pending:
        intro = "This proposal is closed. The buttons are gone."
    elif short:
        intro = TOO_LARGE_LINE
    elif needs_console(view):
        intro = CONSOLE_ONLY_LINE
    else:
        intro = (
            "Nothing changes until you press Approve. Replying yes, or any other message, "
            "does not approve it."
        )
    return CardText(
        header=f"AgentOS setup proposal {view.get('id')}",
        intro=intro,
        facts=tuple(facts),
        summary="" if short else sanitize(view.get("summary") or ""),
        footer=f"Expires {_expiry(view.get('expiresAt'))}." if pending else decision_line or "",
    )


def decision_line(view: dict[str, Any]) -> str | None:
    """The closing line for a decided proposal, in fixed wording; ``None`` while pending."""
    status = view.get("status")
    by = view.get("decidedBy") or {}
    if by.get("channel"):
        who = f"{sanitize(by.get('channel'))} user {sanitize(by.get('senderId') or '?')}"
    elif by:
        who = "the gateway owner in the console"
    else:
        who = "the gateway owner"
    if status == "applied":
        return f"Approved by {who}. The changes were applied."
    if status == "denied":
        return f"Denied by {who}. Nothing changed."
    if status == "expired":
        return "Expired without a decision. Nothing changed."
    if status == "failed":
        code = ((view.get("result") or {}).get("error") or {}).get("code")
        reason = {
            "stale_revision": "the config changed after it was filed",
            "doctor_error": "it would leave the routing config with errors",
            "interrupted": "the gateway stopped while applying it",
        }.get(str(code), "it could not be applied")
        return f"Not applied: {reason}. Nothing changed."
    return None


def _plain(card: CardText) -> str:
    lines = [card.header, card.intro, "", *card.facts, ""]
    if card.summary:
        lines += [
            "The agent wrote the summary below. It is untrusted text, shown as written:",
            f"> {card.summary}",
            "",
        ]
    lines.append(card.footer)
    return "\n".join(lines)


def _units(text: str) -> int:
    """Length in UTF-16 code units: the strictest count any of the platforms uses."""
    return len(text.encode("utf-16-le")) // 2


def _fit(
    view: dict[str, Any], decision: str | None, render: Callable[[CardText], str], limit: int
) -> tuple[str, bool]:
    """The card text, and whether it had to fall back to the short card to fit *limit*."""
    text = render(build_card_text(view, decision_line=decision))
    if _units(text) <= limit:
        return text, False
    return render(build_card_text(view, decision_line=decision, short=True)), True


def _has_buttons(view: dict[str, Any], *, short: bool) -> bool:
    return not short and not needs_console(view)


# ── Telegram ─────────────────────────────────────────────────────────────────


def telegram_card(view: dict[str, Any], chat_id: str) -> dict[str, Any]:
    """``sendMessage`` payload: plain text (no ``parse_mode``), an inline keyboard, no previews.

    No keyboard when the proposal is console-only or the card would not fit 4,096 units.
    """
    pid, digest = str(view["id"]), str(view["contentHash"])
    text, short = _fit(view, None, _plain, TELEGRAM_TEXT_LIMIT)
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "link_preview_options": {"is_disabled": True},
    }
    if _has_buttons(view, short=short):
        payload["reply_markup"] = {
            "inline_keyboard": [
                [
                    {"text": "Approve", "callback_data": button_token(APPROVE, pid, digest)},
                    {"text": "Deny", "callback_data": button_token(DENY, pid, digest)},
                ]
            ]
        }
    return payload


def telegram_closed(view: dict[str, Any], chat_id: str, message_id: Any) -> dict[str, Any]:
    """``editMessageText`` payload for a decided card: plain text, keyboard removed."""
    text, _short = _fit(view, decision_line(view) or "Closed.", _plain, TELEGRAM_TEXT_LIMIT)
    return {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "reply_markup": {"inline_keyboard": []},
        "link_preview_options": {"is_disabled": True},
    }


# ── Slack ────────────────────────────────────────────────────────────────────


def _slack_body(card: CardText) -> str:
    return _plain(card)[len(card.header) + 1 :].strip("\n")


def _slack_blocks(view: dict[str, Any], *, closed: bool) -> list[dict[str, Any]]:
    line = (decision_line(view) or "Closed.") if closed else None
    body, short = _fit(view, line, _slack_body, SLACK_SECTION_LIMIT)
    header = f"AgentOS setup proposal {view.get('id')}"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": False}},
        {"type": "section", "text": {"type": "plain_text", "text": body, "emoji": False}},
    ]
    if not closed and _has_buttons(view, short=short):
        pid, digest = str(view["id"]), str(view["contentHash"])
        blocks.append(
            {
                "type": "actions",
                "block_id": "setup_actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve", "emoji": False},
                        "style": "primary",
                        "action_id": "setup_approve",
                        "value": button_token(APPROVE, pid, digest),
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Deny", "emoji": False},
                        "style": "danger",
                        "action_id": "setup_deny",
                        "value": button_token(DENY, pid, digest),
                    },
                ],
            }
        )
    return blocks


def slack_fallback_text(view: dict[str, Any]) -> str:
    """The notification text: fixed wording and the id; no agent text, nothing to parse."""
    return f"AgentOS setup proposal {view.get('id')} needs your decision."


def slack_card(view: dict[str, Any], user_id: str) -> dict[str, Any]:
    """``chat.postMessage`` payload to the user's id (opens their DM)."""
    return {
        "channel": user_id,
        "text": slack_fallback_text(view),
        "blocks": _slack_blocks(view, closed=False),
        "mrkdwn": False,
        "link_names": False,
        "unfurl_links": False,
        "unfurl_media": False,
    }


def slack_closed(view: dict[str, Any], channel: str, ts: str) -> dict[str, Any]:
    """``chat.update`` payload for a decided card: no actions block."""
    return {
        "channel": channel,
        "ts": ts,
        "text": slack_fallback_text(view),
        "blocks": _slack_blocks(view, closed=True),
    }


# ── Discord ──────────────────────────────────────────────────────────────────


def _code_block(lines: list[str]) -> str:
    """Agent-influenced lines inside a code block: no markdown, no mentions, no links."""
    text = "\n".join(line.replace("`", "'") for line in lines)
    return f"```\n{text}\n```"


def _discord_render(card: CardText) -> str:
    body = [*card.facts]
    if card.summary:
        body += ["", "The agent wrote this summary (untrusted):", f"> {card.summary}"]
    return f"**{card.header}**\n{card.intro}\n{_code_block(body)}\n{card.footer}"


def discord_content(view: dict[str, Any], *, decision: str | None = None) -> str:
    return _fit(view, decision, _discord_render, DISCORD_CONTENT_LIMIT)[0]


def discord_card(view: dict[str, Any]) -> dict[str, Any]:
    """Message payload for ``POST /channels/{dm}/messages``: components, no mentions, no embeds.

    No components when the proposal is console-only or the card would not fit 2,000 units.
    """
    pid, digest = str(view["id"]), str(view["contentHash"])
    content, short = _fit(view, None, _discord_render, DISCORD_CONTENT_LIMIT)
    components: list[dict[str, Any]] = []
    if _has_buttons(view, short=short):
        components = [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 3,
                        "label": "Approve",
                        "custom_id": button_token(APPROVE, pid, digest),
                    },
                    {
                        "type": 2,
                        "style": 4,
                        "label": "Deny",
                        "custom_id": button_token(DENY, pid, digest),
                    },
                ],
            }
        ]
    return {
        "content": content,
        "components": components,
        "allowed_mentions": {"parse": []},
        "flags": 4,
    }


def discord_closed(view: dict[str, Any]) -> dict[str, Any]:
    """Message edit for a decided card: components removed."""
    return {
        "content": discord_content(view, decision=decision_line(view) or "Closed."),
        "components": [],
        "allowed_mentions": {"parse": []},
    }


def closed_plain_text(view: dict[str, Any]) -> str:
    """The decided card as plain text, for an adapter without a richer closed form."""
    return _fit(view, decision_line(view) or "Closed.", _plain, TELEGRAM_TEXT_LIMIT)[0]


__all__ = [
    "APPROVE",
    "DENY",
    "HASH_PREFIX_CHARS",
    "TOKEN_PREFIX",
    "ButtonPress",
    "CardText",
    "build_card_text",
    "button_token",
    "carries_setup_token",
    "closed_plain_text",
    "created_agents_line",
    "decision_line",
    "defang",
    "format_operation_lines",
    "needs_console",
    "discord_card",
    "discord_closed",
    "format_operation",
    "parse_button_token",
    "sanitize",
    "slack_card",
    "slack_closed",
    "slack_fallback_text",
    "telegram_card",
    "telegram_closed",
]
