"""A request's answer reaches the session that asked, once.

Driven through ``service.send`` with a real ``TaskRuntime`` and the real
outbox table: the sender gets the answer as the result of its call when it
waits long enough, otherwise as a later turn on its own session; never both,
whatever the order of the turn's end and the wait's.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.session_messaging import envelope, replies, service
from agentos.session_messaging.errors import (
    ExchangeLimitError,
    QueueFullError,
    ReplyToRequesterError,
)
from agentos.session_messaging.outbox import (
    AWAITING,
    CLAIMED,
    DELIVERED,
    DROPPED,
    PENDING,
    DurableOutbox,
    OutboxWorker,
)
from agentos.tools.builtin import sessions as sessions_tools
from agentos.tools.types import ToolAuthority, ToolContext, current_tool_context

A = "agent:main:webchat:asked"
B = "agent:main:webchat:asker"
C = "agent:main:webchat:third"


class TaskQueueFullError(RuntimeError, QueueFullError):
    """Shaped like the runtime's own error: a ``QueueFullError`` by type."""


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


class _Channel:
    """Stands in for the completion manager's chat-channel gate."""

    def __init__(self, target: dict[str, Any] | None) -> None:
        self.target = target
        self.captured: list[tuple[str, str]] = []
        self.delivered: list[dict[str, Any]] = []

    async def capture(self, session_key: str, task_id: str) -> dict[str, Any] | None:
        self.captured.append((session_key, task_id))
        return self.target

    async def deliver_to_origin_channel(
        self, *, session_key: str, target: dict[str, Any], delivery_id: str, send: Any
    ) -> Any:
        self.delivered.append({"session_key": session_key, "target": target, "id": delivery_id})
        return await send("sink")


