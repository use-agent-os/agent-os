"""Setup proposals decided from Telegram, Slack and Discord direct messages.

Real adapters, a real service and a scratch config; only the HTTP layer is fake
(``setup_rig``). Each test names the rule it pins.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.channels.types import IncomingMessage
from agentos.gateway import setup_proposals as sp
from agentos.gateway.channel_dispatch import _answer_setup_code_command
from tests.test_channels.setup_rig import (
    DISCORD_APPROVER,
    SLACK_APPROVER,
    TELEGRAM_APPROVER,
    Rig,
)

CONSOLE = sp.Decider(conn_id="console-1", surface="control")


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rig = await Rig.create(tmp_path, monkeypatch)
    yield rig
    await rig.close()


def _agents(rig: Rig) -> set[str]:
    return {entry.id for entry in rig.cfg.agents}


async def _status(rig: Rig, view: dict[str, Any]) -> str:
    return str((await rig.service.get(view["id"]))["status"])


# ── Delivery: DM only, to the approvers only ─────────────────────────────────


async def test_a_new_proposal_becomes_a_dm_card_for_each_approver(rig: Rig) -> None:
    view = await rig.file()

    [telegram] = rig.http.of("telegram", "sendMessage")
    assert telegram["json"]["chat_id"] == TELEGRAM_APPROVER  # a private chat's id is the user's
    buttons = telegram["json"]["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in buttons] == ["Approve", "Deny"]
    assert buttons[0]["callback_data"] == f"setup:a:{view['id']}:{view['contentHash'][:16]}"
    assert buttons[1]["callback_data"] == f"setup:d:{view['id']}:{view['contentHash'][:16]}"
    assert len(buttons[0]["callback_data"].encode()) <= 64  # Telegram's limit

    [post] = rig.http.of("slack", "chat.postMessage")
    assert post["json"]["channel"] == SLACK_APPROVER  # a user id opens that user's DM
    actions = next(b for b in post["json"]["blocks"] if b["type"] == "actions")
    assert [e["action_id"] for e in actions["elements"]] == ["setup_approve", "setup_deny"]

    [opened] = rig.http.of("discord", "open_dm")
    assert opened["json"] == {"recipient_id": DISCORD_APPROVER}
    [message] = rig.http.of("discord", "message_post")
    row = message["json"]["components"][0]["components"]
    assert [c["label"] for c in row] == ["Approve", "Deny"]
    assert message["json"]["allowed_mentions"] == {"parse": []}


async def test_the_card_has_fixed_wording_the_id_the_ops_the_risks_and_the_expiry(
    rig: Rig,
) -> None:
    view = await rig.file()

    text = rig.http.of("telegram", "sendMessage")[0]["json"]["text"]

    assert text.startswith(f"AgentOS setup proposal {view['id']}\nNothing changes until you press")
    assert "Replying yes, or any other message, does not approve it." in text
    assert "1. team.create\n       prefix=research" in text
    assert "2. binding.add\n       agent_id=research-coordinator" in text
    assert "Risk notes:" in text
    assert "Expires 2025-06-15 15:36 UTC." in text
    # The agent's words come last, under a line that says so.
    assert text.index("untrusted text") > text.index("Changes (2):")
    assert "> Set up a research team" in text


async def test_a_group_or_channel_id_listed_as_an_approver_never_gets_a_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(
        tmp_path,
        monkeypatch,
        telegram_approvers=["-1001234567890"],  # a supergroup
        slack_approvers=["C0GENERAL", "G0PRIVATE"],  # a channel and a private channel
        discord_approvers=["not-a-snowflake"],
    )
    try:
        await rig.file()
        assert rig.http.calls == []
    finally:
        await rig.close()


async def test_no_approvers_means_no_cards_and_no_traffic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(
        tmp_path,
        monkeypatch,
        telegram_approvers=[],
        slack_approvers=[],
        discord_approvers=[],
        email_approvers=[],
    )
    try:
        view = await rig.file()
        assert rig.http.calls == []
        assert rig.approvals.approval_channels() == {"buttons": [], "codes": []}
        assert await _status(rig, view) == "pending"
    finally:
        await rig.close()


async def test_an_approver_the_channel_does_not_admit_gets_no_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(
        tmp_path, monkeypatch, telegram_approvers=["999"], slack_approvers=["U0STRANGER"]
    )
    try:
        await rig.file()
        assert rig.http.of("telegram") == []
        assert rig.http.of("slack") == []
        assert len(rig.http.of("discord", "message_post")) == 1
    finally:
        await rig.close()


async def test_an_approver_who_cannot_be_messaged_is_skipped_and_the_rest_still_get_cards(
    rig: Rig,
) -> None:
    rig.cannot_dm = {TELEGRAM_APPROVER, DISCORD_APPROVER}

    view = await rig.file()

    assert await _status(rig, view) == "pending"
    assert rig.approvals._cards[view["id"]][0].channel == "slack"
    assert len(rig.approvals._cards[view["id"]]) == 1


async def test_a_disabled_channel_entry_sends_nothing(rig: Rig) -> None:
    rig.cfg.channels.channels[0].enabled = False  # telegram

    await rig.file()

    assert rig.http.of("telegram") == []
    assert len(rig.http.of("slack", "chat.postMessage")) == 1


# ── Pressing: who, where, once ───────────────────────────────────────────────


async def test_an_approver_pressing_approve_in_a_dm_applies_the_proposal(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])

    stored = await rig.service.get(view["id"])
    assert stored["status"] == "applied"
    assert {"research-coordinator", "research-researcher"} <= _agents(rig)
    assert stored["decidedBy"] == {
        "kind": "operator",
        "connId": f"channel:telegram:{TELEGRAM_APPROVER}",
        "surface": "channel",
        "channel": "telegram",
        "senderId": TELEGRAM_APPROVER,
    }
    assert rig.answers("telegram") == ["Approved. The changes were applied."]
    assert any("approved setup proposal" in text for _, text, _ in rig.sessions.messages)


@pytest.mark.parametrize("platform", ["slack", "discord"])
async def test_approve_works_on_slack_and_discord_too(rig: Rig, platform: str) -> None:
    view = await rig.file()
    endpoint = "chat.postMessage" if platform == "slack" else "message_post"

    token = rig.tokens(platform, endpoint)["approve"]
    await (rig.press_slack if platform == "slack" else rig.press_discord)(token)

    assert await _status(rig, view) == "applied"
    assert rig.answers(platform) == ["Approved. The changes were applied."]


async def test_deny_from_a_dm_ends_the_proposal_without_changing_config(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_slack(rig.tokens("slack", "chat.postMessage")["deny"])

    stored = await rig.service.get(view["id"])
    assert stored["status"] == "denied"
    assert stored["decidedBy"]["channel"] == "slack"
    assert _agents(rig) == set()
    assert rig.answers("slack") == ["Denied. Nothing changed."]


async def test_a_press_from_a_group_chat_is_refused_even_for_an_approver(rig: Rig) -> None:
    view = await rig.file()
    t_tok = rig.tokens("telegram", "sendMessage")["approve"]
    s_tok = rig.tokens("slack", "chat.postMessage")["approve"]
    d_tok = rig.tokens("discord", "message_post")["approve"]

    # The approver, in a supergroup / a public channel / a guild channel.
    await rig.press_telegram(t_tok, chat_id="-1001234567890", chat_type="supergroup")
    await rig.press_slack(s_tok, channel="C0GENERAL")
    await rig.press_discord(d_tok, guild_id="guild-1")

    assert await _status(rig, view) == "pending"
    assert _agents(rig) == set()
    dm_only = "Setup proposals can only be decided in a direct message with this bot."
    assert rig.answers("telegram") == [dm_only]
    assert rig.answers("slack") == [dm_only]
    assert rig.answers("discord") == [dm_only]


async def test_a_private_chat_that_is_not_the_senders_own_is_not_a_dm(rig: Rig) -> None:
    view = await rig.file()

    # A Telegram private chat whose id differs from the presser's: someone else's chat.
    await rig.press_telegram(
        rig.tokens("telegram", "sendMessage")["approve"], chat_id="555", chat_type="private"
    )

    assert await _status(rig, view) == "pending"


async def test_a_press_from_an_admitted_user_who_is_not_an_approver_is_refused(rig: Rig) -> None:
    view = await rig.file()

    # "333", "U0OTHER" and "...002" are admitted senders of their channels, not approvers.
    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"], user="333")
    await rig.press_slack(rig.tokens("slack", "chat.postMessage")["approve"], user="U0OTHER")
    await rig.press_discord(
        rig.tokens("discord", "message_post")["approve"], user="222000000000000002"
    )

    assert await _status(rig, view) == "pending"
    refusal = "You are not a setup approver for this bot."
    assert rig.answers("telegram") == [refusal]
    assert rig.answers("slack") == [refusal]
    assert rig.answers("discord") == [refusal]


async def test_an_approver_the_channel_stopped_admitting_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(tmp_path, monkeypatch)
    try:
        view = await rig.file()
        token = rig.tokens("telegram", "sendMessage")["approve"]
        rig.telegram.pairing_store.admitted.discard(TELEGRAM_APPROVER)  # pairing revoked

        await rig.press_telegram(token)

        assert await _status(rig, view) == "pending"
        assert rig.answers("telegram") == ["You are not an admitted sender for this bot."]
    finally:
        await rig.close()


async def test_removing_an_approver_from_config_takes_effect_on_the_next_press(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("slack", "chat.postMessage")["approve"]
    rig.cfg.channels.channels[1].setup_approvers = []  # slack

    await rig.press_slack(token)

    assert await _status(rig, view) == "pending"


@pytest.mark.parametrize("sender", ["", "unknown"])
async def test_a_press_with_no_real_sender_is_refused(rig: Rig, sender: str) -> None:
    view = await rig.file()

    result = await rig.approvals.handle_press(
        "slack",
        sender_id=sender,
        is_dm=True,
        admitted=True,
        token=rig.tokens("slack", "chat.postMessage")["approve"],
    )

    assert not result.ok
    assert await _status(rig, view) == "pending"


async def test_a_replayed_press_is_refused_and_applies_once(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("telegram", "sendMessage")["approve"]

    await rig.press_telegram(token)
    await rig.press_telegram(token)

    assert rig.answers("telegram") == [
        "Approved. The changes were applied.",
        "That setup proposal is already decided or expired.",
    ]
    assert await _status(rig, view) == "applied"
    assert len([e for e in rig.cfg.agents if e.id == "research-coordinator"]) == 1


async def test_a_denied_proposal_cannot_be_approved_by_an_old_button(rig: Rig) -> None:
    view = await rig.file()
    tokens = rig.tokens("telegram", "sendMessage")

    await rig.press_telegram(tokens["deny"])
    await rig.press_telegram(tokens["approve"])

    assert await _status(rig, view) == "denied"
    assert _agents(rig) == set()


async def test_a_press_after_the_proposal_expired_is_refused(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("discord", "message_post")["approve"]
    rig.clock.now += sp.PROPOSAL_TTL_MS + 1

    await rig.press_discord(token)

    assert await _status(rig, view) == "expired"
    assert _agents(rig) == set()
    assert rig.answers("discord") == ["That setup proposal is already decided or expired."]


async def test_a_press_whose_hash_does_not_match_the_proposal_is_refused(rig: Rig) -> None:
    view = await rig.file()
    forged = f"setup:a:{view['id']}:{'0' * 16}"

    await rig.press_telegram(forged)

    assert await _status(rig, view) == "pending"
    assert rig.answers("telegram") == [
        "This card does not match the proposal any more. Open it in the console."
    ]


@pytest.mark.parametrize(
    "token",
    ["approve:sp_0123456789abcdef", "setup:x:sp_0123456789abcdef:0123456789abcdef", "setup:a:1:2"],
)
async def test_a_malformed_setup_token_is_refused(rig: Rig, token: str) -> None:
    view = await rig.file()

    await rig.press_telegram(token)

    assert await _status(rig, view) == "pending"


async def test_a_token_for_an_unknown_proposal_is_refused(rig: Rig) -> None:
    await rig.file()

    await rig.press_telegram(f"setup:a:sp_{'ab' * 8}:{'cd' * 8}")

    assert rig.answers("telegram") == ["That setup proposal does not exist."]


async def test_two_approvers_pressing_at_once_decide_it_once(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])
    await rig.press_slack(rig.tokens("slack", "chat.postMessage")["deny"])

    assert await _status(rig, view) == "applied"
    assert rig.answers("slack") == ["That setup proposal is already decided or expired."]


# ── After the decision: every card is closed ─────────────────────────────────


async def test_a_decision_closes_every_card_with_who_decided(rig: Rig) -> None:
    await rig.file()

    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])

    [tg] = rig.http.of("telegram", "editMessageText")
    assert tg["json"]["reply_markup"] == {"inline_keyboard": []}
    assert "Approved by telegram user 111. The changes were applied." in tg["json"]["text"]
    [sl] = rig.http.of("slack", "chat.update")
    assert all(block["type"] != "actions" for block in sl["json"]["blocks"])
    assert "Approved by telegram user 111" in sl["json"]["blocks"][1]["text"]["text"]
    [dc] = rig.http.of("discord", "message_edit")
    assert dc["json"]["components"] == []
    assert "Approved by telegram user 111" in dc["json"]["content"]
    # The closed card is the receipt: it names the agents the approval created.
    created = _agents(rig) - {"main"}
    assert created
    for text in (
        tg["json"]["text"],
        sl["json"]["blocks"][1]["text"]["text"],
        dc["json"]["content"],
    ):
        [line] = [row for row in text.splitlines() if row.startswith("Created agents (")]
        assert line.startswith(f"Created agents ({len(created)}): ")
        assert all(agent in line for agent in created)


async def test_a_decision_made_in_the_console_updates_the_channel_cards(rig: Rig) -> None:
    view = await rig.file()

    await rig.service.approve(view["id"], content_hash=view["contentHash"], decider=CONSOLE)
    await rig.approvals.drain()

    texts = [c["json"]["text"] for c in rig.http.of("telegram", "editMessageText")]
    assert texts and "Approved by the gateway owner in the console." in texts[0]
    assert len(rig.http.of("slack", "chat.update")) == 1
    assert len(rig.http.of("discord", "message_edit")) == 1
    # And the old buttons now refuse.
    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])
    assert rig.answers("telegram")[-1] == "That setup proposal is already decided or expired."


async def test_a_denial_in_the_console_closes_the_cards(rig: Rig) -> None:
    view = await rig.file()

    await rig.service.deny(view["id"], reason=None, decider=CONSOLE)
    await rig.approvals.drain()

    assert (
        "Denied by the gateway owner in the console. Nothing changed."
        in (rig.http.of("telegram", "editMessageText")[0]["json"]["text"])
    )


async def test_an_expired_proposal_closes_its_cards(rig: Rig) -> None:
    view = await rig.file()
    rig.clock.now += sp.PROPOSAL_TTL_MS + 1

    await rig.service.get(view["id"])  # any read sweeps the expired
    await rig.approvals.drain()

    assert (
        "Expired without a decision. Nothing changed."
        in (rig.http.of("telegram", "editMessageText")[0]["json"]["text"])
    )
    assert len(rig.http.of("discord", "message_edit")) == 1


async def test_a_proposal_that_fails_to_apply_closes_the_cards_with_a_fixed_reason(
    rig: Rig,
) -> None:
    view = await rig.file()
    await rig.registry.create_agent(agent_id="intruder")

    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])

    assert (await rig.service.get(view["id"]))["status"] == "failed"
    text = rig.http.of("telegram", "editMessageText")[0]["json"]["text"]
    assert "Not applied: the config changed after it was filed. Nothing changed." in text
    assert rig.answers("telegram") == [
        "The config changed after it was filed. Nothing was applied."
    ]


# ── Free text and agents never decide ────────────────────────────────────────


class _Chan:
    name = "mail"
    supports_slash_commands = False

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        self.sent.append(message)


@pytest.mark.parametrize(
    "text",
    [
        "yes",
        "approve",
        "Approve it please",
        "approve-setup sp_0123456789abcdef ABCD-EFGH",
        "ok go ahead and approve sp_0123456789abcdef",
    ],
)
async def test_free_text_never_approves(rig: Rig, text: str) -> None:
    view = await rig.file()
    channel = _Chan()
    message = IncomingMessage(
        sender_id="boss@example.com", channel_id="t1", content=text, metadata={"is_group": False}
    )

    handled = await _answer_setup_code_command(
        channel, message, "agent:main:mail:direct:boss@example.com", None
    )

    assert handled is False  # not the command: it goes on to the agent like any message
    assert channel.sent == []
    assert await _status(rig, view) == "pending"


async def test_the_agent_tool_can_file_but_has_no_way_to_decide(rig: Rig) -> None:
    from agentos.tools.builtin import setup as setup_tool

    # The tool module exposes one entry point, and it only files.
    public = {name for name in dir(setup_tool) if not name.startswith("_")}
    assert "propose_setup" in public
    assert not {name for name in public if "approve" in name.lower() or "decide" in name.lower()}


async def test_the_proposing_tool_tells_the_agent_where_to_approve(rig: Rig) -> None:
    import json

    from agentos.tools.builtin import setup as setup_tool
    from agentos.tools.types import CallerKind, ToolContext, current_tool_context

    setup_tool.set_setup_proposals(rig.service)
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.AGENT, agent_id="main", session_key="agent:main:c")
    )
    try:
        reply = json.loads(
            await setup_tool.propose_setup(
                summary="Add research",
                changes=[{"op": "agent.create", "agent_id": "research"}],
            )
        )
    finally:
        current_tool_context.reset(token)
        setup_tool.set_setup_proposals(None)

    assert reply["approve_in"] == ["console", "telegram", "slack", "discord", "mail"]
    assert reply["console_only"] is False
    # Buttons on the three platforms that have them; a code (not buttons) on email.
    assert (
        "on telegram, slack, discord (a card with Approve and Deny buttons)"
        in (reply["instruction"])
    )
    assert "on mail with a one-time code the console shows them" in reply["instruction"]
    assert "mail (a card" not in reply["instruction"]
    assert "direct message" in reply["instruction"]
    assert "does not approve anything" in reply["instruction"]


async def test_a_decision_that_lands_while_the_cards_go_out_still_closes_them(rig: Rig) -> None:
    from agentos.gateway.setup_proposals import EVENT_CREATED

    view = await rig.file()
    await rig.approvals.drain()
    rig.approvals._cards.clear()
    # The proposal is decided after the card event fired but before the cards were sent.
    await rig.service.deny(view["id"], reason=None, decider=CONSOLE)
    await rig.approvals.drain()
    rig.http.calls.clear()
    pending_view = {**view, "status": "pending"}

    await rig.approvals.on_event(EVENT_CREATED, {"proposal": pending_view})
    await rig.approvals.drain()

    assert len(rig.http.of("telegram", "sendMessage")) == 1
    assert len(rig.http.of("telegram", "editMessageText")) == 1  # closed straight away
    assert rig.approvals._cards == {}
