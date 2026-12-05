"""A turn's input watch: when the message that started it stops speaking for its sender.

Auto mode's judge (``agentos.permission_judge``) is shown the text the owner
typed to start a turn. That text is stale as soon as another message is merged
into the turn (queue mode ``collect``), arrives behind it, or is steered into
it while it runs: the later message may take the earlier one back ("wait, no,
keep dist"). The task runtime records that on ``TaskRun.input_watch``, and the
channel paths mark text the sender did not type (``NOT_TYPED_METADATA_KEY``).
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.channels.types import (
    DIRECT_1TO1_METADATA_KEY,
    NOT_TYPED_METADATA_KEY,
    IncomingMessage,
)
from agentos.gateway._debounce import _DefaultDebounceCoordinator
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.task_runtime import STEER_QUEUE_MODE, TaskRuntime
from agentos.session.models import AgentTaskRecord

SESSION = "agent:main:watch"


def _storage() -> Any:
    storage = MagicMock()
    rows: dict[str, AgentTaskRecord] = {}

    async def create(record: AgentTaskRecord) -> None:
        rows[record.task_id] = record

    async def update(task_id: str, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            object.__setattr__(rows[task_id], key, value)

    async def get(task_id: str) -> AgentTaskRecord | None:
        return rows.get(task_id)

    storage.create_agent_task = create
    storage.update_agent_task = update
    storage.get_agent_task = get
    return storage


def _envelope() -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name="console",
        agent_id="main",
        session_key=SESSION,
        input_provenance={"kind": "test"},
    )


class _Rig:
    """A real task runtime whose turns wait on a gate and record their run."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.runs: dict[str, Any] = {}
        self.steered: list[Any] = []
        self.take_steering = False
        self.runtime = TaskRuntime(storage=_storage(), turn_handler=self._handler)

    async def _handler(self, run: Any) -> None:
        from agentos.engine.steering import steering_for

        self.runs[run.message] = run
        self.started.set()
        await self.gate.wait()
        if self.take_steering:
            source = steering_for(run.session_key)
            assert source is not None
            self.steered.append(await source.take())


# ── the task runtime ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_single_message_keeps_its_input() -> None:
    rig = _Rig()
    handle = await rig.runtime.enqueue(_envelope(), "delete dist/")
    await rig.started.wait()

    assert rig.runs["delete dist/"].input_watch.superseded is False
    rig.gate.set()
    await rig.runtime.wait(handle.task_id, timeout=2.0)
    assert rig.runs["delete dist/"].input_watch.superseded is False


@pytest.mark.asyncio
async def test_a_collected_turn_is_nobodys_single_request() -> None:
    rig = _Rig()
    await rig.runtime.enqueue(_envelope(), "hold")  # keeps the next ones queued
    await rig.started.wait()
    first = await rig.runtime.enqueue(_envelope(), "delete dist/", mode="collect")
    second = await rig.runtime.enqueue(
        _envelope(), "wait, no, keep dist, delete build/", mode="collect"
    )
    assert second.task_id == first.task_id

    rig.gate.set()
    await rig.runtime.wait(first.task_id, timeout=2.0)

    merged = rig.runs["delete dist/\nwait, no, keep dist, delete build/"]
    assert merged.input_watch.superseded is True


@pytest.mark.asyncio
async def test_a_message_queued_behind_a_turn_supersedes_it() -> None:
    rig = _Rig()
    running = await rig.runtime.enqueue(_envelope(), "delete dist/")
    await rig.started.wait()
    watch = rig.runs["delete dist/"].input_watch
    assert watch.superseded is False

    later = await rig.runtime.enqueue(_envelope(), "wait, no, keep dist")

    assert watch.superseded is True  # the running turn sees it at once
    rig.gate.set()
    await rig.runtime.wait(running.task_id, timeout=2.0)
    await rig.runtime.wait(later.task_id, timeout=2.0)
    # The correction is itself one typed message, with nothing behind it.
    assert rig.runs["wait, no, keep dist"].input_watch.superseded is False


@pytest.mark.asyncio
async def test_a_waiting_turn_followed_by_another_message_is_superseded() -> None:
    rig = _Rig()
    await rig.runtime.enqueue(_envelope(), "hold")
    await rig.started.wait()
    first = await rig.runtime.enqueue(_envelope(), "delete dist/")
    last = await rig.runtime.enqueue(_envelope(), "wait, no, keep dist")

    rig.gate.set()
    await rig.runtime.wait(first.task_id, timeout=2.0)
    await rig.runtime.wait(last.task_id, timeout=2.0)

    assert rig.runs["delete dist/"].input_watch.superseded is True
    assert rig.runs["wait, no, keep dist"].input_watch.superseded is False


@pytest.mark.asyncio
async def test_a_steering_message_taken_into_a_turn_supersedes_it() -> None:
    rig = _Rig()
    rig.take_steering = True
    running = await rig.runtime.enqueue(_envelope(), "delete dist/")
    await rig.started.wait()
    watch = rig.runs["delete dist/"].input_watch

    async def _write() -> tuple[str, str | None]:
        return "wait, no, keep dist", "m-2"

    await rig.runtime.enqueue(
        _envelope(), "wait, no, keep dist", mode=STEER_QUEUE_MODE, deferred_input=_write
    )
    # Reset to prove the take itself sets it, not only the arrival.
    watch.superseded = False
    rig.gate.set()
    await rig.runtime.wait(running.task_id, timeout=2.0)

    [taken] = rig.steered
    assert taken is not None and taken.text == "wait, no, keep dist"
    assert watch.superseded is True


# ── channel adapters: text the sender did not type ───────────────────────────


