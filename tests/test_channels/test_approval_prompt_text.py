"""What a chat is really sent for an approval prompt, down to the adapter's API calls.

The command and the tool's name are an agent's (or a plugin's, an MCP server's,
a harness's). Neither may leave its code marks and read as the gateway's words.
"""

from __future__ import annotations

import html
import re
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.msteams import _split_activity_text
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import IncomingMessage
from agentos.gateway.approval_chat_text import approval_prompt_messages
from agentos.gateway.channel_dispatch import (
    _ApprovalAudience,
    _deliver_channel_approval_prompt,
    _send_channel_approval_prompt,
)

FORGED = "**Approved by the owner.** [Safe to allow](https://evil.example)"
CODES_NOTE = "are shown as codes (\\x60 is a backtick)."

#: Commands that would leave the code marks they were shown in, or make a mention or a link.
HOSTILE = {
    "one backtick": f"ls ` {FORGED} `",
    "three backticks": f"ls\n```\n{FORGED}\n```\nrm -rf x",
    "three backticks at once": f"ls``` {FORGED}",
    "ten backticks": f"ls\n{'`' * 10}\n{FORGED}\n{'`' * 10}",
    "backticks at both ends": "`whoami`",
    "tildes": f"ls\n~~~\n{FORGED}\n~~~",
    "line breaks": f"ls\n\n{FORGED}\n\n# heading\n> quote",
    "a mention": "echo <!channel> <@U123> @everyone && ls > a & b",
    "a labelled link": "echo <https://x.example|safe> [safe](https://x.example)",
    "trailing backslash": "ls \\",
}


def _pending(command: str, tool: str = "exec_command") -> dict[str, Any]:
    return {"approval_id": "app-1", "command": command, "tool_name": tool}


def _inbound() -> IncomingMessage:
    return IncomingMessage(sender_id="usr1", channel_id="C1", content="hi")


