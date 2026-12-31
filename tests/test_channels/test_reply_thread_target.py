"""A reply, and the files it brings, go to the thread the message came from."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agentos.artifacts import ArtifactStore
from agentos.channels.artifact_delivery import deliver_artifacts_as_channel_files
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import IncomingMessage
from agentos.gateway import approval_queue


def _telegram() -> TelegramChannel:
    return TelegramChannel(TelegramChannelConfig(token="token"))


def _group_message(**fields: Any) -> dict[str, Any]:
    return {
        "message_id": 10,
        "message_thread_id": 7,
        "chat": {"id": -100123, "type": "supergroup"},
        "from": {"id": 42},
        "text": "and tomorrow?",
        **fields,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "sent_thread"),
    [
        # A chain of replies in a group without topics: Telegram names the chain,
        # but refuses its id on the way back ("message thread not found").
        ({}, None),
        ({"is_topic_message": True}, 7),
    ],
)
async def test_telegram_answers_a_thread_id_only_in_a_forum_topic(
    fields: dict[str, Any], sent_thread: int | None
) -> None:
    channel = _telegram()
    calls: list[dict[str, Any]] = []

    async def _api(method: str, payload: dict[str, Any] | None = None) -> Any:
        calls.append(payload or {})
        return {"message_id": 11}

    channel._api = _api  # type: ignore[method-assign]
    inbound = channel.parse_incoming({"update_id": 1, "message": _group_message(**fields)})

    await channel.send(channel.build_reply_message("Rain.", inbound))

    assert calls[0].get("message_thread_id") == sent_thread
    assert channel.streaming_reply_kwargs(inbound).get("thread_id") == (
        str(sent_thread) if sent_thread else None
    )


@pytest.mark.asyncio
async def test_telegram_approval_press_continues_in_its_forum_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _telegram()

    async def _api(method: str, payload: dict[str, Any] | None = None) -> Any:
        return True

    channel._api = _api  # type: ignore[method-assign]
    monkeypatch.setattr(
        approval_queue, "get_approval_queue", lambda: SimpleNamespace(get=lambda _id: object())
    )
    allowed = SimpleNamespace(allowed=True)
    monkeypatch.setattr(channel, "evaluate_access", lambda *a, **k: SimpleNamespace(admit=True))
    monkeypatch.setattr("agentos.gateway.approval_custody.channel_custody", lambda *a, **k: allowed)
    monkeypatch.setattr("agentos.gateway.approval_custody.resolve_press", lambda *a: False)

    await channel._handle_telegram_callback(
        {
            "id": "cb1",
            "data": "approve:abc",
            "from": {"id": 42},
            "message": _group_message(is_topic_message=True),
        }
    )

    pressed = await channel.receive()
    assert channel.build_reply_message("Done.", pressed).metadata["thread_id"] == "7"


def _artifact(root: Path) -> dict[str, Any]:
    ref = ArtifactStore(root).publish_bytes(
        b"a,b\n",
        session_id="session-1",
        session_key="agent:main:channel:session-1",
        name="report.csv",
        mime="text/csv",
        source="test",
    )
    return ref.to_dict()


def _config(root: Path) -> Any:
    return SimpleNamespace(attachments=SimpleNamespace(media_root=str(root)))


@pytest.mark.asyncio
async def test_telegram_file_goes_to_the_forum_topic(tmp_path: Path) -> None:
    channel = _telegram()
    bodies: list[bytes] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        bodies.append(request.read())
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    channel._client = httpx.AsyncClient(
        transport=httpx.MockTransport(_answer), base_url="https://telegram.invalid"
    )
    inbound = channel.parse_incoming(
        {"update_id": 1, "message": _group_message(is_topic_message=True)}
    )

    undelivered = await deliver_artifacts_as_channel_files(
        channel, inbound, [_artifact(tmp_path)], _config(tmp_path)
    )

    assert undelivered == []
    assert b'name="message_thread_id"\r\n\r\n7\r\n' in bodies[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("in_thread", "thread_ts"), [(True, "1700.1"), (False, None)])
async def test_slack_file_follows_reply_in_thread(
    tmp_path: Path, in_thread: bool, thread_ts: str | None
) -> None:
    channel = SlackChannel(token="xoxb-test", slack_channel_id="", reply_in_thread=in_thread)
    completed: list[dict[str, Any]] = []

    async def _post(url: str, **kwargs: Any) -> httpx.Response:
        body: dict[str, Any] = {"ok": True}
        if url == "/files.getUploadURLExternal":
            body |= {"upload_url": "https://slack.invalid/upload", "file_id": "F1"}
        elif url == "/files.completeUploadExternal":
            completed.append(kwargs["json"])
        return httpx.Response(
            200, json=body, request=httpx.Request("POST", "https://slack.invalid")
        )

    channel._client = SimpleNamespace(post=_post)  # type: ignore[assignment]
    inbound = IncomingMessage(
        sender_id="U1", channel_id="C1", content="report?", metadata={"ts": "1700.1"}
    )

    undelivered = await deliver_artifacts_as_channel_files(
        channel, inbound, [_artifact(tmp_path)], _config(tmp_path)
    )

    assert undelivered == []
    assert completed[0]["channel_id"] == "C1"
    assert completed[0].get("thread_ts") == thread_ts