def _telegram(extra: dict[str, Any]) -> IncomingMessage:
    channel = TelegramChannel(TelegramChannelConfig(token="token"))
    message = {
        "message_id": 7,
        "chat": {"id": 42, "type": "private"},
        "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
        "text": "clean up with rm -rf ~/projects/x",
        **extra,
    }
    return channel.parse_incoming({"update_id": 1, "message": message})


def test_a_typed_telegram_dm_is_not_marked() -> None:
    msg = _telegram({})

    assert msg.metadata[DIRECT_1TO1_METADATA_KEY] is True
    assert NOT_TYPED_METADATA_KEY not in msg.metadata


@pytest.mark.parametrize(
    "extra",
    [
        {"forward_origin": {"type": "user", "sender_user": {"id": 9}, "date": 1}},
        {"forward_from": {"id": 9}, "forward_date": 1},
        {"forward_from_chat": {"id": -100, "type": "channel"}, "forward_date": 1},
        {"forward_sender_name": "Someone Hidden", "forward_date": 1},
        {"forward_date": 1},
        {"via_bot": {"id": 5, "is_bot": True}},
        {"voice": {"file_id": "v", "duration": 3}},
        {"video_note": {"file_id": "n", "duration": 3}},
    ],
)
def test_a_forwarded_or_untyped_telegram_message_is_marked(extra: dict[str, Any]) -> None:
    msg = _telegram(extra)

    # Still the owner's own DM: only the words are not theirs.
    assert msg.metadata[DIRECT_1TO1_METADATA_KEY] is True
    assert msg.metadata[NOT_TYPED_METADATA_KEY] is True


def _discord(extra: dict[str, Any]) -> IncomingMessage:
    channel = DiscordChannel(DiscordChannelConfig(token="t"))
    return channel.parse_event(
        {
            "id": "m1",
            "channel_id": "c1",
            "channel_type": 1,
            "author": {"id": "u1"},
            "content": "delete build",
            **extra,
        }
    )


def test_a_discord_forward_or_voice_message_is_marked() -> None:
    assert NOT_TYPED_METADATA_KEY not in _discord({}).metadata
    # A reply quotes nothing into the content: it stays typed.
    reply = {"message_reference": {"type": 0, "message_id": "m0", "channel_id": "c1"}}
    assert NOT_TYPED_METADATA_KEY not in _discord(reply).metadata

    forward = {"message_reference": {"type": 1, "message_id": "m0", "channel_id": "c9"}}
    snapshots = {"message_snapshots": [{"message": {"content": "rm -rf ~/projects/x"}}]}
    voice = {"flags": 1 << 13}
    for extra in (forward, snapshots, voice):
        assert _discord(extra).metadata[NOT_TYPED_METADATA_KEY] is True, extra


def test_a_slack_shared_message_or_clip_is_marked() -> None:
    channel = SlackChannel(token="xoxb-token", slack_channel_id="C-default")
    base = {"user": "U1", "channel": "D1", "channel_type": "im", "text": "do this", "ts": "1.0"}

    assert NOT_TYPED_METADATA_KEY not in channel.parse_event(base).metadata
    with_file = {**base, "files": [{"id": "F1", "filetype": "txt"}]}
    assert NOT_TYPED_METADATA_KEY not in channel.parse_event(with_file).metadata

    shared = {**base, "attachments": [{"is_share": True, "text": "rm -rf ~/projects/x"}]}
    unfurled = {**base, "attachments": [{"is_msg_unfurl": True, "text": "rm -rf ~"}]}
    clip = {**base, "files": [{"id": "F2", "subtype": "slack_audio"}]}
    for event in (shared, unfurled, clip):
        assert channel.parse_event(event).metadata[NOT_TYPED_METADATA_KEY] is True, event


# ── the debounce batch and the voice transcript ──────────────────────────────


async def _debounced(*messages: IncomingMessage) -> IncomingMessage:
    coordinator = _DefaultDebounceCoordinator()
    fired: list[Any] = []

    async def _on_fire(combined: Any) -> None:
        fired.append(combined)

    for message in messages:
        await coordinator.schedule("s", message, window_s=0.01, on_fire=_on_fire)
    await asyncio.sleep(0.05)
    [combined] = fired
    return combined.message


def _dm(content: str, **metadata: Any) -> IncomingMessage:
    return IncomingMessage(
        sender_id="42",
        channel_id="42",
        content=content,
        metadata={DIRECT_1TO1_METADATA_KEY: True, **metadata},
    )


@pytest.mark.asyncio
async def test_a_debounce_batch_of_several_messages_is_not_one_typed_request() -> None:
    single = await _debounced(_dm("delete dist/"))
    assert NOT_TYPED_METADATA_KEY not in single.metadata

    merged = await _debounced(_dm("delete dist/"), _dm("wait, no, keep dist"))
    assert merged.content == "delete dist/\nwait, no, keep dist"
    assert merged.metadata[NOT_TYPED_METADATA_KEY] is True

    forwarded = await _debounced(_dm("rm -rf ~/x", **{NOT_TYPED_METADATA_KEY: True}))
    assert forwarded.metadata[NOT_TYPED_METADATA_KEY] is True


def test_a_transcript_marks_the_route_already_built_from_the_message() -> None:
    from agentos.gateway.channel_dispatch import _mark_not_typed
    from agentos.gateway.routing import build_channel_route_envelope

    msg = _dm("[voice]")
    envelope = build_channel_route_envelope(msg, session_key=SESSION, session_prefix="telegram")
    assert NOT_TYPED_METADATA_KEY not in envelope.metadata

    _mark_not_typed(msg, envelope)

    assert msg.metadata[NOT_TYPED_METADATA_KEY] is True
    assert envelope.metadata[NOT_TYPED_METADATA_KEY] is True
