"""The gateway's side of replies between sessions.

What ``agentos.session_messaging.replies`` needs from the gateway: the end of
every turn, the exchange a turn belongs to on its tool context, the chat
channel a person's turn was asked from, the bounds in ``[session_access]``,
and the table that counts an exchange's messages.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from agentos.engine.types import TextDeltaEvent
from agentos.gateway.background_completion import BackgroundCompletionManager
from agentos.gateway.config import GatewayConfig
from agentos.gateway.peer_replies import build_peer_replies
from agentos.gateway.routing import (
    ReplyTarget,
    RouteEnvelope,
    SourceKind,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import replies, service
from agentos.session_messaging.outbox import DELIVERED
from agentos.tools.types import PeerTurn

PERSON = "agent:main:telegram:direct:person"
ASKED = "agent:main:webchat:asked"


class _Ledger:
    def __init__(self) -> None:
        self.records: dict[str, AgentTaskRecord] = {}

    async def create_agent_task(self, record: AgentTaskRecord) -> None:
        self.records[record.task_id] = record

    async def get_agent_task(self, task_id: str) -> Any:
        return self.records.get(task_id)

    async def list_agent_tasks(self, **_: Any) -> list[Any]:
        return list(self.records.values())

    async def update_agent_task(self, task_id: str, **fields: Any) -> None:
        record = self.records.get(task_id)
        if record is not None:
            for key, value in fields.items():
                setattr(record, key, value)


class _Adapter:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        self.sent.append(message)


class _Channels:
    def __init__(self, adapter: _Adapter) -> None:
        self.adapter = adapter

    def get(self, _name: str) -> _Adapter:
        return self.adapter


def _channel_envelope(session_key: str = PERSON) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.CHANNEL,
        source_name="telegram",
        agent_id="main",
        session_key=session_key,
        sender_id="dummy-sender",
        channel_type="telegram",
        channel_name="telegram",
        channel_id="chat-1",
        reply_target=ReplyTarget(kind="channel", channel_name="telegram", to="chat-1"),
    )


async def _until(done: Any, *, seconds: float = 2.0) -> None:
    for _ in range(int(seconds / 0.005)):
        if done():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached")


# -- TaskRuntime tells of every turn's end -----------------------------------


async def test_the_runtime_reports_each_turns_end_with_its_provenance() -> None:
    ended: list[tuple[str, str, dict[str, Any], str, str | None]] = []

    async def turn(run: Any) -> None:
        if run.message == "fail":
            raise RuntimeError("boom")

    async def listener(*end: Any) -> None:
        ended.append(end)  # type: ignore[arg-type]

    runtime = TaskRuntime(storage=_Ledger(), turn_handler=turn, cancel_grace_s=0.0)
    runtime.set_turn_end_listener(listener)

    ok = await runtime.enqueue(build_web_route_envelope(session_key=ASKED), "hello")
    await runtime.wait(ok.task_id)
    bad = await runtime.send(ASKED, "fail", {"kind": "inter_session", "v": 1})
    await runtime.wait(bad.task_id)
    await _until(lambda: len(ended) == 2)

    assert ended[0][:4] == (
        ok.task_id,
        ASKED,
        {"kind": "web_message", "source": "web"},
        "succeeded",
    )
    assert ended[1][0] == bad.task_id
    assert ended[1][2] == {"kind": "inter_session", "v": 1}
    assert ended[1][3] == AgentTaskStatus.FAILED.value
    assert "boom" in (ended[1][4] or "")


async def test_a_listener_that_raises_does_not_break_the_turn() -> None:
    async def turn(_run: Any) -> None:
        return None

    async def listener(*_end: Any) -> None:
        raise RuntimeError("listener down")

    runtime = TaskRuntime(storage=_Ledger(), turn_handler=turn, cancel_grace_s=0.0)
    runtime.set_turn_end_listener(listener)

    handle = await runtime.enqueue(build_web_route_envelope(session_key=ASKED), "hello")
    record = await runtime.wait(handle.task_id)

    assert record.status == AgentTaskStatus.SUCCEEDED
    again = await runtime.send(ASKED, "next")  # the session's lane is still usable
    assert (await runtime.wait(again.task_id)).status == AgentTaskStatus.SUCCEEDED


# -- the exchange a turn belongs to ------------------------------------------


def _peer(kind: str, *, hop: int = 2) -> dict[str, Any]:
    sent = peer_envelope.PeerEnvelope(
        source_session_key=PERSON,
        source_agent_id="main",
        target_session_key=ASKED,
        conversation_id="conv-1",
        hop=hop,
        message_kind=kind,
        reply_to=(
            peer_envelope.ReplyTo(session_key=PERSON) if kind == peer_envelope.REQUEST else None
        ),
        idempotency_key="peer:t:1",
    )
    return sent.to_provenance()


def _context_for(provenance: dict[str, Any]) -> Any:
    route = replace(build_web_route_envelope(session_key=ASKED), input_provenance=provenance)
    return tool_context_from_envelope(route)


def test_a_turn_started_by_a_request_knows_who_it_answers() -> None:
    ctx = _context_for(_peer(peer_envelope.REQUEST))

    assert ctx.peer_conversation == PeerTurn(
        conversation_id="conv-1", hop=2, requester_session_key=PERSON
    )


def test_a_turn_started_by_a_notify_continues_the_exchange_and_answers_no_one() -> None:
    ctx = _context_for(_peer(peer_envelope.NOTIFY, hop=3))

    assert ctx.peer_conversation == PeerTurn(conversation_id="conv-1", hop=3)


@pytest.mark.parametrize(
    "provenance",
    [
        {"kind": "web_message", "source": "web"},
        {"kind": "inter_session", "v": 99, "conversation_id": "conv-1", "hop": 5},
        {},
    ],
    ids=["person", "unknown-version", "none"],
)
def test_any_other_turn_starts_no_exchange(provenance: dict[str, Any]) -> None:
    assert _context_for(provenance).peer_conversation is None


# -- the chat channel a person's turn was asked from --------------------------


def _completion(adapter: _Adapter, session: Any = None) -> BackgroundCompletionManager:
    class _Sessions:
        async def get_session(self, _key: str) -> Any:
            return session

    return BackgroundCompletionManager(
        session_manager=_Sessions(), channel_manager_ref=lambda: _Channels(adapter)
    )


def _runtime_with(task_id: str, route: RouteEnvelope | None) -> Any:
    tasks = {task_id: SimpleNamespace(envelope=route)} if route is not None else {}
    return SimpleNamespace(_tasks=tasks)


async def test_origin_channel_of_a_chat_turn_is_its_channel() -> None:
    manager = _completion(_Adapter())

    target = await manager.origin_channel_of(
        session_key=PERSON, task_id="t-1", task_runtime=_runtime_with("t-1", _channel_envelope())
    )

    assert target == {"channel_name": "telegram", "channel_id": "chat-1", "thread_id": None}


async def test_origin_channel_of_a_console_turn_is_none() -> None:
    # The session was last used from a chat, but this turn is the console's.
    manager = _completion(
        _Adapter(), SimpleNamespace(last_channel="slack", last_to="C1", last_thread_id=None)
    )

    target = await manager.origin_channel_of(
        session_key=ASKED,
        task_id="t-1",
        task_runtime=_runtime_with("t-1", build_web_route_envelope(session_key=ASKED)),
    )

    assert target is None


class _WakeRuntime:
    """A runtime whose one turn ends when the test says so."""

    def __init__(self, status: AgentTaskStatus = AgentTaskStatus.SUCCEEDED) -> None:
        self.status = status
        self.released = asyncio.Event()

    async def wait(self, _task_id: str) -> Any:
        await self.released.wait()
        return SimpleNamespace(status=self.status)


_TARGET = {"channel_name": "telegram", "channel_id": "chat-1", "thread_id": None}


async def _deliver(
    manager: BackgroundCompletionManager,
    runtime: _WakeRuntime,
    *,
    text: str = "the answer",
    target: dict[str, Any] | None = None,
    deduplicated: bool = False,
) -> Any:
    async def send(sink: Any) -> Any:
        await sink(TextDeltaEvent(text=text))
        return SimpleNamespace(task_id="t-wake", deduplicated=deduplicated)

    return await manager.deliver_to_origin_channel(
        session_key=PERSON,
        target=_TARGET if target is None else target,
        delivery_id="peer_reply:1",
        send=send,
        task_runtime=runtime,
    )


async def test_the_wakes_answer_is_posted_to_the_chat_once_the_turn_ends() -> None:
    adapter = _Adapter()
    manager = _completion(adapter)
    runtime = _WakeRuntime()

    handle = await _deliver(manager, runtime)

    assert handle.task_id == "t-wake"
    await asyncio.sleep(0.01)
    assert adapter.sent == []  # not before the turn ends
    runtime.released.set()
    await _until(lambda: adapter.sent)
    assert [m.content for m in adapter.sent] == ["the answer"]
    assert adapter.sent[0].reply_to == "chat-1"
    await manager.close(timeout=0.5)


async def test_a_failed_wake_posts_nothing() -> None:
    adapter = _Adapter()
    manager = _completion(adapter)
    runtime = _WakeRuntime(AgentTaskStatus.FAILED)

    await _deliver(manager, runtime)
    runtime.released.set()
    await manager.close(timeout=0.5)

    assert adapter.sent == []


async def test_a_wake_that_chose_silence_posts_nothing() -> None:
    adapter = _Adapter()
    manager = _completion(adapter)
    runtime = _WakeRuntime()

    await _deliver(manager, runtime, text="NO_REPLY")
    runtime.released.set()
    await manager.close(timeout=0.5)

    assert adapter.sent == []


async def test_a_wake_queued_before_is_not_watched_again() -> None:
    """A retried delivery finds the turn already queued: its first queueing posts."""
    adapter = _Adapter()
    manager = _completion(adapter)
    runtime = _WakeRuntime()

    handle = await _deliver(manager, runtime, deduplicated=True)
    runtime.released.set()
    await manager.close(timeout=0.5)

    assert handle.deduplicated is True
    assert adapter.sent == []


async def test_a_target_with_no_chat_still_queues_the_turn() -> None:
    adapter = _Adapter()
    manager = _completion(adapter)
    runtime = _WakeRuntime()

    handle = await _deliver(manager, runtime, target={"channel_name": None})
    runtime.released.set()
    await manager.close(timeout=0.5)

    assert handle.task_id == "t-wake"
    assert adapter.sent == []


# -- wired the way gateway boot wires it -------------------------------------


@pytest.fixture
async def stores() -> AsyncIterator[tuple[SessionStorage, SessionManager]]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    manager = SessionManager(storage, inject_time_prefix=False)
    for key in (PERSON, ASKED):
        await manager.create(key)
    yield storage, manager
    await storage.close()


async def test_a_reply_to_a_person_in_a_chat_is_answered_in_that_chat(
    stores: tuple[SessionStorage, SessionManager],
) -> None:
    """A person asks from Telegram; their turn asks another session and ends.

    The reply wakes the person's session, and what that turn says goes to the
    Telegram chat: nobody is waiting on the turn's stream.
    """
    storage, manager = stores
    adapter = _Adapter()
    completion = BackgroundCompletionManager(
        session_manager=manager, channel_manager_ref=lambda: _Channels(adapter)
    )
    sent: list[service.SendResult] = []
    wakes: list[Any] = []

    async def turn(run: Any) -> None:
        if run.session_key == PERSON and run.message == "ask the other session":
            sent.append(
                await service.send(
                    sessions=manager,
                    runtime=runtime,
                    session_key=ASKED,
                    message="what is the status?",
                    authority=None,
                    sender=service.Sender(
                        session_key=PERSON, agent_id="main", task_id=run.task_id, for_person=True
                    ),
                    expect_reply=True,
                    wait_seconds=0.0,
                    exchange=service.Exchange(replies=peers.router, counter=storage),
                )
            )
        elif run.session_key == ASKED:
            # As the turn runner writes it: the input row carries the envelope.
            await manager.append_message(
                ASKED, "user", run.message, provenance=run.envelope.input_provenance
            )
            await manager.append_message(
                ASKED, "assistant", "Everything is on schedule; nothing is blocked today."
            )
        else:
            wakes.append(run)
            await run.stream_event_sink(TextDeltaEvent(text="They say it is on schedule."))

    runtime = TaskRuntime(storage=_Ledger(), turn_handler=turn, cancel_grace_s=0.0)
    peers = build_peer_replies(
        storage=storage,
        session_manager=manager,
        task_runtime=runtime,
        completion_manager=completion,
    )
    runtime.set_turn_end_listener(peers.on_turn_end)

    await runtime.enqueue(_channel_envelope(), "ask the other session")
    await _until(lambda: adapter.sent)
    await peers.router.drain()

    assert sent[0].status == "pending"
    [wake] = wakes
    assert wake.message == "Everything is on schedule; nothing is blocked today."
    reply = peer_envelope.from_provenance(wake.envelope.input_provenance)
    assert reply is not None and reply.message_kind == peer_envelope.REPLY
    assert [m.content for m in adapter.sent] == ["They say it is on schedule."]
    assert len(await storage.list_turn_deliveries(replies.KIND, DELIVERED)) == 1
    await completion.close(timeout=0.5)


async def test_recover_prunes_exchanges_past_retention(
    stores: tuple[SessionStorage, SessionManager],
) -> None:
    storage, manager = stores
    runtime = TaskRuntime(storage=_Ledger(), turn_handler=_noop_turn, cancel_grace_s=0.0)
    peers = build_peer_replies(
        storage=storage, session_manager=manager, task_runtime=runtime, completion_manager=None
    )
    assert await storage.count_peer_message("old", limit=5, now_ms=1)
    assert await storage.count_peer_message("new", limit=5, now_ms=int(time.time() * 1000))

    await peers.recover()

    assert await storage.peer_message_count("old") == 0
    assert await storage.peer_message_count("new") == 1


async def _noop_turn(_run: Any) -> None:
    return None


# -- [session_access] bounds --------------------------------------------------


def test_exchange_bounds_have_defaults_and_ranges() -> None:
    access = GatewayConfig().session_access
    assert (access.max_exchange_hops, access.max_exchange_messages) == (8, 32)
    assert (service.MAX_EXCHANGE_HOPS, service.MAX_EXCHANGE_MESSAGES) == (8, 32)

    custom = GatewayConfig.model_validate(
        {"session_access": {"max_exchange_hops": 3, "max_exchange_messages": 10}}
    ).session_access
    assert (custom.max_exchange_hops, custom.max_exchange_messages) == (3, 10)

    for bad in ({"max_exchange_hops": 0}, {"max_exchange_hops": 65}, {"max_exchange_messages": 0}):
        with pytest.raises(ValidationError):
            GatewayConfig.model_validate({"session_access": bad})


# -- peer_conversations: migration and connect agree --------------------------


def _migration() -> Any:
    path = Path(__file__).resolve().parents[2] / "migrations" / "V026__peer_conversations.py"
    spec = importlib.util.spec_from_file_location("v026_peer_conversations", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(module)
    return module


def _table(rows: list[Any]) -> list[tuple[Any, ...]]:
    # (name, type, notnull, default, pk)
    return [(row[1], row[2], row[3], row[4], row[5]) for row in rows]


async def test_the_migration_creates_the_table_connect_creates(
    stores: tuple[SessionStorage, SessionManager],
) -> None:
    storage, _manager = stores
    migration = _migration()
    conn = sqlite3.connect(":memory:")

    migration.apply_step(conn)
    migration.apply_step(conn)  # idempotent

    migrated = _table(conn.execute("PRAGMA table_info(peer_conversations)").fetchall())
    cursor = await storage.conn.execute("PRAGMA table_info(peer_conversations)")
    assert migrated == _table(await cursor.fetchall())
    assert [column[0] for column in migrated] == [
        "conversation_id",
        "messages",
        "created_at",
        "updated_at",
    ]
    migration.rollback_step(conn)
    assert conn.execute("PRAGMA table_info(peer_conversations)").fetchall() == []
    assert migration.__depends__ == {"V025__transcript_provenance_envelope"}


async def test_the_count_stops_at_the_limit_and_outlives_the_connection(tmp_path: Path) -> None:
    path = str(tmp_path / "sessions.db")
    first = SessionStorage(path)
    await first.connect()
    assert await first.count_peer_message("conv", limit=2, now_ms=10)
    assert await first.count_peer_message("conv", limit=2, now_ms=11)
    assert not await first.count_peer_message("conv", limit=2, now_ms=12)
    await first.close()

    second = SessionStorage(path)
    await second.connect()
    try:
        assert await second.peer_message_count("conv") == 2
        assert not await second.count_peer_message("conv", limit=2, now_ms=13)
    finally:
        await second.close()


# -- the answer of a turn that was steered while it ran -----------------------


def _user(message_id: str, text: str) -> dict[str, Any]:
    return {"role": "user", "message_id": message_id, "content": text}


def _assistant(text: str, *steered: str | None) -> dict[str, Any]:
    segments: list[dict[str, Any]] = [{"type": "text", "text": "working"}]
    for message_id in steered:
        segments.append({"type": "steer", **({"message_id": message_id} if message_id else {})})
    segments.append({"type": "text", "text": text})
    return {"role": "assistant", "message_id": f"a-{text}", "content": text, "tool_calls": segments}


def test_a_message_steered_into_the_turn_does_not_end_its_answer() -> None:
    from agentos.gateway.subagent_announce import answer_to_input

    rows = [
        _user("m-ask", "what broke?"),
        _user("m-steer", "also check the logs"),
        _assistant("the cache; the logs agree", "m-steer"),
    ]

    answer = answer_to_input(rows, lambda row: row["message_id"] == "m-ask")

    assert answer == "the cache; the logs agree"


def test_the_next_turns_input_still_ends_the_answer() -> None:
    from agentos.gateway.subagent_announce import answer_to_input

    rows = [
        _user("m-ask", "what broke?"),
        _user("m-next", "unrelated"),
        _user("m-steer", "and this"),
        _assistant("answer to unrelated", "m-steer"),
    ]

    assert answer_to_input(rows, lambda row: row["message_id"] == "m-ask") == ""


def test_a_steer_marker_without_an_id_still_keeps_the_turn_whole() -> None:
    from agentos.gateway.subagent_announce import answer_to_input

    rows = [
        _user("m-ask", "what broke?"),
        _user("m-steer", "also check the logs"),
        _assistant("the cache", None),
        _user("m-next", "thanks"),
        _assistant("welcome"),
    ]

    assert answer_to_input(rows, lambda row: row["message_id"] == "m-ask") == "the cache"
