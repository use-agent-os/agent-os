"""Telegram's reason is read from an HTTP 400, which is how it really refuses.

The Bot API answers a refused call with HTTP 400 and its reason in the body's
``description``. The adapter kept that reason apart from the error message,
while the plain-text fallback, the "message is not modified" case and the
recipient check looked only at the message, so none of them saw it. Every test
here answers at the HTTP layer, because a faked ``_api`` hides exactly that.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from agentos.channels.telegram import TelegramApiError, TelegramChannel, TelegramChannelConfig
from agentos.channels.types import OutgoingMessage

_BAD_HTML = 'Bad Request: can\'t parse entities: Unsupported start tag "x" at byte offset 0'
_NOT_MODIFIED = (
    "Bad Request: message is not modified: specified new message content and reply markup "
    "are exactly the same as a current content and reply markup of the message"
)

Refusal = Callable[[str, dict[str, Any]], str | None]


def _channel(refuse: Refusal) -> tuple[TelegramChannel, list[tuple[str, dict[str, Any]]]]:
    """A channel whose Bot API refuses with HTTP 400, and the calls it accepted."""
    accepted: list[tuple[str, dict[str, Any]]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content)
        if (description := refuse(method, payload)) is not None:
            return httpx.Response(
                400, json={"ok": False, "error_code": 400, "description": description}
            )
        accepted.append((method, payload))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    channel = TelegramChannel(TelegramChannelConfig(token="token", default_chat_id="99"))
    channel._client = httpx.AsyncClient(  # noqa: SLF001
        base_url=channel.config.api_base, transport=httpx.MockTransport(answer)
    )
    return channel, accepted


def _refuse_html(_method: str, payload: dict[str, Any]) -> str | None:
    return _BAD_HTML if payload.get("parse_mode") == "HTML" else None


async def _stream(*chunks: str) -> AsyncIterator[str]:
    for chunk in chunks:
        yield chunk


async def test_a_reply_telegram_cannot_parse_is_sent_as_plain_text() -> None:
    channel, accepted = _channel(_refuse_html)

    await channel.send(OutgoingMessage(content="**done**", reply_to="99"))

    assert [(method, payload["text"]) for method, payload in accepted] == [
        ("sendMessage", "**done**")
    ]


async def test_a_streamed_reply_telegram_cannot_parse_is_sent_as_plain_text() -> None:
    channel, accepted = _channel(_refuse_html)

    await channel.send_streaming(_stream("one", " two"), chat_id="99", update_interval_ms=0)

    assert [method for method, _payload in accepted] == ["sendMessage", "editMessageText"]
    assert accepted[-1][1]["text"] == "one two"


async def test_an_edit_that_changes_nothing_does_not_cut_the_stream() -> None:
    shown = ""

    def refuse(method: str, payload: dict[str, Any]) -> str | None:
        nonlocal shown
        if method == "editMessageText" and payload["text"] == shown:
            return _NOT_MODIFIED
        shown = payload["text"]
        return None

    channel, accepted = _channel(refuse)

    await channel.send_streaming(
        _stream("Analysis", "\n", " complete"), chat_id="99", update_interval_ms=0
    )

    assert "complete" in accepted[-1][1]["text"]


async def test_a_recipient_check_says_what_telegram_said() -> None:
    channel, _accepted = _channel(lambda _method, _payload: "Bad Request: chat not found")

    assert await channel.probe_target("12345") == (False, "Bad Request: chat not found")


async def test_another_refusal_is_still_an_error() -> None:
    channel, accepted = _channel(lambda _method, _payload: "Bad Request: chat not found")

    with pytest.raises(TelegramApiError):
        await channel.send(OutgoingMessage(content="hello", reply_to="99"))
    with pytest.raises(TelegramApiError):
        await channel.send_streaming(_stream("hello"), chat_id="99", update_interval_ms=0)

    assert accepted == []
