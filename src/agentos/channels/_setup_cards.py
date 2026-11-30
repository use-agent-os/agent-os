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

This module builds payloads. It sends nothing and holds no state.
"""

from __future__ import annotations

import re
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

ZWSP = "​"
MAX_SUMMARY_CHARS = 300
MAX_LINE_CHARS = 200
MAX_OPERATION_LINES = 10
MAX_RISK_LINES = 6

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ‪-‮⁦-⁩]")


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


def defang(text: str) -> str:
    """Break the sequences a chat client turns into a mention, hashtag or link."""
    return (
        text.replace("@", "@" + ZWSP)
        .replace("#", "#" + ZWSP)
        .replace("://", ":/" + ZWSP + "/")
        .replace("www.", "www" + ZWSP + ".")
    )


def sanitize(text: Any, limit: int = MAX_LINE_CHARS) -> str:
    """One line of plain text: no control or bidi characters, defanged, at most *limit* chars."""
    flat = " ".join(_CONTROL_RE.sub(" ", str(text)).split())
    if len(flat) > limit:
        flat = flat[: max(limit - 1, 0)].rstrip() + "…"
    return defang(flat)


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


def format_operation(operation: dict[str, Any]) -> str:
    """``agent.create agent_id=research role=researcher``: the op, then its fields."""
    name = sanitize(operation.get("op", "?"), 40)
    fields = " ".join(f"{key}={_value(value)}" for key, value in operation.items() if key != "op")
    return sanitize(f"{name} {fields}".strip())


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
    summary: str
    #: The closing line: expiry while pending, the decision once decided.
    footer: str


def build_card_text(view: dict[str, Any], *, decision_line: str | None = None) -> CardText:
    """Compose the card for a proposal ``view`` (the service's camelCase envelope)."""
    operations = [op for op in (view.get("operations") or []) if isinstance(op, dict)]
    risks = [str(item) for item in (view.get("risks") or [])]
    requester = view.get("requester") or {}
    facts: list[str] = [
        f"Requested by agent: {sanitize(requester.get('agentId') or 'unknown', 64)}"
    ]
    facts.append(f"Changes ({len(operations)}):")
    for index, operation in enumerate(operations[:MAX_OPERATION_LINES], start=1):
        facts.append(f"{index}. {format_operation(operation)}")
    if risks:
        facts.append("Risk notes:")
        facts.extend(f"- {sanitize(item)}" for item in risks[:MAX_RISK_LINES])
        if len(risks) > MAX_RISK_LINES:
            facts.append(f"- and {len(risks) - MAX_RISK_LINES} more in the console")
    else:
        facts.append("Risk notes: none flagged.")
    pending = decision_line is None
    return CardText(
        header=f"AgentOS setup proposal {view.get('id')}",
        intro=(
            "Nothing changes until you press Approve. Replying yes, or any other message, "
            "does not approve it."
            if pending
            else "This proposal is closed. The buttons are gone."
        ),
        facts=tuple(facts),
        summary=sanitize(view.get("summary") or "", MAX_SUMMARY_CHARS),
        footer=f"Expires {_expiry(view.get('expiresAt'))}." if pending else decision_line or "",
    )


def decision_line(view: dict[str, Any]) -> str | None:
    """The closing line for a decided proposal, in fixed wording; ``None`` while pending."""
    status = view.get("status")
    by = view.get("decidedBy") or {}
    if by.get("channel"):
        who = f"{sanitize(by.get('channel'), 40)} user {sanitize(by.get('senderId') or '?', 64)}"
    elif by:
        who = "the operator in the console"
    else:
        who = "the operator"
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
    return "\n".join(
        [
            card.header,
            card.intro,
            "",
            *card.facts,
            "",
            "The agent wrote the summary below. It is untrusted text, shown as written:",
            f"> {card.summary}",
            "",
            card.footer,
        ]
    )


# ── Telegram ─────────────────────────────────────────────────────────────────


def telegram_card(view: dict[str, Any], chat_id: str) -> dict[str, Any]:
    """``sendMessage`` payload: plain text (no ``parse_mode``), an inline keyboard, no previews."""
    pid, digest = str(view["id"]), str(view["contentHash"])
    return {
        "chat_id": chat_id,
        "text": _plain(build_card_text(view)),
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "Approve", "callback_data": button_token(APPROVE, pid, digest)},
                    {"text": "Deny", "callback_data": button_token(DENY, pid, digest)},
                ]
            ]
        },
        "link_preview_options": {"is_disabled": True},
    }


def telegram_closed(view: dict[str, Any], chat_id: str, message_id: Any) -> dict[str, Any]:
    """``editMessageText`` payload for a decided card: plain text, keyboard removed."""
    return {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": _plain(build_card_text(view, decision_line=decision_line(view) or "Closed.")),
        "reply_markup": {"inline_keyboard": []},
        "link_preview_options": {"is_disabled": True},
    }


# ── Slack ────────────────────────────────────────────────────────────────────

_SLACK_TEXT_LIMIT = 2900


def _slack_blocks(view: dict[str, Any], *, closed: bool) -> list[dict[str, Any]]:
    line = decision_line(view) if closed else None
    card = build_card_text(view, decision_line=line or ("Closed." if closed else None))
    body = _plain(card)[len(card.header) + 1 :].strip("\n")
    body = body[:_SLACK_TEXT_LIMIT]
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": card.header, "emoji": False}},
        {"type": "section", "text": {"type": "plain_text", "text": body, "emoji": False}},
    ]
    if not closed:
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

_DISCORD_BLOCK_LIMIT = 1500


def _code_block(lines: list[str]) -> str:
    """Agent-influenced lines inside a code block: no markdown, no mentions, no links."""
    text = "\n".join(line.replace("`", "'") for line in lines)[:_DISCORD_BLOCK_LIMIT]
    return f"```\n{text}\n```"


def discord_content(view: dict[str, Any], *, decision: str | None = None) -> str:
    card = build_card_text(view, decision_line=decision)
    return (
        f"**{card.header}**\n{card.intro}\n"
        + _code_block(
            [*card.facts, "", "The agent wrote this summary (untrusted):", f"> {card.summary}"]
        )
        + f"\n{card.footer}"
    )


def discord_card(view: dict[str, Any]) -> dict[str, Any]:
    """Message payload for ``POST /channels/{dm}/messages``: components, no mentions, no embeds."""
    pid, digest = str(view["id"]), str(view["contentHash"])
    return {
        "content": discord_content(view),
        "components": [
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
        ],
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
    return _plain(build_card_text(view, decision_line=decision_line(view) or "Closed."))


__all__ = [
    "APPROVE",
    "DENY",
    "HASH_PREFIX_CHARS",
    "TOKEN_PREFIX",
    "ButtonPress",
    "CardText",
    "build_card_text",
    "button_token",
    "closed_plain_text",
    "decision_line",
    "defang",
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