class World:
    """Sessions A, B and C on one runtime, with scripted turns."""

    def __init__(self, storage: SessionStorage, manager: SessionManager) -> None:
        self.storage = storage
        self.manager = manager
        self.ledger = _Ledger()
        self.ran: list[Any] = []
        #: What each request's turn said, by the request's idempotency key.
        self.answers: dict[str, str] = {}
        #: Sessions whose transcript no longer shows which turn a request started.
        self.unmatched: set[str] = set()
        self.gates: dict[str, asyncio.Event] = {}
        self.fail: set[str] = set()
        self.silent: set[str] = set()
        self.send_errors: list[Exception] = []
        self.channel: _Channel | None = None
        self.runtime = TaskRuntime(storage=self.ledger, turn_handler=self._turn, cancel_grace_s=0.0)
        self.outbox = DurableOutbox(storage, replies.KIND)
        self.router = self._router()
        self.runtime.set_turn_end_listener(self._turn_ended)

    def _router(self) -> replies.ReplyRouter:
        return replies.ReplyRouter(
            self.outbox,
            runtime=self,  # type: ignore[arg-type]
            sessions=self.manager,
            read_answer=self._read_answer,
            origin_channel=self.channel,
        )

    def with_channel(self, target: dict[str, Any] | None) -> _Channel:
        self.channel = _Channel(target)
        self.router = self._router()
        return self.channel

    # The runtime as the router sees it: sends can be made to fail.
    async def send(
        self, session_key: str, message: str, provenance: Any = None, *a: Any, **kw: Any
    ):
        if self.send_errors:
            raise self.send_errors.pop(0)
        self.sent_kwargs = kw
        return await self.runtime.send(session_key, message, provenance, *a, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.runtime, name)

    async def _turn_ended(
        self, task_id: str, session_key: str, provenance: Any, status: str, reason: str | None
    ) -> None:
        await self.router.on_task_terminal(
            task_id=task_id,
            session_key=session_key,
            provenance=provenance,
            status=status,
            reason=reason,
        )

    async def _turn(self, run: Any) -> None:
        self.ran.append(run)
        gate = self.gates.get(run.session_key)
        if gate is not None:
            await gate.wait()
        if run.session_key in self.fail:
            raise RuntimeError("boom")
        key = (run.input_provenance or {}).get("idempotency_key") or run.session_key
        if run.session_key in self.silent:
            self.answers[key] = ""
        else:
            self.answers[key] = f"answer to: {run.message}"

    async def _read_answer(self, session_key: str, request_key: str) -> str | None:
        # By request, as a transcript is read: the latest turn of the session
        # may be another sender's by the time the answer is read.
        if session_key in self.unmatched:
            return None
        return self.answers.get(request_key)

    def on_record(self, task_id: str, session_key: str = B) -> None:
        """Put a finished turn *task_id* in the ledger: one that ran with no ceiling."""
        self.ledger.records[task_id] = AgentTaskRecord(
            task_id=task_id,
            session_key=session_key,
            agent_id="main",
            source_kind="web",
            status=AgentTaskStatus.SUCCEEDED,
        )

    def hold(self, session_key: str) -> asyncio.Event:
        self.gates[session_key] = asyncio.Event()
        return self.gates[session_key]

    def exchange(self, **limits: int) -> service.Exchange:
        return service.Exchange(replies=self.router, counter=self.storage, **limits)

    async def ask(
        self,
        target: str = A,
        text: str = "ping",
        *,
        sender: service.Sender | None = None,
        wait_seconds: float = 0.0,
        expect_reply: bool = True,
        **limits: int,
    ) -> service.SendResult:
        return await service.send(
            sessions=self.manager,
            runtime=self.runtime,
            session_key=target,
            message=text,
            authority=None,
            sender=sender or service.Sender(session_key=B, agent_id="main"),
            expect_reply=expect_reply,
            wait_seconds=wait_seconds,
            exchange=self.exchange(**limits),
        )

    async def settle(self) -> None:
        """Let every queued turn, its end-of-turn hook and background settle finish."""
        for _ in range(50):
            await asyncio.sleep(0)
            # A turn that ended is off ``_tasks`` while its hook still works.
            await self.runtime.wait_turn_ends()
            await self.router.drain()
            if not self.runtime._tasks and not self.runtime.turn_ends_in_flight:
                break
            await asyncio.sleep(0.005)
        await self.router.drain()

    def turns_on(self, session_key: str) -> list[Any]:
        return [run for run in self.ran if run.session_key == session_key]

    async def rows(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for state in (AWAITING, CLAIMED, PENDING, DELIVERED, DROPPED):
            out[state] = await self.storage.list_turn_deliveries(replies.KIND, state)
        return out


@pytest.fixture
async def world() -> AsyncIterator[World]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    manager = SessionManager(storage, inject_time_prefix=False)
    for key in (A, B, C):
        await manager.create(key)
    yield World(storage, manager)
    await storage.close()


# -- the end-of-turn hook is waited for ---------------------------------------


async def test_settling_waits_for_an_end_of_turn_hook_that_is_slow(world: World) -> None:
    """The hook reads storage after its turn is off the books. On a loop where
    that read takes long (Windows), nothing else says it is still at work."""
    read = world.router.outbox.get

    async def slow(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.05)
        return await read(*args, **kwargs)

    world.router.outbox.get = slow  # type: ignore[method-assign]
    release = world.hold(A)

    await world.ask(text="ping", wait_seconds=0)
    release.set()
    await world.settle()

    [wake] = world.turns_on(B)
    assert wake.message == "answer to: ping"


async def test_shutdown_waits_for_the_end_of_turn_hook(world: World) -> None:
    """Else storage is closed under a hook that is still settling a reply."""
    read = world.router.outbox.get
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        reading.set()
        await go_on.wait()
        return await read(*args, **kwargs)

    release = world.hold(A)
    await world.ask(text="ping", wait_seconds=0)
    world.router.outbox.get = held  # type: ignore[method-assign]
    release.set()
    await asyncio.wait_for(reading.wait(), timeout=5)
    try:
        assert world.runtime.turn_ends_in_flight == 1
        stopping = asyncio.create_task(world.runtime.shutdown(timeout=5))
        await asyncio.sleep(0.02)
        assert not stopping.done()
    finally:
        go_on.set()
    await asyncio.wait_for(stopping, timeout=5)

    assert world.runtime.turn_ends_in_flight == 0
    world.router.outbox.get = read  # type: ignore[method-assign]
    await world.router.drain()
    rows = await world.rows()
    assert not rows[AWAITING]  # the reply was staged before the shutdown returned


async def test_shutdown_does_not_wait_forever_for_a_hook(world: World) -> None:
    never = asyncio.Event()
    reading = asyncio.Event()

    async def stuck(*args: Any, **kwargs: Any) -> Any:
        reading.set()
        await never.wait()

    release = world.hold(A)
    await world.ask(text="ping", wait_seconds=0)
    world.router.outbox.get = stuck  # type: ignore[method-assign]
    release.set()
    await asyncio.wait_for(reading.wait(), timeout=5)

    try:
        await asyncio.wait_for(world.runtime.shutdown(timeout=0.05), timeout=5)
        assert world.runtime.turn_ends_in_flight == 1
    finally:
        never.set()
    await world.runtime.wait_turn_ends()


# -- the two ways a reply arrives -------------------------------------------


async def test_a_sender_that_waits_gets_the_answer_as_its_result(world: World) -> None:
    result = await world.ask(text="ping", wait_seconds=5)
    await world.settle()

    assert result.status == "replied"
    assert result.reply == "answer to: ping"
    assert result.reply_status == "succeeded"
    assert world.turns_on(B) == []  # no second delivery as a turn
    rows = await world.rows()
    assert len(rows[CLAIMED]) == 1 and not rows[PENDING] and not rows[DELIVERED]


async def test_the_request_names_where_its_answer_goes(world: World) -> None:
    sender = service.Sender(session_key=B, agent_id="main", task_id="t-b", session_id="sid-b")

    await world.ask(sender=sender, wait_seconds=5)

    asked = envelope.from_provenance(world.turns_on(A)[0].input_provenance)
    assert asked is not None
    assert asked.message_kind == envelope.REQUEST
    assert asked.reply_to == envelope.ReplyTo(session_key=B, session_id="sid-b", task_id="t-b")
    assert asked.hop == 1


async def test_a_sender_that_does_not_wait_gets_the_answer_as_a_later_turn(world: World) -> None:
    release = world.hold(A)

    result = await world.ask(text="ping", wait_seconds=0)
    assert result.status == "pending" and result.task_id
    assert world.turns_on(B) == []
    release.set()
    await world.settle()

    [wake] = world.turns_on(B)
    assert wake.message == "answer to: ping"
    reply = envelope.from_provenance(wake.input_provenance)
    asked = envelope.from_provenance(world.turns_on(A)[0].input_provenance)
    assert reply is not None and asked is not None
    assert reply.message_kind == envelope.REPLY
    assert reply.in_reply_to == result.task_id
    assert reply.source_session_key == A and reply.target_session_key == B
    assert reply.conversation_id == asked.conversation_id
    assert reply.hop == asked.hop + 1
    rows = await world.rows()
    assert len(rows[DELIVERED]) == 1 and not rows[AWAITING] and not rows[PENDING]


async def test_a_wait_that_runs_out_turns_into_a_wake(world: World) -> None:
    release = world.hold(A)

    result = await world.ask(wait_seconds=0.05)
    assert result.status == "pending"
    release.set()
    await world.settle()

    assert [run.message for run in world.turns_on(B)] == ["answer to: ping"]


async def test_the_turn_ending_as_the_wait_runs_out_still_answers_once(world: World) -> None:
    for delay in (0.0, 0.001, 0.003, 0.006, 0.01, 0.02):
        world.ran.clear()
        release = world.hold(A)

        async def _release_later(gate: asyncio.Event = release, after: float = delay) -> None:
            await asyncio.sleep(after)
            gate.set()

        releasing = asyncio.create_task(_release_later())
        result = await world.ask(wait_seconds=0.006)
        await releasing
        await world.settle()

        wakes = world.turns_on(B)
        assert (result.status == "replied") != bool(wakes), (delay, result.status, len(wakes))
        assert len(wakes) <= 1


async def test_a_message_that_expects_no_reply_is_only_queued(world: World) -> None:
    result = await world.ask(expect_reply=False, wait_seconds=5)
    await world.settle()

    assert result.status == "queued"
    sent = envelope.from_provenance(world.turns_on(A)[0].input_provenance)
    assert sent is not None and sent.message_kind == envelope.NOTIFY and sent.reply_to is None
    assert world.turns_on(B) == []
    assert not any((await world.rows()).values())


async def test_two_senders_each_get_their_own_answer(world: World) -> None:
    release = world.hold(A)

    first = await world.ask(text="from b", sender=service.Sender(session_key=B), wait_seconds=0)
    second = await world.ask(text="from c", sender=service.Sender(session_key=C), wait_seconds=0)
    release.set()
    await world.settle()

    assert [run.message for run in world.turns_on(B)] == ["answer to: from b"]
    assert [run.message for run in world.turns_on(C)] == ["answer to: from c"]
    to_b = envelope.from_provenance(world.turns_on(B)[0].input_provenance)
    to_c = envelope.from_provenance(world.turns_on(C)[0].input_provenance)
    assert to_b is not None and to_b.in_reply_to == first.task_id
    assert to_c is not None and to_c.in_reply_to == second.task_id


# -- a request that does not end well ---------------------------------------


async def test_two_waiting_requesters_each_get_their_own_answer(world: World) -> None:
    release = world.hold(A)
    b = asyncio.create_task(
        world.ask(text="from b", sender=service.Sender(session_key=B), wait_seconds=5)
    )
    c = asyncio.create_task(
        world.ask(text="from c", sender=service.Sender(session_key=C), wait_seconds=5)
    )
    await asyncio.sleep(0.05)
    release.set()
    rb, rc = await asyncio.gather(b, c)
    await world.settle()

    assert (rb.status, rb.reply) == ("replied", "answer to: from b")
    assert (rc.status, rc.reply) == ("replied", "answer to: from c")


async def test_the_answer_is_on_the_row_before_the_asked_sessions_next_turn(world: World) -> None:
    # Recorded as the turn ends, while the session's next turn cannot have
    # started: a waiter that gets to it late reads what was recorded.
    release = world.hold(A)
    asking = asyncio.create_task(world.ask(text="first", wait_seconds=5))
    # Until the first request's turn is running, so "second" queues behind it.
    for _ in range(1000):
        if world.turns_on(A):
            break
        await asyncio.sleep(0.005)
    assert len(world.turns_on(A)) == 1
    seen: list[Any] = []
    recorded = world.outbox.annotate

    async def _annotate(delivery_id: str, payload: dict[str, Any]) -> bool:
        seen.append((payload.get("reply"), len(world.turns_on(A))))
        return await recorded(delivery_id, payload)

    world.outbox.annotate = _annotate  # type: ignore[method-assign]
    await world.runtime.send(A, "second")
    release.set()
    result = await asking
    await world.settle()

    assert result.reply == "answer to: first"
    assert ("answer to: first", 1) in seen


async def test_an_answer_that_cannot_be_matched_to_its_request_is_not_guessed(
    world: World,
) -> None:
    world.unmatched.add(A)

    result = await world.ask(text="ping", wait_seconds=5)
    await world.settle()

    assert result.status == "replied" and result.reply_status == "succeeded"
    assert "answer to" not in (result.reply or "")
    assert "sessions_history" in (result.reply or "")


async def test_a_wake_carries_the_requests_own_answer_whatever_ran_since(world: World) -> None:
    release = world.hold(A)
    await world.ask(text="mine", wait_seconds=0)
    await world.ask(text="theirs", sender=service.Sender(session_key=C), wait_seconds=0)
    release.set()
    await world.settle()

    assert [run.message for run in world.turns_on(B)] == ["answer to: mine"]
    assert [run.message for run in world.turns_on(C)] == ["answer to: theirs"]


async def test_a_delivery_that_hangs_does_not_hold_the_asked_sessions_next_turn(
    world: World,
) -> None:
    stuck = asyncio.Event()

    async def task_ceiling(task_id: str) -> None:
        await stuck.wait()

    world.runtime.task_ceiling = task_ceiling  # type: ignore[method-assign]
    await world.ask(sender=service.Sender(session_key=B, task_id="t-b"), wait_seconds=0)
    await world.runtime.send(A, "next")
    for _ in range(200):
        if len(world.turns_on(A)) == 2:
            break
        await asyncio.sleep(0.005)

    assert len(world.turns_on(A)) == 2
    assert world.turns_on(B) == []
    stuck.set()
    await world.settle()
    assert len(world.turns_on(B)) == 1


async def test_a_delivery_that_takes_too_long_is_left_to_the_worker(world: World) -> None:
    stuck = asyncio.Event()

    async def task_ceiling(task_id: str) -> None:
        await stuck.wait()

    world.runtime.task_ceiling = task_ceiling  # type: ignore[method-assign]
    world.router = replies.ReplyRouter(
        world.outbox,
        runtime=world,  # type: ignore[arg-type]
        sessions=world.manager,
        read_answer=world._read_answer,
        deliver_timeout_s=0.02,
    )
    await world.ask(sender=service.Sender(session_key=B, task_id="t-b"), wait_seconds=0)
    for _ in range(200):
        await world.settle()
        # Staged by the asked turn's end-of-turn hook, then tried once.
        pending = (await world.rows())[PENDING]
        if pending and pending[0]["attempts"]:
            break
        await asyncio.sleep(0.005)

    [row] = pending
    assert row["attempts"] == 1 and "not delivered within" in row["last_error"]
    assert world.turns_on(B) == []

    stuck.set()
    await world.storage.update_turn_delivery(row["delivery_id"], next_attempt_at=0)
    assert await OutboxWorker(world.outbox, world.router.deliver).run_once() == 1
    await world.settle()
    assert [run.message for run in world.turns_on(B)] == ["answer to: ping"]


async def test_a_wake_whose_asking_turn_is_not_on_record_runs_without_tools(world: World) -> None:
    narrowest = ToolAuthority(allowed_tools=frozenset(), restricted=True)
    world.router = replies.ReplyRouter(
        world.outbox,
        runtime=world,  # type: ignore[arg-type]
        sessions=world.manager,
        read_answer=world._read_answer,
        unknown_ceiling=narrowest,
    )
    release = world.hold(A)
    # "t-gone" is in no ledger: its row was pruned, or it never was a turn.
    await world.ask(sender=service.Sender(session_key=B, task_id="t-gone"), wait_seconds=0)
    release.set()
    await world.settle()

    assert len(world.turns_on(B)) == 1
    assert world.sent_kwargs["authority"] is narrowest


async def test_without_a_narrowest_ceiling_such_a_wake_is_dropped(world: World) -> None:
    release = world.hold(A)
    await world.ask(sender=service.Sender(session_key=B, task_id="t-gone"), wait_seconds=0)
    release.set()
    await world.settle()

    assert world.turns_on(B) == []
    rows = await world.rows()
    assert [row["reason"] for row in rows[DROPPED]] == [replies.REASON_REQUESTER_TURN_UNKNOWN]


async def test_a_turn_that_ran_with_no_ceiling_wakes_with_none(world: World) -> None:
    asker = await world.runtime.send(B, "the asking turn")
    await world.settle()
    release = world.hold(A)
    await world.ask(sender=service.Sender(session_key=B, task_id=asker.task_id), wait_seconds=0)
    release.set()
    await world.settle()

    assert len(world.turns_on(B)) == 2
    assert world.sent_kwargs["authority"] is None


async def test_a_request_that_was_queued_keeps_its_reply_when_noting_its_task_fails(
    world: World,
) -> None:
    async def queued(delivery_id: str, request_task_id: str) -> None:
        raise RuntimeError("database is locked")

    world.router.queued = queued  # type: ignore[method-assign]
    release = world.hold(A)

    result = await world.ask(wait_seconds=0)
    assert result.status == "pending" and result.task_id
    release.set()
    await world.settle()

    assert [run.message for run in world.turns_on(B)] == ["answer to: ping"]
    assert not (await world.rows())[DROPPED]


async def test_a_failed_turn_is_answered_with_how_it_ended(world: World) -> None:
    world.fail.add(A)

    result = await world.ask(wait_seconds=5)

    assert result.status == "replied"
    assert result.reply_status == "failed"
    assert result.reply is not None and result.reply.startswith("[No answer: the request ended")


async def test_a_cancelled_turn_is_answered_too(world: World) -> None:
    world.hold(A)
    result = await world.ask(wait_seconds=0)

    await world.runtime.cancel(task_id=result.task_id, source="test", reason="stopped")
    await world.settle()

    [wake] = world.turns_on(B)
    assert wake.message.startswith("[No answer: the request ended as cancelled")


async def test_a_request_withdrawn_from_the_queue_is_answered_too(world: World) -> None:
    world.hold(A)
    await world.ask(text="first", expect_reply=False)
    queued = await world.ask(text="second", wait_seconds=0)

    await world.runtime.withdraw(queued.task_id)
    await world.settle()

    [wake] = world.turns_on(B)
    assert wake.message.startswith("[No answer: the request ended as cancelled")
    assert [run.message for run in world.turns_on(A)] == ["first"]


async def test_a_turn_with_no_text_says_so(world: World) -> None:
    world.silent.add(A)

    result = await world.ask(wait_seconds=5)

    assert result.reply == "(The session finished the request without a text answer.)"


async def test_a_long_answer_is_cut_and_says_where_the_rest_is(world: World) -> None:
    text, truncated = replies.reply_text("succeeded", "x" * (replies.REPLY_MAX_CHARS + 10))

    assert truncated
    assert text.startswith("x" * replies.REPLY_MAX_CHARS + "\n")
    assert "sessions_history" in text


async def test_a_request_that_was_not_queued_owes_nothing(world: World) -> None:
    class _Runtime:
        async def send(self, *args: Any, **kwargs: Any) -> Any:
            raise TaskQueueFullError()

    with pytest.raises(service.QueueFullError):
        await service.send(
            sessions=world.manager,
            runtime=_Runtime(),  # type: ignore[arg-type]
            session_key=A,
            message="ping",
            authority=None,
            sender=service.Sender(session_key=B),
            expect_reply=True,
            wait_seconds=5,
            exchange=world.exchange(),
        )

    rows = await world.rows()
    assert [row["reason"] for row in rows[DROPPED]] == [replies.REASON_NOT_QUEUED]
    assert not world.router._inline and not world.router._waits


# -- waiting in a circle ----------------------------------------------------


async def test_a_turn_does_not_message_the_session_it_is_answering(world: World) -> None:
    answering = service.Sender(session_key=A, conversation_id="c1", hop=1, answers=B)

    with pytest.raises(ReplyToRequesterError, match="final answer"):
        await world.ask(target=B, sender=answering, wait_seconds=5)

    assert world.ran == []
    # Another session is fine.
    assert (await world.ask(target=C, sender=answering, wait_seconds=0)).status == "pending"


async def test_a_sender_does_not_wait_on_a_session_that_waits_on_it(world: World) -> None:
    world.hold(A)
    world.hold(B)
    # B waits on A ...
    b_waits = asyncio.create_task(world.ask(target=A, wait_seconds=30))
    # Until B's wait is listed, however long the storage hops before it take.
    for _ in range(1000):
        if world.router.would_wait_in_a_circle(A, B):
            break
        await asyncio.sleep(0.005)
    assert world.router.would_wait_in_a_circle(A, B)
    assert not world.router.would_wait_in_a_circle(C, A)

    # ... so A, asking B from its own turn, is told at once that it must not wait.
    started = time.monotonic()
    result = await world.ask(target=B, sender=service.Sender(session_key=A), wait_seconds=30)

    assert result.status == "pending"
    assert time.monotonic() - started < 2
    world.gates[A].set()
    world.gates[B].set()
    assert (await b_waits).status == "replied"
    await world.settle()
    assert not world.router._inline and not world.router._waits


async def test_a_longer_circle_is_seen_too(world: World) -> None:
    world.router.enter_wait("d1", B, A)
    world.router.enter_wait("d2", A, C)

    assert world.router.would_wait_in_a_circle(C, B)  # C -> B -> A -> C
    assert world.router.would_wait_in_a_circle(B, B)
    world.router.leave_wait("d2", A, C)
    assert not world.router.would_wait_in_a_circle(C, B)


class _YieldSessions:
    """The slice of the session manager ``sessions_yield(session_key=...)`` reads."""

    def __init__(self, parents: dict[str, str]) -> None:
        self.parents = parents

    async def get_current_session(self) -> Any:
        return None

    async def get_session(self, key: str) -> Any:
        return type(
            "_Session",
            (),
            {"session_key": key, "status": "running", "parent_session_key": self.parents.get(key)},
        )()


def _yield_tools(world: World, monkeypatch: pytest.MonkeyPatch, **parents: str) -> None:
    """Point the session tools at *world*; *parents* maps a session to its parent."""
    monkeypatch.setattr(sessions_tools, "_session_manager", _YieldSessions(parents))
    monkeypatch.setattr(sessions_tools, "_task_runtime", world.runtime)
    monkeypatch.setattr(sessions_tools, "_peer_replies", world.router)

    async def of_session(*, session_key: str | None = None, **_: Any) -> list[Any]:
        records = world.ledger.records.values()
        return [r for r in records if session_key is None or r.session_key == session_key]

    monkeypatch.setattr(world.ledger, "list_agent_tasks", of_session)


async def _yield_on(waiter: Any, target: str, timeout_seconds: int = 5) -> dict[str, Any]:
    """Call ``sessions_yield(session_key=target)`` from inside the turn *waiter*."""
    token = current_tool_context.set(
        ToolContext(session_key=waiter.session_key, task_id=waiter.task_id)
    )
    try:
        return json.loads(
            await sessions_tools.sessions_yield(session_key=target, timeout_seconds=timeout_seconds)
        )
    finally:
        current_tool_context.reset(token)


async def _turn_on(world: World, session_key: str) -> Any:
    """Start a turn on *session_key* (hold it first) and return it once it runs."""
    await world.runtime.send(session_key, "work")
    for _ in range(1000):
        if world.turns_on(session_key):
            break
        await asyncio.sleep(0.005)
    return world.turns_on(session_key)[-1]


async def test_a_turn_does_not_wait_for_the_end_of_a_session_that_waits_on_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two peers: A asks B and waits; B, told to answer only once its peer wrote,
    waits for A with ``sessions_yield(session_key=A)``. A's message sits behind
    B's turn, so each waited on the other until a timeout ran out."""
    _yield_tools(world, monkeypatch)
    world.hold(A)
    world.hold(B)
    b_turn = await _turn_on(world, B)
    await _turn_on(world, A)
    # A asks B and waits for the answer ...
    a_waits = asyncio.create_task(
        world.ask(target=B, sender=service.Sender(session_key=A, agent_id="main"), wait_seconds=30)
    )
    for _ in range(1000):
        if world.router.would_wait_in_a_circle(B, A):
            break
        await asyncio.sleep(0.005)
    assert world.router.would_wait_in_a_circle(B, A)

    # ... so B's turn is told at once that waiting for A would never end.
    started = time.monotonic()
    result = await _yield_on(b_turn, A)

    assert time.monotonic() - started < 2
    assert result["waited"] is False and result["circular"] is True
    assert result["session_key"] == A and result.get("timed_out") is None
    assert "end this turn" in result["note"]
    assert world.runtime._parked_turns == 0
    world.gates[B].set()
    world.gates[A].set()
    assert (await a_waits).status == "replied"
    await world.settle()
    assert not world.router._inline and not world.router._waits


async def test_a_turn_still_waits_for_the_end_of_a_session_that_does_not_wait_on_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # B is C's child here: the wait a coordinator makes for its own child.
    _yield_tools(world, monkeypatch, **{B: C})
    world.hold(B)
    world.hold(C)
    await _turn_on(world, B)
    c_turn = await _turn_on(world, C)

    waiting = asyncio.create_task(_yield_on(c_turn, B, timeout_seconds=30))
    for _ in range(1000):
        if world.runtime._parked_turns:
            break
        await asyncio.sleep(0.005)
    assert world.runtime._parked_turns == 1 and not waiting.done()
    world.gates[B].set()
    result = await asyncio.wait_for(waiting, timeout=5)

    assert result["waited"] is True and result["status"] == "succeeded"
    assert "circular" not in result and "note" not in result
    world.gates[C].set()
    await world.settle()


async def test_waiting_for_the_end_of_a_session_that_is_not_ones_child_says_what_it_waits_for(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _yield_tools(world, monkeypatch)
    world.hold(B)
    world.hold(C)
    await _turn_on(world, B)
    c_turn = await _turn_on(world, C)

    waiting = asyncio.create_task(_yield_on(c_turn, B, timeout_seconds=30))
    for _ in range(1000):
        if world.runtime._parked_turns:
            break
        await asyncio.sleep(0.005)
    world.gates[B].set()
    result = await asyncio.wait_for(waiting, timeout=5)

    # It still waits, as before; the result says a message would not have ended it.
    assert result["waited"] is True and "circular" not in result
    assert "not for a message" in result["note"]
    world.gates[C].set()
    await world.settle()


async def test_a_message_to_ones_own_session_is_not_a_request(world: World) -> None:
    result = await world.ask(target=B, sender=service.Sender(session_key=B), wait_seconds=5)

    assert result.status == "queued"


# -- limits -----------------------------------------------------------------


async def test_an_exchange_stops_at_the_depth_limit(world: World) -> None:
    deep = service.Sender(session_key=B, conversation_id="c1", hop=3)

    with pytest.raises(ExchangeLimitError, match="3 messages deep"):
        await world.ask(sender=deep, max_hops=3)

    allowed = await world.ask(
        sender=service.Sender(session_key=B, conversation_id="c1", hop=2), max_hops=3
    )
    assert allowed.status == "pending"
    sent = envelope.from_provenance(world.turns_on(A)[0].input_provenance)
    assert sent is not None and sent.hop == 3 and sent.conversation_id == "c1"


async def test_a_fan_out_stops_at_the_message_limit(world: World) -> None:
    in_exchange = service.Sender(session_key=B, conversation_id="c-fan", hop=1)

    for target in (A, C, A):
        await world.ask(target=target, sender=in_exchange, expect_reply=False, max_messages=3)
    with pytest.raises(ExchangeLimitError, match="already holds 3"):
        await world.ask(target=C, sender=in_exchange, expect_reply=False, max_messages=3)

    assert await world.storage.peer_message_count("c-fan") == 3
    # Another exchange has its own count.
    other = service.Sender(session_key=B, conversation_id="c-other", hop=1)
    assert (await world.ask(sender=other, expect_reply=False, max_messages=3)).status == "queued"


async def test_the_count_survives_a_restart(tmp_path: Any) -> None:
    path = str(tmp_path / "sessions.db")
    first = SessionStorage(path)
    await first.connect()
    assert await first.count_peer_message("c1", limit=2, now_ms=1)
    assert await first.count_peer_message("c1", limit=2, now_ms=2)
    await first.close()

    again = SessionStorage(path)
    await again.connect()
    try:
        assert not await again.count_peer_message("c1", limit=2, now_ms=3)
        assert await again.peer_message_count("c1") == 2
        assert not await again.count_peer_message("c2", limit=0, now_ms=3)
        assert await again.prune_peer_conversations(before_ms=10) == 1
        assert await again.peer_message_count("c1") == 0
    finally:
        await again.close()


async def test_two_sends_racing_for_the_last_place_do_not_both_take_it(world: World) -> None:
    taken = await asyncio.gather(
        *(world.storage.count_peer_message("c-race", limit=3, now_ms=1) for _ in range(10))
    )

    assert sum(taken) == 3


# -- authority --------------------------------------------------------------


async def test_the_wake_runs_under_what_the_asking_turn_was_allowed(world: World) -> None:
    ceiling = ToolAuthority(allowed_tools=frozenset({"read_file"}))
    asked_from: list[str] = []

    async def task_ceiling(task_id: str) -> ToolAuthority:
        asked_from.append(task_id)
        return ceiling

    world.runtime.task_ceiling = task_ceiling  # type: ignore[method-assign]
    release = world.hold(A)
    await world.ask(sender=service.Sender(session_key=B, task_id="t-b"), wait_seconds=0)
    release.set()
    await world.settle()

    assert asked_from == ["t-b"]
    assert world.sent_kwargs["authority"] is ceiling
    # The delivery is its own idempotency key: sent twice, it is one turn.
    [row] = (await world.rows())[DELIVERED]
    assert world.sent_kwargs["idempotency_key"] == row["delivery_id"]
    assert "origin_task_id" not in world.sent_kwargs


# -- a sender that only takes replies while it runs -------------------------


async def test_a_subagents_reply_is_never_a_later_turn(world: World) -> None:
    release = world.hold(A)
    subagent = service.Sender(session_key=B, task_id="t-sub", inline_only=True)

    result = await world.ask(sender=subagent, wait_seconds=0.02)
    assert result.status == "pending" and result.inline_only
    release.set()
    await world.settle()

    assert world.turns_on(B) == []
    [row] = (await world.rows())[AWAITING]
    assert row["payload"]["reply"] == "answer to: ping"

    # The same run can still take it, and gets what the turn said then, not
    # what the session said since.
    world.answers.clear()
    reply = await world.router.wait(
        row["delivery_id"],
        request_task_id=result.task_id or "",
        target_session_key=A,
        waiter_session_key=B,
        waiter_task_id=None,
        timeout=1,
    )
    assert reply == replies.Reply(status="succeeded", text="answer to: ping")
    assert (await world.rows())[AWAITING] == []


async def test_a_reply_the_subagent_never_took_is_dropped_when_its_run_ends(world: World) -> None:
    world.hold(A)
    subagent = service.Sender(session_key=B, task_id="t-sub", inline_only=True)
    await world.ask(sender=subagent, wait_seconds=0)

    await world.router.on_task_terminal(
        task_id="t-sub", session_key=B, provenance={"kind": "x"}, status="succeeded"
    )
    world.gates[A].set()
    await world.settle()

    assert world.turns_on(B) == []
    rows = await world.rows()
    assert [row["reason"] for row in rows[DROPPED]] == [replies.REASON_REQUESTER_RUN_ENDED]
    assert not rows[AWAITING]


async def test_find_awaiting_only_shows_a_session_its_own_replies(world: World) -> None:
    world.hold(A)
    result = await world.ask(wait_seconds=0)

    mine = await world.router.find_awaiting(result.task_id or "", waiter_session_key=B)
    theirs = await world.router.find_awaiting(result.task_id or "", waiter_session_key=C)

    assert mine is not None and mine["source_session_key"] == A
    assert theirs is None
    world.gates[A].set()
    await world.settle()


# -- the chat a person asked from -------------------------------------------


async def test_a_persons_turn_has_its_wake_answer_posted_to_their_chat(world: World) -> None:
    target = {"channel_name": "telegram", "channel_id": "42", "thread_id": None}
    channel = world.with_channel(target)
    release = world.hold(A)

    world.on_record("t-b")
    person = service.Sender(session_key=B, task_id="t-b", for_person=True)
    await world.ask(sender=person, wait_seconds=0)
    release.set()
    await world.settle()

    assert channel.captured == [(B, "t-b")]
    assert [(d["session_key"], d["target"]) for d in channel.delivered] == [(B, target)]
    assert len(world.turns_on(B)) == 1
    assert world.sent_kwargs["stream_event_sink"] == "sink"


async def test_a_turn_a_peer_started_posts_nothing_to_a_chat(world: World) -> None:
    channel = world.with_channel({"channel_name": "telegram", "channel_id": "42"})
    release = world.hold(A)
    world.on_record("t-b")
    peer_started = service.Sender(session_key=B, task_id="t-b", conversation_id="c1", hop=1)

    await world.ask(sender=peer_started, wait_seconds=0)
    release.set()
    await world.settle()

    assert channel.captured == [] and channel.delivered == []
    assert len(world.turns_on(B)) == 1  # the wake itself still runs


async def test_a_turn_the_runtime_started_posts_nothing_to_a_chat(world: World) -> None:
    # A subagent's announce wake, a cron turn, a heartbeat on a chat session:
    # depth 0, on a session with a chat, and nobody asked from that chat.
    channel = world.with_channel({"channel_name": "telegram", "channel_id": "42"})
    release = world.hold(A)

    world.on_record("t-wake")
    await world.ask(sender=service.Sender(session_key=B, task_id="t-wake"), wait_seconds=0)
    release.set()
    await world.settle()

    assert channel.captured == [] and channel.delivered == []
    assert len(world.turns_on(B)) == 1


async def test_a_console_turn_has_no_chat_to_post_to(world: World) -> None:
    channel = world.with_channel(None)
    release = world.hold(A)

    world.on_record("t-b")
    person = service.Sender(session_key=B, task_id="t-b", for_person=True)
    await world.ask(sender=person, wait_seconds=0)
    release.set()
    await world.settle()

    assert channel.captured == [(B, "t-b")] and channel.delivered == []
    assert len(world.turns_on(B)) == 1


# -- a sender that is no longer there ---------------------------------------


@pytest.mark.parametrize("how", ["closed", "reset", "replaced"])
async def test_a_reply_is_not_delivered_to_a_sender_that_is_gone(world: World, how: str) -> None:
    release = world.hold(A)
    node = await world.manager.get_session(B)
    await world.ask(
        sender=service.Sender(session_key=B, session_id=node.session_id), wait_seconds=0
    )

    if how == "closed":
        await world.manager.close_session(B, source="test")
        reason = replies.REASON_REQUESTER_CLOSED
    elif how == "replaced":
        # A retry replaced the asking child; its row is still open.
        await world.storage.set_session_origin_key(
            B, "attempt", {"id": "attempt-1", "superseded_by": "attempt-2"}
        )
        reason = replies.REASON_REQUESTER_SUPERSEDED
    else:
        # What a chat reset does to the row: same key, a new conversation.
        await world.storage.conn.execute(
            "UPDATE sessions SET session_id = 'after-reset' WHERE session_key = ?", (B,)
        )
        await world.storage.conn.commit()
        reason = replies.REASON_REQUESTER_RESET
    release.set()
    await world.settle()

    assert world.turns_on(B) == []
    assert [row["reason"] for row in (await world.rows())[DROPPED]] == [reason]


async def test_a_reply_to_a_session_that_no_longer_exists_is_dropped(world: World) -> None:
    release = world.hold(A)
    await world.ask(sender=service.Sender(session_key="agent:main:webchat:ghost"), wait_seconds=0)

    release.set()
    await world.settle()

    assert [row["reason"] for row in (await world.rows())[DROPPED]] == [
        replies.REASON_REQUESTER_GONE
    ]


# -- failures and restarts --------------------------------------------------


async def test_a_wake_that_could_not_be_queued_is_retried_by_the_worker(world: World) -> None:
    world.send_errors.append(RuntimeError("runtime is draining"))
    release = world.hold(A)
    await world.ask(wait_seconds=0)
    release.set()
    await world.settle()

    [row] = (await world.rows())[PENDING]
    assert row["attempts"] == 1 and "draining" in row["last_error"]
    assert world.turns_on(B) == []

    await world.storage.update_turn_delivery(row["delivery_id"], next_attempt_at=0)
    worker = OutboxWorker(world.outbox, world.router.deliver)
    assert await worker.run_once() == 1
    await world.settle()

    assert [run.message for run in world.turns_on(B)] == ["answer to: ping"]
    assert len((await world.rows())[DELIVERED]) == 1


async def test_boot_answers_a_request_whose_turn_a_restart_abandoned(world: World) -> None:
    world.hold(A)
    result = await world.ask(wait_seconds=0)
    # The process dies: the turn never reports its end. The next boot marks
    # the task abandoned and reconciles.
    world.runtime.set_turn_end_listener(None)
    world.ledger.records[result.task_id or ""].status = AgentTaskStatus.ABANDONED
    fresh = World(world.storage, world.manager)
    fresh.ledger.records = world.ledger.records

    await fresh.router.reconcile(now_ms=int(time.time() * 1000))
    await fresh.settle()

    [wake] = fresh.turns_on(B)
    assert wake.message.startswith("[No answer: the request ended as abandoned")
    assert len((await fresh.rows())[DELIVERED]) == 1


async def test_boot_leaves_a_request_that_is_still_running(world: World) -> None:
    world.hold(A)
    await world.ask(wait_seconds=0)

    await world.router.reconcile(now_ms=int(time.time() * 1000))
    await world.settle()

    assert len((await world.rows())[AWAITING]) == 1
    assert world.turns_on(B) == []
    world.gates[A].set()
    await world.settle()
    assert len(world.turns_on(B)) == 1


async def test_boot_drops_what_no_waiter_can_take_and_what_was_never_queued(world: World) -> None:
    world.hold(A)
    subagent = service.Sender(session_key=B, task_id="t-sub", inline_only=True)
    await world.ask(sender=subagent, wait_seconds=0)
    never_queued = service.new_envelope(
        service.Sender(session_key=C),
        target_session_key=A,
        target_session_id=None,
        source_tool="sessions_send",
        message_kind=envelope.REQUEST,
    )
    await world.router.register(never_queued)
    now = int(time.time() * 1000)

    await world.router.reconcile(now_ms=now)
    assert len((await world.rows())[AWAITING]) == 1  # the unqueued one is still young
    await world.router.reconcile(now_ms=now + replies.UNQUEUED_GRACE_MS + 1)

    rows = await world.rows()
    assert sorted(row["reason"] for row in rows[DROPPED]) == [
        replies.REASON_NOT_QUEUED,
        replies.REASON_REQUESTER_RUN_ENDED,
    ]
    assert not rows[AWAITING]
    world.gates[A].set()
    await world.settle()
    assert world.turns_on(B) == [] and world.turns_on(C) == []


async def test_only_a_request_owes_a_reply(world: World) -> None:
    notify = service.new_envelope(
        service.Sender(session_key=B), target_session_key=A, target_session_id=None, source_tool="x"
    )

    assert replies.delivery_id_of(notify) is None
    with pytest.raises(ValueError):
        await world.router.register(notify)
    with pytest.raises(ValueError):
        replies.ReplyRouter(
            DurableOutbox(world.storage, "other"),
            runtime=world.runtime,  # type: ignore[arg-type]
            sessions=world.manager,
            read_answer=world._read_answer,
        )
