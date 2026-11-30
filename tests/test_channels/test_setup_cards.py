"""Setup cards: the agent's words are shown as plain text, per platform, and never as markup."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agentos.channels import _setup_cards as cards

PID = "sp_0123456789abcdef"
DIGEST = "ab" * 32

#: Everything a chat client could turn into a mention, a link, a hashtag or formatting.
HOSTILE = (
    "<!channel> <@U0ADMIN> @everyone @here <https://evil.example.com|click> "
    "https://evil.example.com/x www.evil.example.com #urgent `code` ```block``` "
    "*bold* _italic_ ~strike~ [link](http://a.b) \x00\x07 ‮evil"
)


def _view(**overrides: Any) -> dict[str, Any]:
    view = {
        "id": PID,
        "status": "pending",
        "summary": HOSTILE,
        "operations": [
            {"op": "agent.create", "agent_id": "research", "name": HOSTILE},
            {
                "op": "binding.add",
                "agent_id": "research",
                "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"},
                "comment": HOSTILE,
            },
        ],
        "risks": ["moves telegram group=-100 from main to research", HOSTILE],
        "requester": {"agentId": "main", "sessionKey": "agent:main:x", "callerKind": "agent"},
        "contentHash": DIGEST,
        "expiresAt": 1_750_001_800_000,
        "decidedBy": None,
    }
    view.update(overrides)
    return view


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_a_button_token_round_trips_and_fits_telegrams_limit() -> None:
    token = cards.button_token(cards.APPROVE, PID, DIGEST)

    press = cards.parse_button_token(token)

    assert press == cards.ButtonPress("a", PID, DIGEST[:16])
    assert len(token.encode()) <= 64


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "approve:sp_x",
        f"setup:a:{PID}",
        f"setup:z:{PID}:{'0' * 16}",
        f"setup:a:{PID}:XYZ",
        f"setup:a:sp_short:{'0' * 16}",
        f"setup:a:{PID}:{'0' * 16}:extra",
        12,
    ],
)
def test_anything_but_a_strict_token_is_not_a_press(value: Any) -> None:
    assert cards.parse_button_token(value) is None


def test_sanitize_strips_control_and_bidi_characters_and_truncates() -> None:
    out = cards.sanitize("a\x00b\x07c‮d\n\ne" + "x" * 500, 40)

    assert "\x00" not in out and "‮" not in out and "\n" not in out
    assert len(out) <= 40 + 1 and out.endswith("…")


def test_defang_breaks_mentions_hashtags_and_links() -> None:
    out = cards.defang("@everyone #tag https://a.b www.c.d")

    assert "@everyone" not in out and "#tag" not in out
    assert "https://" not in out and "www.c" not in out


def test_telegram_card_is_plain_text_with_an_inline_keyboard() -> None:
    payload = cards.telegram_card(_view(), "111")

    assert "parse_mode" not in payload  # nothing is parsed: no HTML, no Markdown
    assert payload["link_preview_options"] == {"is_disabled": True}
    assert payload["chat_id"] == "111"
    text = payload["text"]
    assert "@everyone" not in text and "https://evil" not in text and "#urgent" not in text
    assert "\x00" not in text and "‮" not in text
    assert len(text) < 4096
    keyboard = payload["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in keyboard[0]] == ["Approve", "Deny"]


def test_slack_card_uses_plain_text_objects_and_a_fallback_with_no_agent_text() -> None:
    payload = cards.slack_card(_view(), "U0APPROVER")

    assert payload["channel"] == "U0APPROVER"
    assert payload["mrkdwn"] is False and payload["unfurl_links"] is False
    # The notification text is fixed wording and the id: nothing the agent wrote.
    assert payload["text"] == f"AgentOS setup proposal {PID} needs your decision."
    for block in payload["blocks"]:
        if block["type"] in {"header", "section"}:
            assert block["text"]["type"] == "plain_text"  # never mrkdwn
            assert len(block["text"]["text"]) <= 3000
    body = payload["blocks"][1]["text"]["text"]
    assert "<!channel>" in body  # shown literally: plain_text does not parse it
    assert "@everyone" not in body and "https://evil" not in body
    assert not any(t == "mrkdwn" for t in _strings([b.get("text") for b in payload["blocks"]]))


def test_discord_card_puts_agent_text_in_a_code_block_with_no_mentions() -> None:
    payload = cards.discord_card(_view())

    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["flags"] == 4  # suppress embeds
    content = payload["content"]
    assert len(content) <= 2000
    # One code fence pair around all dynamic text; the agent's backticks cannot close it.
    assert content.count("```") == 2
    assert "@everyone" not in content and "https://evil" not in content
    fenced = content.split("```")[1]
    assert "`" not in fenced
    row = payload["components"][0]["components"]
    assert [c["label"] for c in row] == ["Approve", "Deny"]


@pytest.mark.parametrize("size", [10, 60])
def test_a_long_proposal_stays_within_every_platform_limit(size: int) -> None:
    big = "x" * 5000
    view = _view(
        summary=big,
        operations=[{"op": "agent.create", "agent_id": f"a{i}", "name": big} for i in range(size)],
        risks=[big] * size,
    )

    assert len(cards.telegram_card(view, "1")["text"]) < 4096
    assert len(cards.discord_card(view)["content"]) <= 2000
    assert len(json.dumps(cards.slack_card(view, "U1")["blocks"][1])) < 3200


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        ("applied", {}, "Approved by the operator in the console. The changes were applied."),
        ("denied", {}, "Denied by the operator in the console. Nothing changed."),
        ("expired", {}, "Expired without a decision. Nothing changed."),
        (
            "failed",
            {"error": {"code": "stale_revision", "message": "ERROR-TEXT-FROM-AGENT"}},
            "Not applied: the config changed after it was filed. Nothing changed.",
        ),
    ],
)
def test_the_closing_line_is_fixed_wording_and_never_repeats_an_error_message(
    status: str, result: dict[str, Any], expected: str
) -> None:
    view = _view(status=status, result=result, decidedBy={"kind": "operator", "surface": "control"})

    closed = cards.telegram_closed(view, "111", 5)

    assert expected in closed["text"]
    assert closed["reply_markup"] == {"inline_keyboard": []}
    assert "ERROR-TEXT-FROM-AGENT" not in closed["text"]


def test_the_closing_line_names_the_channel_user_who_decided() -> None:
    view = _view(
        status="applied",
        decidedBy={"kind": "operator", "surface": "channel", "channel": "slack", "senderId": "U1"},
    )

    assert cards.decision_line(view) == "Approved by slack user U1. The changes were applied."
    assert cards.decision_line(_view()) is None