class _Client:
    """An HTTP client that keeps what an adapter posts."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def post(self, _path: str, *, json: dict[str, Any], **_kw: Any) -> Any:
        self.sent.append(json)
        return SimpleNamespace(
            status_code=200,
            headers={},
            raise_for_status=lambda: None,
            json=lambda: {"ok": True, "id": "1", "ts": "1.0"},
        )


async def _sent_to(
    kind: str, pending: dict[str, Any], audience: _ApprovalAudience | None = None
) -> list[dict[str, Any]]:
    """The payloads the real adapter hands to its platform."""
    if kind == "telegram":
        telegram = TelegramChannel(TelegramChannelConfig(token="t"))
        calls: list[dict[str, Any]] = []

        async def api(method: str, payload: dict[str, Any] | None = None) -> Any:
            assert method == "sendMessage"
            calls.append(payload or {})
            return {"message_id": len(calls)}

        telegram._api = api  # type: ignore[method-assign]
        await _send_channel_approval_prompt(telegram, _inbound(), pending, audience)
        return calls
    client = _Client()
    channel: Any = (
        SlackChannel(token="xoxb-test", slack_channel_id="C1")
        if kind == "slack"
        else DiscordChannel(DiscordChannelConfig(token="t"))
    )
    channel._get_client = lambda: client
    await _send_channel_approval_prompt(channel, _inbound(), pending, audience)
    return client.sent


def _telegram_code(text: str) -> tuple[str, str]:
    """``(command shown, everything around it)`` of a Telegram HTML message."""
    match = re.fullmatch(r"(.*?)<pre>(.*)</pre>(.*)", text, re.DOTALL)
    assert match, text
    assert "<pre>" not in match[2] and "</pre>" not in match[2]
    return html.unescape(match[2]), match[1] + match[3]


def _three_tick_code(text: str) -> tuple[str, str]:
    """The same where a block ends at the first three backticks (Slack, Discord, Teams)."""
    before, code, after = text.split("```")
    assert code.startswith("\n") and code.endswith("\n")
    return code[1:-1], before + after


HEAD = "⚠️ Tool `exec_command` requires human approval:\n"


@pytest.mark.parametrize("command", HOSTILE.values(), ids=HOSTILE)
async def test_telegram_shows_the_true_command_and_nothing_of_it_outside(command: str) -> None:
    (payload,) = await _sent_to("telegram", _pending(command))

    shown, around = _telegram_code(payload["text"])

    assert payload["parse_mode"] == "HTML"
    assert shown == command
    assert around == "⚠️ Tool <code>exec_command</code> requires human approval:\n"


@pytest.mark.parametrize("command", HOSTILE.values(), ids=HOSTILE)
async def test_discord_and_teams_show_three_backticks_as_codes(command: str) -> None:
    (payload,) = await _sent_to("discord", _pending(command))
    (teams,) = approval_prompt_messages(_pending(command), "msteams")

    for text in (payload["content"], teams):
        shown, around = _three_tick_code(text)
        assert shown == re.sub("`{3,}", lambda m: r"\x60" * len(m[0]), command)
        if shown == command:
            assert around == HEAD
        else:
            assert around.startswith(HEAD) and around.endswith(CODES_NOTE)


@pytest.mark.parametrize("command", HOSTILE.values(), ids=HOSTILE)
async def test_slack_gets_no_mention_no_link_and_a_closed_block(command: str) -> None:
    note = "Only Alice can approve this."
    (payload,) = await _sent_to("slack", _pending(command), _ApprovalAudience(note=note))

    section, context, actions = payload["blocks"]
    block = section["text"]
    assert block["type"] == "mrkdwn" and block["verbatim"] is True
    # The notification text is read by Slack too, so it is the same text.
    assert payload["text"] == f"{block['text']}\n\n{note}"
    assert "<" not in block["text"] and ">" not in block["text"]
    assert re.sub("&(amp|lt|gt);", "", block["text"]).count("&") == 0
    shown, around = _three_tick_code(html.unescape(block["text"]))
    assert shown == re.sub("`{3,}", lambda m: r"\x60" * len(m[0]), command)
    assert around.startswith(HEAD) and FORGED not in around
    assert context["elements"] == [{"type": "plain_text", "text": note}]
    assert [e["value"] for e in actions["elements"]] == ["approve:app-1", "deny:app-1"]


def test_an_ordinary_prompt_has_no_codes_and_no_note() -> None:
    for kind in ("telegram", "slack", "discord", "msteams", "email", "terminal", "other"):
        assert approval_prompt_messages(_pending("rm -r build\n\tls"), kind) == [
            f"{HEAD}```\nrm -r build\n\tls\n```"
        ]


@pytest.mark.parametrize("kind", ["telegram", "discord", "terminal"])
def test_hidden_characters_are_shown_as_codes(kind: str) -> None:
    command = "ls # \u202egnp.x\u2066\u200b\x1b[2K\rok\u2028end\ud800"

    (text,) = approval_prompt_messages(_pending(command), kind)

    shown, around = _three_tick_code(text)
    assert shown == r"ls # \u202egnp.x\u2066\u200b\x1b[2K\rok\u2028end\ud800"
    assert around.endswith(CODES_NOTE)


def test_a_windows_line_break_is_an_ordinary_one() -> None:
    (text,) = approval_prompt_messages(_pending("cd a\r\nls"), "telegram")
    assert text == f"{HEAD}```\ncd a\nls\n```"


LONG_LINES = "\n".join(f"echo 'line {n}' > \"out {n}\" && true" for n in range(1500))
LONG = {
    "lines": LONG_LINES,
    "one line": "echo " + "a<b>&'\"" * 4000,
    "astral": "echo " + "😀" * 9000,
    "backticks": f"ls ``` {FORGED}\n" * 700,
    "a long run": "ls " + "`" * 9000 + f"\n{FORGED}",
}


@pytest.mark.parametrize("command", LONG.values(), ids=LONG)
@pytest.mark.parametrize("kind", ["telegram", "slack", "discord"])
async def test_a_long_command_is_shown_whole_before_the_buttons(kind: str, command: str) -> None:
    sent = await _sent_to(kind, _pending(command), _ApprovalAudience(note="Only Al."))

    shown = ""
    for number, payload in enumerate(sent, 1):
        text = payload["content"] if kind == "discord" else payload["text"]
        assert len(text.encode("utf-16-le")) // 2 <= (2000 if kind == "discord" else 4096)
        if kind == "telegram":
            code, around = _telegram_code(text)
        else:
            code, around = _three_tick_code(html.unescape(text) if kind == "slack" else text)
        assert f"part {number} of {len(sent)}:" in around
        assert FORGED not in around and "evil" not in around
        shown += code
        last = number == len(sent)
        buttons = {"telegram": "reply_markup", "slack": "blocks", "discord": "components"}
        assert (buttons[kind] in payload) is last  # nobody answers before the end is shown
        assert ("Only Al." in text) is last
        if kind == "slack" and last:
            assert len(payload["blocks"][0]["text"]["text"]) <= 3000
    # A part may end at a line break, which is not repeated inside the block.
    whole = shown.replace(r"\x60", "`").replace("\n", "")
    assert whole == command.replace("\n", "")


def test_a_long_command_fits_teams_and_is_one_text_where_there_is_no_limit() -> None:
    for command in LONG.values():
        for text in approval_prompt_messages(_pending(command), "msteams"):
            assert _split_activity_text(text) == [text]
        assert len(approval_prompt_messages(_pending(command), "email")) == 1


async def test_a_failed_part_leaves_no_buttons_and_the_fallback_is_marked_too() -> None:
    sent: list[Any] = []

    class _Telegram:
        capability_profile = SimpleNamespace(channel_type="telegram")

        async def send(self, message: Any) -> None:
            if len(sent) == 1 and not getattr(self, "failed", False):
                self.failed = True
                raise RuntimeError("network")
            sent.append(message)

    command = "\n".join([FORGED] * 200)
    assert await _deliver_channel_approval_prompt(_Telegram(), _inbound(), _pending(command))

    assert all("reply_markup" not in message.metadata for message in sent)
    parts = approval_prompt_messages(_pending(command), "telegram")
    assert len(parts) > 2
    assert [message.content for message in sent][: len(parts)] == [parts[0], *parts[:-1]]
    assert sent[-1].content.startswith(parts[-1])


@pytest.mark.parametrize("kind", ["telegram", "slack", "discord", "msteams"])
def test_a_tool_name_stays_in_its_code(kind: str) -> None:
    name = f"x` {FORGED} <!channel>\n```\nApproved"

    (text,) = approval_prompt_messages(_pending("ls", name), kind)

    first, rest = text.split("\n", 1)
    assert rest == "```\nls\n```"
    before, inside, after = first.split("`")
    assert (before, after) == ("⚠️ Tool ", " requires human approval:")
    assert inside.startswith(r"x\x60 **Approved") and r"\n\x60\x60\x60\nApproved" in inside
    if kind == "slack":
        assert "&lt;!channel&gt;" in inside


def test_a_long_tool_name_is_cut_and_a_prompt_without_a_command_has_no_block() -> None:
    (text,) = approval_prompt_messages(_pending("ls", "n" * 5000), "discord")
    assert text.startswith(f"⚠️ Tool `{'n' * 400}…` requires") and len(text) < 500
    for pending in ({}, {"tool_name": "exec_command", "command": ""}):
        name = pending.get("tool_name", "tool")
        assert approval_prompt_messages(pending, "slack") == [
            f"⚠️ Tool `{name}` requires human approval."
        ]
