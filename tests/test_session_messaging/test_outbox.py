"""The durable outbox of results one session's turn owes another.

* A delivery is recorded once: its id is the idempotency key.
* A result is written before it is sent, and only one party takes a row out
  of ``awaiting``: the sender (``stage``) or the waiter (``claim``).
* A failed send is retried with backoff and dropped once too old; a row
  dropped meanwhile is never delivered.
* Sending is a transition in the table: one sender takes a row at a time,
  across outbox instances; the worker takes back what a previous process left
  held, and takes over an attempt that is stuck.
* Rows of another kind are never touched; rows go with the session they are
  owed to and are pruned once old.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import (
    ATTEMPT_LEASE_S,
    AWAITING,
    BACKOFF_S,
    CLAIMED,
    DELIVERED,
    DELIVERY_TIMEOUT_REASON,
    DROPPED,
    MAX_PENDING_AGE_S,
    ORDER_HOLD_S,
    ORDERED_ATTEMPTS,
    PENDING,
    RETENTION_S,
    Delivery,
    DurableOutbox,
    OutboxWorker,
    Report,
)

KIND = "test_kind"
SOURCE = "agent:worker:main"
DEST = "agent:main:main"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def outbox(storage: SessionStorage, clock: _Clock) -> DurableOutbox:
    return DurableOutbox(storage, KIND, clock=clock)


def _delivery(delivery_id: str = "d1", **payload: Any) -> Delivery:
    return Delivery(
        delivery_id=delivery_id,
        source_session_key=SOURCE,
        dest_session_key=DEST,
        source_task_id="task-source",
        dest_session_id="sess-dest",
        dest_task_id="task-dest",
        payload=dict(payload),
    )


async def _state(outbox: DurableOutbox, delivery_id: str = "d1") -> str | None:
    row = await outbox.get(delivery_id)
    return None if row is None else row["state"]


async def test_expect_records_an_awaiting_row_once(outbox: DurableOutbox) -> None:
    assert await outbox.expect(_delivery()) is True
    assert await outbox.expect(_delivery()) is False

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == AWAITING
    assert row["kind"] == KIND
    assert row["source_session_key"] == SOURCE
    assert row["source_task_id"] == "task-source"
    assert row["dest_session_key"] == DEST
    assert row["dest_session_id"] == "sess-dest"
    assert row["dest_task_id"] == "task-dest"
    assert [r["delivery_id"] for r in await outbox.awaiting()] == ["d1"]


async def test_stage_writes_the_result_onto_the_awaiting_row(outbox: DurableOutbox) -> None:
    await outbox.expect(_delivery())

    assert await outbox.stage(_delivery(text="the answer")) is True

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == PENDING
    assert row["payload"] == {"text": "the answer"}
    assert await outbox.awaiting() == []


async def test_stage_without_an_expectation_creates_the_row(outbox: DurableOutbox) -> None:
    assert await outbox.stage(_delivery(text="x")) is True
    assert await _state(outbox) == PENDING


async def test_a_delivery_is_staged_only_once(outbox: DurableOutbox) -> None:
    assert await outbox.stage(_delivery(text="first")) is True
    assert await outbox.stage(_delivery(text="second")) is False

    row = await outbox.get("d1")
    assert row is not None and row["payload"] == {"text": "first"}


async def test_claim_takes_an_awaiting_row_for_the_waiter(outbox: DurableOutbox) -> None:
    await outbox.expect(_delivery())

    assert await outbox.claim("d1", payload={"text": "inline"}) is True
    assert await outbox.claim("d1") is False

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == CLAIMED
    assert row["payload"] == {"text": "inline"}
    # The sender arrives second: the result is not sent as well.
    assert await outbox.stage(_delivery(text="late")) is False
    assert await _state(outbox) == CLAIMED


async def test_a_staged_row_can_no_longer_be_claimed(outbox: DurableOutbox) -> None:
    await outbox.expect(_delivery())
    await outbox.stage(_delivery(text="x"))

    assert await outbox.claim("d1") is False
    assert await _state(outbox) == PENDING


async def test_claim_and_stage_racing_have_one_winner(outbox: DurableOutbox) -> None:
    for index in range(20):
        delivery_id = f"race-{index}"
        await outbox.expect(_delivery(delivery_id))
        claimed, staged = await asyncio.gather(
            outbox.claim(delivery_id), outbox.stage(_delivery(delivery_id, text="x"))
        )
        assert claimed != staged, (delivery_id, claimed, staged)
        assert await _state(outbox, delivery_id) == (CLAIMED if claimed else PENDING)


async def test_claim_of_an_unknown_delivery_is_refused(outbox: DurableOutbox) -> None:
    assert await outbox.claim("nope") is False


async def test_delivered_marks_a_pending_row(outbox: DurableOutbox) -> None:
    await outbox.stage(_delivery(text="x"))
    await outbox.delivered("d1")
    assert await _state(outbox) == DELIVERED
    # Delivered rows never come back.
    assert await outbox.stage(_delivery(text="again")) is False


async def test_drop_stops_an_awaiting_and_a_pending_row(outbox: DurableOutbox) -> None:
    await outbox.expect(_delivery("a"))
    await outbox.stage(_delivery("p", text="x"))

    assert await outbox.drop("a", reason="requester_gone") is True
    assert await outbox.drop("p", reason="requester_gone") is True

    for delivery_id in ("a", "p"):
        row = await outbox.get(delivery_id)
        assert row is not None
        assert row["state"] == DROPPED
        assert row["reason"] == "requester_gone"
    # A result arriving for a dropped row is not sent after all.
    assert await outbox.stage(_delivery("a", text="late")) is False
    # ... and a late acknowledgement does not resurrect it.
    await outbox.delivered("p")
    assert await _state(outbox, "p") == DROPPED


async def test_drop_leaves_finished_rows_alone(outbox: DurableOutbox) -> None:
    await outbox.stage(_delivery(text="x"))
    await outbox.delivered("d1")
    assert await outbox.drop("d1", reason="late") is False
    assert await _state(outbox) == DELIVERED


async def test_drop_can_record_a_delivery_that_never_existed(outbox: DurableOutbox) -> None:
    assert await outbox.drop("ghost", reason="x") is False
    assert await outbox.drop(_delivery("ghost"), reason="must_not_happen") is True
    assert await _state(outbox, "ghost") == DROPPED
    assert await outbox.stage(_delivery("ghost", text="x")) is False


async def test_a_failed_send_is_retried_with_backoff(outbox: DurableOutbox, clock: _Clock) -> None:
    await outbox.stage(_delivery(text="x"))

    for attempt, delay in enumerate(BACKOFF_S + (BACKOFF_S[-1],), start=1):
        await outbox.failed("d1", f"boom {attempt}")
        row = await outbox.get("d1")
        assert row is not None
        assert row["state"] == PENDING
        assert row["attempts"] == attempt
        assert row["last_error"] == f"boom {attempt}"
        assert row["next_attempt_at"] == clock.now + int(delay * 1000)
        assert await outbox.due() == []
        clock.advance(delay)
        assert [r["delivery_id"] for r in await outbox.due()] == ["d1"]


async def test_a_delivery_too_old_is_dropped_and_reported(
    storage: SessionStorage, clock: _Clock
) -> None:
    dropped: list[tuple[str, str]] = []

    async def _on_dropped(row: dict[str, Any], reason: str) -> None:
        dropped.append((row["delivery_id"], reason))

    outbox = DurableOutbox(storage, KIND, clock=clock, on_dropped=_on_dropped)
    await outbox.stage(_delivery(text="x"))
    clock.advance(MAX_PENDING_AGE_S)

    await outbox.failed("d1", "still down")

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == DROPPED
    assert row["reason"] == DELIVERY_TIMEOUT_REASON
    assert dropped == [("d1", DELIVERY_TIMEOUT_REASON)]


async def test_a_failing_drop_listener_does_not_break_the_outbox(
    storage: SessionStorage, clock: _Clock
) -> None:
    async def _on_dropped(row: dict[str, Any], reason: str) -> None:
        raise RuntimeError("listener bug")

    outbox = DurableOutbox(storage, KIND, clock=clock, on_dropped=_on_dropped)
    await outbox.stage(_delivery(text="x"))
    clock.advance(MAX_PENDING_AGE_S)

    await outbox.failed("d1", "down")

    assert await _state(outbox) == DROPPED


async def test_the_first_sender_holds_a_lease_the_worker_respects(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_delivery(text="x"))

    # Held while the first attempt is out, in the table and so for everyone.
    assert await outbox.due() == []
    clock.advance(ATTEMPT_LEASE_S - 1)
    assert await outbox.due() == []
    row = await outbox.get("d1")
    assert row is not None and row["lease_owner"] and row["staged_at"]

    # A hand-off stuck for too long is taken over.
    clock.advance(1)
    assert [r["delivery_id"] for r in await outbox.due()] == ["d1"]


async def test_a_row_a_dead_process_was_sending_is_taken_back_at_once(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock, owner="old").stage(_delivery(text="x"))
    restarted = DurableOutbox(storage, KIND, clock=clock, owner="new")

    assert await restarted.due() == []
    assert await restarted.recover() == 1
    assert [r["delivery_id"] for r in await restarted.due()] == ["d1"]


async def test_recover_leaves_this_process_own_sends_alone(
    storage: SessionStorage, clock: _Clock
) -> None:
    first = DurableOutbox(storage, KIND, clock=clock)
    second = DurableOutbox(storage, KIND, clock=clock)
    await first.stage(_delivery(text="x"))

    assert await second.recover() == 0
    assert await second.due() == []
    clock.advance(ATTEMPT_LEASE_S)
    assert [r["delivery_id"] for r in await second.due()] == ["d1"]


async def test_only_one_of_two_outboxes_takes_a_due_row(
    storage: SessionStorage, clock: _Clock
) -> None:
    first = DurableOutbox(storage, KIND, clock=clock)
    second = DurableOutbox(storage, KIND, clock=clock)
    await first.stage(_delivery(text="x"))
    await first.failed("d1", "boom")
    clock.advance(BACKOFF_S[0])
    [seen_by_first] = await first.due()
    [seen_by_second] = await second.due()

    taken = await asyncio.gather(first.take(seen_by_first), second.take(seen_by_second))

    assert sorted(taken) == [False, True]
    assert await first.due() == [] and await second.due() == []


async def test_two_workers_send_a_due_row_once(storage: SessionStorage, clock: _Clock) -> None:
    await DurableOutbox(storage, KIND, clock=clock, owner="old").stage(_delivery(text="x"))
    senders = [_Sender(), _Sender()]
    workers = []
    for sender in senders:
        outbox = DurableOutbox(storage, KIND, clock=clock, owner="new")
        await outbox.recover()
        workers.append(OutboxWorker(outbox, sender))

    handed = await asyncio.gather(*(worker.run_once() for worker in workers))

    assert sorted(handed) == [0, 1]
    assert sorted(sender.sent for sender in senders) == [[], ["d1"]]


async def test_held_rows_do_not_crowd_due_ones_out(storage: SessionStorage, clock: _Clock) -> None:
    outbox = DurableOutbox(storage, KIND, clock=clock)
    for index in range(60):
        await outbox.stage(_to(f"held-{index:02d}", f"agent:main:webchat:{index:02d}"))
    other = DurableOutbox(storage, KIND, clock=clock)
    await other.stage(_delivery("late", text="x"))
    await other.failed("late", "boom")
    clock.advance(BACKOFF_S[0])

    assert [r["delivery_id"] for r in await outbox.due(limit=50)] == ["late"]


def _to(delivery_id: str, dest: str) -> Delivery:
    return Delivery(
        delivery_id=delivery_id, source_session_key=SOURCE, dest_session_key=dest, payload={}
    )


async def test_a_destination_gets_its_deliveries_in_order(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    """A row waiting out a backoff keeps the later rows of its destination behind it."""
    await outbox.stage(_to("first", DEST))
    clock.advance(1)
    await outbox.stage(_to("second", DEST))
    await outbox.stage(_to("elsewhere", "agent:main:webchat:other"))
    await outbox.failed("first", "boom")  # retried in BACKOFF_S[0]
    await outbox.failed("second", "boom")
    await outbox.failed("elsewhere", "boom")
    clock.advance(BACKOFF_S[0])
    await outbox.failed("first", "boom")  # now in its second, longer backoff
    clock.advance(BACKOFF_S[1] - 1)

    # 'second' is due by its own clock, but 'first' has not gone yet.
    assert [r["delivery_id"] for r in await outbox.due()] == ["elsewhere"]
    clock.advance(1)
    assert [r["delivery_id"] for r in await outbox.due()] == ["first", "elsewhere"]

    [first, _] = await outbox.due()
    assert await outbox.take(first)
    assert [r["delivery_id"] for r in await outbox.due()] == ["elsewhere"]  # still behind it
    await outbox.delivered("first")
    assert [r["delivery_id"] for r in await outbox.due()] == ["second", "elsewhere"]


async def test_a_row_that_is_settled_or_not_yet_answered_holds_nothing_back(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.expect(_to("unanswered", DEST))
    await outbox.stage(_to("gone", DEST))
    await outbox.drop("gone", reason="test")
    clock.advance(1)
    await outbox.stage(_to("next", DEST))
    await outbox.failed("next", "boom")
    clock.advance(BACKOFF_S[0])

    assert [r["delivery_id"] for r in await outbox.due()] == ["next"]


async def test_an_old_row_another_sender_just_took_is_not_dropped_under_it(
    storage: SessionStorage, clock: _Clock
) -> None:
    dropped: list[str] = []

    async def on_dropped(row: dict[str, Any], _reason: str) -> None:
        dropped.append(row["delivery_id"])

    slow = DurableOutbox(storage, KIND, clock=clock, on_dropped=on_dropped, owner="slow")
    quick = DurableOutbox(storage, KIND, clock=clock, on_dropped=on_dropped, owner="quick")
    await slow.stage(_delivery(text="x"))
    await slow.failed("d1", "boom")
    clock.advance(MAX_PENDING_AGE_S)
    [seen_by_slow] = await slow.due()
    [seen_by_quick] = await quick.due()
    assert await quick.take(seen_by_quick)  # it is sending the row now

    assert not await slow.expire(seen_by_slow)

    assert await _state(slow) == PENDING and dropped == []
    await quick.failed("d1", "boom again", attempt=quick._attempts["d1"])
    assert await _state(slow) == DROPPED and dropped == ["d1"]  # its holder gives up on it


async def test_reporter_records_only_the_first_outcome(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_delivery(text="x"))
    report = outbox.reporter("d1")

    await report(None)
    await report(RuntimeError("late failure"))

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == DELIVERED
    assert row["attempts"] == 0


async def test_a_stale_reporter_does_not_end_the_takeover_attempt(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_delivery(text="x"))
    stale = outbox.reporter("d1")
    clock.advance(ATTEMPT_LEASE_S)
    [row] = await outbox.due()

    # The worker takes it over; the first attempt then reports a failure.
    assert await outbox.take(row)
    await stale(RuntimeError("first attempt failed late"))

    # The takeover is still in flight: the row is not handed out a third time.
    clock.advance(BACKOFF_S[0])
    assert await outbox.due() == []
    current = await outbox.get("d1")
    assert current is not None and current["attempts"] == 0


class _Sender:
    """A ``deliver`` callable: records rows, fails the ones it is told to."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fail: set[str] = set()
        self.raise_for: set[str] = set()

    async def __call__(self, row: dict[str, Any], report: Report) -> None:
        delivery_id = row["delivery_id"]
        if delivery_id in self.raise_for:
            raise RuntimeError("hand-off refused")
        self.sent.append(delivery_id)
        await report(RuntimeError("send failed") if delivery_id in self.fail else None)


