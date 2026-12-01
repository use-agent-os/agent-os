"""Setup cards: the agent's words are shown as plain text, per platform, and never as markup."""

from __future__ import annotations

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


def test_sanitize_strips_control_and_bidi_characters_and_never_cuts() -> None:
    out = cards.sanitize("a\x00b\x07c\u202ed\n\ne" + "x" * 500)

    assert "\x00" not in out and "\u202e" not in out and "\n" not in out
    assert out.endswith("x" * 500) and "…" not in out


@pytest.mark.parametrize(
    "char",
    [
        "\u200b",  # zero-width space
        "\u200c",  # zero-width non-joiner
        "\u200d",  # zero-width joiner
        "\u200e",  # left-to-right mark
        "\u200f",  # right-to-left mark
        "\u061c",  # Arabic letter mark
        "\u2060",  # word joiner
        "\u2064",  # invisible plus
        "\ufeff",  # byte order mark
        "\u00ad",  # soft hyphen
        "\u202a",  # LRE
        "\u2066",  # LRI
        "\u2028",  # line separator
        "\u2029",  # paragraph separator
        "\U000e0041",  # tag latin capital A
        "\U000e007f",  # cancel tag
        "\x85",  # next line
        "\x1b",  # escape
    ],
)
def test_sanitize_removes_every_invisible_character_category(char: str) -> None:
    out = cards.sanitize(f"Approve{char}this{char}one")

    assert out == "Approve this one"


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

    telegram = cards.telegram_card(view, "1")
    discord = cards.discord_card(view)
    slack = cards.slack_card(view, "U1")
    assert len(telegram["text"]) <= 4096
    assert len(discord["content"]) <= 2000
    assert len(slack["blocks"][1]["text"]["text"]) <= 3000
    # Too large to read in full: no way to approve it from here, and the card says so.
    assert "reply_markup" not in telegram
    assert discord["components"] == []
    assert [b["type"] for b in slack["blocks"]] == ["header", "section"]
    for text in (
        telegram["text"],
        discord["content"],
        slack["blocks"][1]["text"]["text"],
    ):
        assert "too large for chat" in text and "AgentOS console" in text


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        ("applied", {}, "Approved by the gateway owner in the console. The changes were applied."),
        ("denied", {}, "Denied by the gateway owner in the console. Nothing changed."),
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


def _team_changes(agents: list[str]) -> list[dict[str, Any]]:
    return [
        *({"path": f"agents.{agent}", "before": None, "after": {"id": agent}} for agent in agents),
        {"path": "agents.main.allow_agents", "before": [], "after": agents},
        {"path": "agents.old", "before": {"id": "old"}, "after": {"id": "old", "model": "m"}},
        {"path": "bindings.telegram:group:-100", "before": None, "after": {"agent_id": "cmo"}},
    ]


def test_the_closed_card_names_the_agents_the_proposal_created_on_every_platform() -> None:
    team = ["cmo", "researcher", "content", "designer", "seo", "reviewer"]
    by = {"kind": "operator", "surface": "channel", "channel": "tg", "senderId": "4242"}
    view = _view(status="applied", changes=_team_changes(team), decidedBy=by)
    line = "Created agents (6): cmo, researcher, content, designer, seo, reviewer."

    assert cards.created_agents_line(view) == line
    closed = {
        "telegram": cards.telegram_closed(view, "111", 5)["text"],
        "slack": cards.slack_closed(view, "D1", "1.2")["blocks"][1]["text"]["text"],
        "discord": cards.discord_closed(view)["content"],
        "plain": cards.closed_plain_text(view),
    }
    for platform, text in closed.items():
        assert line in text, platform
        assert "Approved by tg user 4242. The changes were applied." in text, platform
    # On Discord the ids sit inside the code block, like every other proposal text.
    assert closed["discord"].index(line) < closed["discord"].rindex("```")
    # The open card, and a card closed any other way, list nothing as created.
    pending = _view(changes=_team_changes(team))
    assert "Created agents" not in cards.telegram_card(pending, "1")["text"]
    for status in ("denied", "expired", "failed"):
        other = _view(status=status, changes=_team_changes(team), decidedBy=by)
        assert cards.created_agents_line(other) is None
        assert "Created agents" not in cards.telegram_closed(other, "111", 5)["text"]
    assert cards.created_agents_line(_view(status="applied", changes=[])) is None
    undo = _view(status="applied", kind="revert", changes=_team_changes(team))
    assert cards.created_agents_line(undo) is None


def test_the_created_agents_line_is_bounded_and_sanitised() -> None:
    many = [f"agent-{i:03d}" for i in range(40)]
    line = cards.created_agents_line(_view(status="applied", changes=_team_changes(many)))

    assert line is not None
    assert line.startswith("Created agents (40): agent-000, ")
    assert "agent-011" in line and "agent-012" not in line
    assert line.endswith(", and 28 more (see the AgentOS console).")

    hostile = cards.created_agents_line(
        _view(
            status="applied",
            changes=[
                {"path": "agents.@everyone\u202e\nhttps://evil", "before": None, "after": {}},
                {"path": f"agents.{'x' * 500}", "before": None, "after": {}},
            ],
        )
    )
    assert hostile is not None
    assert "@everyone" not in hostile and "://" not in hostile
    assert "\u202e" not in hostile and "\n" not in hostile
    assert len(hostile) < 200

    # A card too large for the platform falls back to the short card and keeps the line.
    huge = _view(
        status="applied",
        operations=[{"op": "agent.set", "agent_id": "c", "model": "m" * 6000}],
        changes=_team_changes(many),
    )
    closed = cards.telegram_closed(huge, "111", 5)["text"]
    assert len(closed) <= 4096 and line in closed


