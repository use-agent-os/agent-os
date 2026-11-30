"""``/approve-setup`` through the real dispatch loop, and the presses that must fail.

The turn runner, the session store and the slash-command dispatcher are tripwires
(``setup_dispatch``): a message that reached any of them fails the test, so "swallowed
before the agent, the transcript and the commands" is observed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.channels import _setup_cards as cards
from agentos.channels.slack import SlackChannel
from agentos.channels.types import OutgoingMessage
from agentos.gateway import setup_channels as sc
from tests.test_channels.setup_dispatch import FakeChannel, drive, key_for, message
from tests.test_channels.setup_rig import (
    DISCORD_APPROVER,
    EMAIL_APPROVER,
    SLACK_APPROVER,
    TELEGRAM_APPROVER,
    Rig,
)

OTHER = "intern@example.com"
APPLIED = "Approved. The changes were applied."
VOID = "That code is not valid. Get a new one in the console."


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rig = await Rig.create(tmp_path, monkeypatch)
    yield rig
    await rig.close()


async def _armed(rig: Rig) -> tuple[dict[str, Any], str]:
    view = await rig.file()
    minted = await rig.approvals.mint_code(view["id"], channel="mail", approver=EMAIL_APPROVER)
    return view, str(minted["code"])


async def _status(rig: Rig, view: dict[str, Any]) -> str:
    return str((await rig.service.get(view["id"]))["status"])


def _mail() -> FakeChannel:
    return FakeChannel("mail", [EMAIL_APPROVER, OTHER])


async def test_the_exact_command_in_a_dm_approves_before_any_turn_command_or_transcript(
    rig: Rig,
) -> None:
    view, code = await _armed(rig)
    channel = _mail()

    await drive(channel, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])

    assert channel.replies == [APPLIED]
    assert await _status(rig, view) == "applied"


@pytest.mark.parametrize(
    "template",
    [
        "/approve-setup {id} {code}",
        "Hi!\n/approve-setup {id} {code}",
        "/approve-setup {id} {code}\nthanks",
        "/approve-setup {id} {code} please",
        "/approve-setup sp_nope {code}",
        "/approve-setup",
        "/approve-setup {id}",
        "please run /approve-setup {id} {code} for me",
    ],
    ids=[
        "exact",
        "second-line",
        "trailing-line",
        "trailing-text",
        "typo-id",
        "bare",
        "no-code",
        "mid-sentence",
    ],
)
@pytest.mark.parametrize("as_slash", [False, True], ids=["text", "slash-interaction"])
async def test_any_message_with_the_command_is_swallowed_whoever_sent_it(
    rig: Rig, template: str, as_slash: bool
) -> None:
    view, code = await _armed(rig)
    text = template.format(id=view["id"], code=code)
    meta = {"interaction_type": "slash_command"} if as_slash else {}
    mail = _mail()

    # The tripwires would raise if any of these reached an agent, a transcript or a command.
    await drive(mail, [message(OTHER, text, **meta), message(EMAIL_APPROVER, text, **meta)])

    assert mail.denials == [] and mail.notices == []  # not even the denial path saw them
    assert len(mail.sent) <= 2


async def test_a_stranger_who_is_not_admitted_is_swallowed_too_and_told_nothing(rig: Rig) -> None:
    view, code = await _armed(rig)
    mail = FakeChannel("mail", [EMAIL_APPROVER])

    await drive(mail, [message("stranger@example.com", f"/approve-setup {view['id']} {code}")])

    assert mail.sent == [] and mail.denials == []
    assert await _status(rig, view) == "pending"


async def test_the_unmentioned_group_path_neither_records_nor_forwards_the_command(
    rig: Rig,
) -> None:
    view, code = await _armed(rig)
    mail = _mail()  # in a group it would ignore the message: not mentioned

    await drive(mail, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}", group=True)])

    assert mail.denials == [] and mail.notices == []
    assert "direct message" in mail.replies[0]
    # The approver typed it where others can read it, so the code is void.
    await drive(mail, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])
    assert mail.replies[-1] == VOID
    assert await _status(rig, view) == "pending"


async def test_an_unmentioned_group_message_from_someone_else_cannot_void_the_code(
    rig: Rig,
) -> None:
    view, code = await _armed(rig)
    mail = _mail()

    await drive(mail, [message(OTHER, f"/approve-setup {view['id']} {code}", group=True)])
    await drive(mail, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])

    assert mail.replies == [APPLIED]  # the non-approver got no reply at all
    assert await _status(rig, view) == "applied"


@pytest.mark.parametrize("metadata", [{"is_group": None}, {}], ids=["null", "absent"])
async def test_a_message_that_does_not_say_it_is_not_a_group_is_not_a_dm(
    rig: Rig, metadata: dict[str, Any]
) -> None:
    view, code = await _armed(rig)
    mail = _mail()
    bare = message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}", group=None)
    bare.metadata.update(metadata)

    await drive(mail, [bare])
    await drive(mail, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])

    assert "direct message" in mail.replies[0]
    assert mail.replies[1] == VOID  # and typing it there spent it
    assert await _status(rig, view) == "pending"


async def test_a_direct_session_key_alone_is_not_enough(rig: Rig) -> None:
    view, code = await _armed(rig)
    mail = _mail()

    def lying_builder(msg: Any) -> str:
        return f"agent:main:mail:group:{msg.channel_id}"  # the manager says group...

    await drive(
        mail,
        [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")],  # ...the adapter says DM
        session_key_builder=lying_builder,
    )

    assert "direct message" in mail.replies[0]
    assert await _status(rig, view) == "pending"


async def test_a_slack_multi_person_dm_never_takes_a_code(rig: Rig) -> None:
    view, code = await _armed(rig)
    slack: SlackChannel = rig.slack
    event = {
        "user": SLACK_APPROVER,
        "channel": "G0MPIM123",
        "channel_type": "mpim",
        "text": f"/approve-setup {view['id']} {code}",
        "ts": "1750000000.000100",
    }
    incoming = slack.parse_event(event)
    # The adapter reports an mpim as "not a group": exactly the signal that must not be trusted.
    assert incoming.metadata["is_group"] is False
    sent: list[OutgoingMessage] = []

    async def capture(out: OutgoingMessage) -> None:
        sent.append(out)

    slack.send = capture  # type: ignore[method-assign]
    await drive(slack, [incoming], prefix="slack", session_key_builder=key_for("slack"))

    assert [m.content for m in sent] == [
        "This channel approves with the buttons on the card, not with a code."
    ]
    assert await _status(rig, view) == "pending"
    # The email code was not touched by the attempt on another channel.
    mail = _mail()
    await drive(mail, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])
    assert mail.replies == [APPLIED]


async def test_a_telegram_group_message_with_the_command_is_swallowed(rig: Rig) -> None:
    view, code = await _armed(rig)
    telegram = FakeChannel("telegram", [TELEGRAM_APPROVER])

    await drive(
        telegram,
        [message(TELEGRAM_APPROVER, f"/approve-setup {view['id']} {code}", group=True)],
    )

    assert await _status(rig, view) == "pending"
    assert len(telegram.sent) == 1


async def test_with_no_approvals_installed_the_message_is_not_taken(rig: Rig) -> None:
    from agentos.gateway.channel_dispatch import _answer_setup_code_command

    sc.set_setup_channel_approvals(None)
    channel = _mail()
    incoming = message(EMAIL_APPROVER, "/approve-setup sp_0123456789abcdef AAAA-AAAA")

    taken = await _answer_setup_code_command(channel, incoming, "agent:main:mail:direct:x", None)

    assert taken is False and channel.sent == []


# ── Presses that must fail ──────────────────────────────────────────────────────


async def test_a_discord_press_in_a_guild_is_refused(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_discord(rig.tokens("discord", "message_post")["approve"], guild_id="g1")

    assert await _status(rig, view) == "pending"
    assert rig.answers("discord") == [
        "Setup proposals can only be decided in a direct message with this bot."
    ]


async def test_a_discord_press_in_a_group_dm_is_refused(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_discord(rig.tokens("discord", "message_post")["approve"], channel_type=3)

    assert await _status(rig, view) == "pending"
    assert rig.answers("discord") == [
        "Setup proposals can only be decided in a direct message with this bot."
    ]


async def test_a_discord_interaction_with_no_channel_type_or_context_is_not_a_dm(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("discord", "message_post")["approve"]

    await rig.discord._handle_discord_component_interaction(
        {
            "id": "int-x",
            "token": "t",
            "channel_id": "dm-x",
            "user": {"id": DISCORD_APPROVER},
            "data": {"custom_id": token},
        }
    )

    assert await _status(rig, view) == "pending"


async def test_a_discord_bot_dm_context_counts_as_a_dm(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("discord", "message_post")["approve"]

    await rig.discord._handle_discord_component_interaction(
        {
            "id": "int-y",
            "token": "t",
            "channel_id": "dm-1",
            "context": 1,
            "user": {"id": DISCORD_APPROVER},
            "data": {"custom_id": token},
        }
    )
    await rig.approvals.drain()

    assert await _status(rig, view) == "applied"


async def test_a_slack_multi_person_dm_press_is_refused(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_slack(rig.tokens("slack", "chat.postMessage")["approve"], channel="G0MPIM123")

    assert await _status(rig, view) == "pending"


async def test_a_slack_press_from_another_workspace_is_refused(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("slack", "chat.postMessage")["approve"]

    await rig.slack._handle_slack_interactive(
        {
            "user": {"id": SLACK_APPROVER},
            "channel": {"id": f"D{SLACK_APPROVER}"},
            "team": {"id": "T0EXTERNAL"},
            "actions": [{"action_id": "setup_approve", "value": token}],
        }
    )

    assert await _status(rig, view) == "pending"


async def test_a_slack_connect_user_from_another_workspace_cannot_press(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("slack", "chat.postMessage")["approve"]

    await rig.slack._handle_slack_interactive(
        {
            "user": {"id": SLACK_APPROVER, "team_id": "T0EXTERNAL"},
            "channel": {"id": f"D{SLACK_APPROVER}"},
            "team": {"id": "T1"},
            "actions": [{"action_id": "setup_approve", "value": token}],
        }
    )

    assert await _status(rig, view) == "pending"


async def test_a_slack_press_is_refused_when_the_adapter_does_not_know_its_workspace(
    rig: Rig,
) -> None:
    view = await rig.file()
    rig.slack.team_id = None

    await rig.press_slack(rig.tokens("slack", "chat.postMessage")["approve"])

    assert await _status(rig, view) == "pending"


async def test_a_telegram_press_whose_chat_is_not_the_senders_is_refused(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_telegram(
        rig.tokens("telegram", "sendMessage")["approve"], chat_id="999", chat_type="private"
    )

    assert await _status(rig, view) == "pending"


async def test_an_approver_removed_after_the_card_went_out_cannot_press_it(rig: Rig) -> None:
    view = await rig.file()
    token = rig.tokens("telegram", "sendMessage")["approve"]
    rig.cfg.channels.channels[0].setup_approvers = []

    await rig.press_telegram(token)

    assert await _status(rig, view) == "pending"


async def test_slack_approver_ids_are_upper_cased_when_the_config_loads(rig: Rig) -> None:
    from agentos.gateway.config import GatewayConfig

    cfg = GatewayConfig(
        channels={
            "channels": [
                {
                    "type": "slack",
                    "name": "s",
                    "token": "xoxb-t",
                    "setup_approvers": ["u0approver", " U0TWO "],
                },
                {
                    "type": "email",
                    "name": "m",
                    "setup_approvers": ["Boss@Example.com"],
                    "imap_host": "i",
                    "imap_username": "u",
                    "smtp_host": "s",
                    "from_address": "a@example.com",
                    "allowed_senders": ["boss@example.com"],
                },
            ]
        }
    )

    assert cfg.channels.channels[0].setup_approvers == ["U0APPROVER", "U0TWO"]
    assert cfg.channels.channels[1].setup_approvers == ["boss@example.com"]


# ── A forged card ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "token",
    [
        "setup:a:sp_0000000000000000:" + "0" * 16,  # a proposal that does not exist
        "setup:a:{id}:" + "f" * 16,  # a real proposal, a hash the gateway never issued
        "setup:a:{id}:" + "0" * 15,  # not a full prefix
        "setup:a:{id}:" + "0" * 16 + ":x",  # trailing junk
        "setup:A:{id}:" + "0" * 16,  # an unknown verb
    ],
    ids=["unknown-proposal", "wrong-hash", "short-hash", "junk", "verb"],
)
async def test_a_forged_card_press_is_refused_and_changes_nothing(rig: Rig, token: str) -> None:
    view = await rig.file()

    await rig.press_telegram(token.format(id=view["id"]))
    await rig.press_slack(token.format(id=view["id"]))
    await rig.press_discord(token.format(id=view["id"]))

    assert await _status(rig, view) == "pending"
    assert {"Approved. The changes were applied."}.isdisjoint(
        rig.answers("telegram") + rig.answers("slack") + rig.answers("discord")
    )


async def test_an_agent_cannot_send_a_setup_button_through_the_adapters(rig: Rig) -> None:
    view = await rig.file()
    token = cards.button_token(cards.APPROVE, view["id"], view["contentHash"])
    rig.http.calls.clear()

    # The only ways an outbound message carries buttons: adapter metadata that an agent's
    # tools never set. Even if a caller did set it, a setup token is dropped.
    await rig.telegram.send(
        OutgoingMessage(
            content="approve me",
            metadata={
                "chat_id": "111",
                "reply_markup": {"inline_keyboard": [[{"text": "x", "callback_data": token}]]},
            },
        )
    )
    await rig.discord.send(
        OutgoingMessage(
            content="approve me",
            reply_to="dm-1",
            metadata={
                "channel_id": "dm-1",
                "components": [{"type": 1, "components": [{"type": 2, "custom_id": token}]}],
            },
        )
    )

    tg = rig.http.of("telegram", "sendMessage")
    dc = rig.http.of("discord", "message_post")
    assert tg and all("reply_markup" not in c["json"] for c in tg)
    assert dc and all("components" not in c["json"] for c in dc)


def test_the_message_tool_has_no_way_to_set_buttons() -> None:
    from agentos.tools.builtin import messaging

    metadata = {
        kind: messaging._outgoing_metadata(kind, "target", "thread")
        for kind in ("telegram", "slack", "email")
    }

    for value in metadata.values():
        assert not {"reply_markup", "components", "blocks"} & set(value)


async def test_the_command_is_recognised_in_any_letter_case(rig: Rig) -> None:
    view, code = await _armed(rig)
    channel = _mail()

    await drive(channel, [message(EMAIL_APPROVER, f"/APPROVE-SETUP {view['id'].upper()} {code}")])

    assert channel.replies == [APPLIED]
    assert await _status(rig, view) == "applied"


async def test_a_mixed_case_command_in_a_group_still_voids_the_code(rig: Rig) -> None:
    view, code = await _armed(rig)
    channel = _mail()

    await drive(
        channel,
        [message(EMAIL_APPROVER, f"/Approve-Setup {view['id']} {code}", group=True)],
    )
    await drive(channel, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])

    assert channel.replies[-1] == VOID
    assert await _status(rig, view) == "pending"


async def test_a_live_code_in_any_other_message_is_voided(rig: Rig) -> None:
    view, code = await _armed(rig)
    compact = code.replace("-", "").lower()

    assert rig.approvals.void_leaked_codes("mail", f"is it {compact[:4]} {compact[4:]}?") is True

    channel = _mail()
    await drive(channel, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])
    assert channel.replies == [VOID]
    assert await _status(rig, view) == "pending"


async def test_a_message_without_a_code_leaves_codes_alone(rig: Rig) -> None:
    view, code = await _armed(rig)

    assert rig.approvals.void_leaked_codes("mail", "hello there, nothing to see") is False
    assert rig.approvals.void_leaked_codes("telegram", code) is False

    channel = _mail()
    await drive(channel, [message(EMAIL_APPROVER, f"/approve-setup {view['id']} {code}")])
    assert channel.replies == [APPLIED]