async def test_worker_drains_what_a_previous_process_left(
    storage: SessionStorage, clock: _Clock
) -> None:
    previous = DurableOutbox(storage, KIND, clock=clock, owner="old")
    await previous.stage(_delivery("a", text="1"))
    await previous.stage(_delivery("b", text="2"))

    outbox = DurableOutbox(storage, KIND, clock=clock, owner="new")
    await outbox.recover()
    sender = _Sender()
    assert await OutboxWorker(outbox, sender).run_once() == 2

    assert sender.sent == ["a", "b"]
    assert await _state(outbox, "a") == DELIVERED
    assert await _state(outbox, "b") == DELIVERED
    assert await OutboxWorker(outbox, sender).run_once() == 0


async def test_worker_retries_a_failed_send_and_then_delivers(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock, owner="old").stage(_delivery(text="x"))
    outbox = DurableOutbox(storage, KIND, clock=clock, owner="new")
    await outbox.recover()
    sender = _Sender()
    worker = OutboxWorker(outbox, sender)

    sender.fail.add("d1")
    await worker.run_once()
    assert await _state(outbox) == PENDING
    assert await worker.run_once() == 0  # backing off

    sender.fail.clear()
    clock.advance(BACKOFF_S[0])
    assert await worker.run_once() == 1
    assert await _state(outbox) == DELIVERED
    assert sender.sent == ["d1", "d1"]