# ── Nothing is cut; what does not fit has no buttons ────────────────────────────


def _padded(target: int, render: Any) -> dict[str, Any]:
    """A view whose rendered card is exactly *target* units long (plain ASCII filler)."""
    base = len(render(_plain_view(0)))
    return _plain_view(target - base)


def _plain_view(filler: int) -> dict[str, Any]:
    return _view(
        summary="s",
        operations=[{"op": "agent.set", "agent_id": "research", "model": "m" * filler}],
        risks=[],
    )


def test_a_long_allow_agents_list_is_shown_in_full_or_the_card_has_no_buttons() -> None:
    agents = [f"agent-{i:03d}" for i in range(40)]
    view = _view(
        operations=[{"op": "agent.set", "agent_id": "coordinator", "allow_agents": agents}],
        risks=[f"lets coordinator hand work to {', '.join(agents)}"],
    )

    text = cards.telegram_card(view, "1")
    assert "reply_markup" in text  # it fits, so it is offered...
    assert all(name in text["text"] for name in agents)  # ...with every name on the card
    assert "…" not in text["text"] and "more" not in text["text"]

    huge = _view(
        operations=[
            {
                "op": "agent.set",
                "agent_id": "coordinator",
                "allow_agents": [f"agent-{i:05d}" for i in range(600)],
            }
        ],
        risks=[],
    )
    for payload in (cards.telegram_card(huge, "1"), cards.discord_card(huge)):
        assert "reply_markup" not in payload and payload.get("components", []) == []
    assert "agent-00599" not in cards.telegram_card(huge, "1")["text"]  # not shown half-way either


def test_every_operation_and_risk_note_is_listed_not_just_the_first_ones() -> None:
    operations = [{"op": "agent.create", "agent_id": f"a{i}"} for i in range(10)]
    risks = [f"risk number {i}" for i in range(9)]

    text = cards.telegram_card(_view(operations=operations, risks=risks), "1")["text"]

    assert "10. agent.create" in text
    assert "risk number 8" in text and "more in the console" not in text


def test_each_operation_field_is_its_own_line() -> None:
    lines = cards.format_operation_lines(
        {"op": "agent.set", "agent_id": "ops", "allow_agents": ["a", "b"], "model": "x"}
    )

    assert lines == ["agent.set", "    agent_id=ops", "    allow_agents=[a, b]", "    model=x"]


def test_a_long_field_value_is_not_cut_at_200_characters() -> None:
    value = "x" * 700
    view = _view(operations=[{"op": "agent.create", "agent_id": "a", "name": value}], risks=[])

    assert value in cards.telegram_card(view, "1")["text"]


def test_telegram_keeps_its_buttons_at_the_4096_boundary_and_drops_them_one_over() -> None:
    at_limit = _padded(4096, lambda v: cards.telegram_card(v, "1")["text"])
    over = _plain_view(len(at_limit["operations"][0]["model"]) + 1)

    kept = cards.telegram_card(at_limit, "1")
    dropped = cards.telegram_card(over, "1")

    assert len(kept["text"]) == 4096 and "reply_markup" in kept
    assert len(dropped["text"]) < 4096 and "reply_markup" not in dropped
    assert "too large for chat" in dropped["text"]


def test_discord_keeps_its_buttons_at_2000_and_slack_at_3000_and_drops_them_one_over() -> None:
    d_ok = cards.discord_card(_padded(2000, lambda v: cards.discord_card(v)["content"]))
    s_ok = cards.slack_card(
        _padded(3000, lambda v: cards.slack_card(v, "U")["blocks"][1]["text"]["text"]), "U"
    )
    assert len(d_ok["content"]) == 2000 and d_ok["components"]
    assert len(s_ok["blocks"][1]["text"]["text"]) == 3000 and len(s_ok["blocks"]) == 3

    d_over = cards.discord_card(_plain_view(2000))
    assert d_over["components"] == [] and "too large for chat" in d_over["content"]
    s_over = cards.slack_card(_plain_view(3000), "U")
    assert (
        len(s_over["blocks"]) == 2 and "too large for chat" in s_over["blocks"][1]["text"]["text"]
    )


def test_defang_is_counted_in_the_limit() -> None:
    # "@" becomes two characters on the card: 2000 of them cannot fit a 4,096 limit.
    view = _view(operations=[{"op": "agent.create", "agent_id": "a", "name": "@" * 2100}], risks=[])

    payload = cards.telegram_card(view, "1")

    assert "reply_markup" not in payload and len(payload["text"]) <= 4096


def test_a_proposal_that_needs_the_console_has_cards_without_buttons_on_every_platform() -> None:
    view = _view(requiresConsole=True, summary="s")

    telegram, discord, slack = (
        cards.telegram_card(view, "1"),
        cards.discord_card(view),
        cards.slack_card(view, "U"),
    )

    assert "reply_markup" not in telegram and discord["components"] == []
    assert [b["type"] for b in slack["blocks"]] == ["header", "section"]
    for text in (telegram["text"], discord["content"], slack["blocks"][1]["text"]["text"]):
        assert "cannot be approved from chat" in text and "AgentOS console" in text
        assert "press Approve" not in text
    # The card still lists what it would change: the operator reads it, then goes to the console.
    assert "agent.create" in telegram["text"]


def test_a_setup_token_is_recognised_in_any_interactive_payload() -> None:
    token = cards.button_token(cards.APPROVE, PID, DIGEST)

    assert cards.carries_setup_token({"inline_keyboard": [[{"callback_data": token}]]})
    assert cards.carries_setup_token([{"type": 1, "components": [{"custom_id": token}]}])
    assert not cards.carries_setup_token({"inline_keyboard": [[{"callback_data": "approve:x"}]]})