async def test_worker_records_a_refused_hand_off_as_a_failure(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock, owner="old").stage(_delivery(text="x"))
    outbox = DurableOutbox(storage, KIND, clock=clock, owner="new")
    await outbox.recover()
    sender = _Sender()
    sender.raise_for.add("d1")

    assert await OutboxWorker(outbox, sender).run_once() == 0

    row = await outbox.get("d1")
    assert row is not None
    assert row["state"] == PENDING
    assert row["attempts"] == 1
    assert row["last_error"] == "hand-off refused"


async def test_worker_drops_an_over_age_row_without_sending_it(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock).stage(_delivery(text="x"))
    clock.advance(MAX_PENDING_AGE_S)
    outbox = DurableOutbox(storage, KIND, clock=clock)
    sender = _Sender()

    assert await OutboxWorker(outbox, sender).run_once() == 0

    assert sender.sent == []
    assert await _state(outbox) == DROPPED


async def test_worker_start_and_stop(storage: SessionStorage) -> None:
    outbox = DurableOutbox(storage, KIND)
    await outbox.stage(_delivery(text="x"))
    await outbox.release("d1")  # the first hand-off never started
    sender = _Sender()
    worker = OutboxWorker(outbox, sender, interval_s=0.01)

    worker.start()
    try:
        for _ in range(200):
            if await _state(outbox) == DELIVERED:
                break
            await asyncio.sleep(0.01)
    finally:
        await worker.stop()

    assert await _state(outbox) == DELIVERED
    assert sender.sent == ["d1"]


async def test_an_outbox_only_sees_its_own_kind(storage: SessionStorage, clock: _Clock) -> None:
    mine = DurableOutbox(storage, KIND, clock=clock)
    other = DurableOutbox(storage, "other_kind", clock=clock)
    await other.stage(_delivery("theirs", text="x"))
    await other.expect(_delivery("theirs-awaiting"))
    clock.advance(ATTEMPT_LEASE_S)

    assert await mine.get("theirs") is None
    assert await mine.due() == []
    assert await mine.awaiting() == []
    assert await mine.claim("theirs-awaiting") is False
    assert await mine.drop("theirs", reason="x") is False
    with pytest.raises(ValueError, match="other_kind"):
        await mine.stage(_delivery("theirs", text="hijack"))
    assert await _state(other, "theirs") == PENDING


async def test_awaiting_can_be_listed_by_source_run_and_destination(
    outbox: DurableOutbox,
) -> None:
    await outbox.expect(_delivery("a"))
    await outbox.expect(
        Delivery(
            delivery_id="b",
            source_session_key=SOURCE,
            dest_session_key="agent:other:main",
            source_task_id="task-other",
        )
    )

    by_source = await outbox.awaiting(source_task_id="task-other")
    by_dest = await outbox.awaiting(dest_session_key=DEST)
    assert [r["delivery_id"] for r in by_source] == ["b"]
    assert [r["delivery_id"] for r in by_dest] == ["a"]


async def test_finished_rows_are_pruned_after_the_retention(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_delivery("done", text="x"))
    await outbox.delivered("done")
    await outbox.expect(_delivery("never"))
    await outbox.stage(_delivery("live", text="x"))

    clock.advance(RETENTION_S - 1)
    assert await outbox.prune() == 0
    clock.advance(2)
    assert await outbox.prune() == 2

    assert await outbox.get("done") is None
    assert await outbox.get("never") is None
    # A pending row is the worker's to drop, never the pruner's.
    assert await _state(outbox, "live") == PENDING


async def test_rows_go_with_the_session_they_are_owed_to(
    storage: SessionStorage, clock: _Clock
) -> None:
    outbox = DurableOutbox(storage, KIND, clock=clock)
    await outbox.expect(_delivery("from-source"))
    await outbox.expect(
        Delivery(delivery_id="to-source", source_session_key=DEST, dest_session_key=SOURCE)
    )
    await outbox.expect(
        Delivery(
            delivery_id="unrelated",
            source_session_key="agent:a:main",
            dest_session_key="agent:b:main",
        )
    )

    await storage.delete_session(SOURCE)

    # What the deleted session was still to hand over stays for its destination.
    assert await outbox.get("from-source") is not None
    assert await outbox.get("to-source") is None
    assert await outbox.get("unrelated") is not None


def test_an_outbox_needs_a_kind_and_a_backoff(storage: SessionStorage) -> None:
    with pytest.raises(ValueError):
        DurableOutbox(storage, "")
    with pytest.raises(ValueError):
        DurableOutbox(storage, KIND, backoff_s=())


async def test_storage_refuses_unknown_fields(storage: SessionStorage) -> None:
    with pytest.raises(ValueError, match="unknown turn_deliveries fields"):
        await storage.update_turn_delivery("d1", bogus="other")


async def test_the_age_limit_counts_from_when_the_result_was_written(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    """A delivery expected long before its result exists is not old when it is staged."""
    await outbox.expect(_delivery())
    clock.advance(MAX_PENDING_AGE_S * 2)  # the source turn ran for an hour
    assert await outbox.stage(_delivery(text="x"))

    await outbox.failed("d1", "boom")
    assert await _state(outbox) == PENDING

    clock.advance(BACKOFF_S[0])
    [row] = await outbox.due()
    assert await outbox.expire(row) is False

    clock.advance(MAX_PENDING_AGE_S)
    [row] = await outbox.due()
    assert await outbox.expire(row) is True
    assert await _state(outbox) == DROPPED


async def test_drop_takes_a_row_that_was_staged_since_it_was_read(
    storage: SessionStorage, clock: _Clock
) -> None:
    """``drop`` is one step: it does not lose to a ``stage`` between a read and a write."""
    outbox = DurableOutbox(storage, KIND, clock=clock)
    await outbox.expect(_delivery())
    real_update = storage.update_turn_delivery
    staged = False

    async def _stage_first(delivery_id: str, **kwargs: Any) -> bool:
        nonlocal staged
        if not staged and kwargs.get("state") == DROPPED:
            staged = True
            await real_update(delivery_id, expected_state=AWAITING, state=PENDING)
        return await real_update(delivery_id, **kwargs)

    storage.update_turn_delivery = _stage_first  # type: ignore[method-assign]

    assert await outbox.drop("d1", reason="cancelled") is True
    assert await _state(outbox) == DROPPED


async def test_drop_of_a_delivery_recorded_meanwhile_still_drops_it(
    outbox: DurableOutbox,
) -> None:
    await outbox.expect(_delivery())

    assert await outbox.drop(_delivery(), reason="cancelled") is True
    assert await _state(outbox) == DROPPED
    assert await outbox.drop(_delivery(), reason="again") is False


async def test_deleting_the_source_session_keeps_what_it_still_owes(
    storage: SessionStorage, outbox: DurableOutbox
) -> None:
    await outbox.stage(_delivery("owed", text="x"))
    await outbox.expect(_delivery("expected"))
    await outbox.stage(_delivery("done", text="x"))
    await outbox.delivered("done")

    await storage.delete_session(SOURCE)

    assert await _state(outbox, "owed") == PENDING
    assert await _state(outbox, "expected") == AWAITING
    assert await outbox.get("done") is None


async def test_deleting_the_destination_session_takes_its_deliveries(
    storage: SessionStorage, outbox: DurableOutbox
) -> None:
    await outbox.stage(_delivery("owed", text="x"))

    await storage.delete_session(DEST)

    assert await outbox.get("owed") is None


async def test_a_transition_never_touches_another_kinds_row(
    storage: SessionStorage, clock: _Clock
) -> None:
    mine = DurableOutbox(storage, KIND, clock=clock)
    other = DurableOutbox(storage, "other_kind", clock=clock)
    await other.expect(_delivery("theirs"))

    assert await mine.claim("theirs") is False
    assert await mine.drop("theirs", reason="x") is False
    await mine.delivered("theirs")
    await mine.failed("theirs", "boom")

    row = await other.get("theirs")
    assert row is not None and row["state"] == AWAITING and row["attempts"] == 0


def _ddl(sql: str) -> str:
    return " ".join(sql.split())


def test_the_migration_and_storage_create_the_same_table() -> None:
    """``V023`` and ``SessionStorage.connect`` must not drift apart."""
    import importlib.util
    from pathlib import Path
    from unittest.mock import patch

    from agentos.session import storage as storage_module

    path = Path(__file__).parents[2] / "migrations" / "V023__turn_deliveries.py"
    spec = importlib.util.spec_from_file_location("v023_turn_deliveries", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda *args, **kwargs: None):
        spec.loader.exec_module(migration)

    assert _ddl(migration.CREATE_TABLE) == _ddl(storage_module._CREATE_TURN_DELIVERIES)
    assert {
        _ddl(migration.CREATE_INDEX_DUE),
        _ddl(migration.CREATE_INDEX_SOURCE),
        _ddl(migration.CREATE_INDEX_DEST),
    } == {
        _ddl(storage_module._CREATE_IDX_TURN_DELIVERIES_DUE),
        _ddl(storage_module._CREATE_IDX_TURN_DELIVERIES_SOURCE),
        _ddl(storage_module._CREATE_IDX_TURN_DELIVERIES_DEST),
    }
    columns = {
        line.split()[0] for line in migration.CREATE_TABLE.splitlines() if line.startswith("    ")
    }
    assert columns == set(storage_module._TURN_DELIVERY_COLUMNS)


# -- order within a destination is kept for a while, not for ever -------------


async def test_a_row_that_keeps_failing_stops_holding_the_later_ones(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    """A row that always fails must not starve its destination until both are
    dropped as too old: after a few attempts the later rows go ahead of it."""
    await outbox.stage(_to("first", DEST))
    clock.advance(1)
    await outbox.stage(_to("second", DEST))
    for attempt in range(ORDERED_ATTEMPTS - 1):
        await outbox.failed("first", "boom")
        clock.advance(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
        # Due itself, and still ahead of 'second'.
        assert [r["delivery_id"] for r in await outbox.due()] == ["first"]

    await outbox.failed("first", "boom")

    assert [r["delivery_id"] for r in await outbox.due()] == ["second"]
    [second] = await outbox.due()
    assert await outbox.take(second)
    await outbox.delivered("second")
    clock.advance(max(BACKOFF_S))
    assert [r["delivery_id"] for r in await outbox.due()] == ["first"]  # still retried


async def test_a_row_handed_off_without_an_outcome_holds_the_later_ones_only_briefly(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_to("first", DEST))  # taken by its stager; no outcome ever comes
    clock.advance(1)
    await outbox.stage(_to("second", DEST))

    clock.advance(ORDER_HOLD_S - 2)
    assert await outbox.due() == []
    clock.advance(2)

    assert [r["delivery_id"] for r in await outbox.due()] == ["second"]
    assert ORDER_HOLD_S < ATTEMPT_LEASE_S


async def test_staging_behind_an_older_pending_row_leaves_the_send_to_the_worker(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    """The stager of a later row must not send it past an earlier one that is
    backing off: it is told not to send, and the row is not held."""
    assert await outbox.stage(_to("first", DEST))
    await outbox.failed("first", "boom")
    clock.advance(0.001)

    assert not await outbox.stage(_to("second", DEST))

    assert await _state(outbox, "second") == PENDING
    assert await outbox.due() == []  # behind 'first', which is backing off
    clock.advance(BACKOFF_S[0])
    [first] = await outbox.due()
    assert first["delivery_id"] == "first" and await outbox.take(first)
    await outbox.delivered("first")
    # Not held by anyone: due the moment the earlier row is settled.
    assert [r["delivery_id"] for r in await outbox.due()] == ["second"]


async def test_an_awaited_result_staged_behind_an_older_row_is_left_to_the_worker_too(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_to("first", DEST))
    await outbox.failed("first", "boom")
    clock.advance(1)
    await outbox.expect(_to("second", DEST))
    clock.advance(1)

    assert not await outbox.stage(_to("second", DEST))

    row = await outbox.get("second")
    assert row is not None and row["state"] == PENDING and row["lease_owner"] is None


async def test_staging_is_not_held_back_by_other_destinations_or_spent_rows(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.stage(_to("elsewhere", "agent:main:webchat:other"))
    await outbox.failed("elsewhere", "boom")
    await outbox.stage(_to("first", DEST))
    for _ in range(ORDERED_ATTEMPTS):
        await outbox.failed("first", "boom")
    clock.advance(1)

    assert await outbox.stage(_to("second", DEST))
