"""The durable outbox of results one session's turn owes another.

* A delivery is recorded once: its id is the idempotency key.
* A result is written before it is sent, and only one party takes a row out
  of ``awaiting``: the sender (``stage``) or the waiter (``claim``).
* A failed send is retried with backoff and dropped once too old; a row
  dropped meanwhile is never delivered.
* The worker drains what a previous process left pending, keeps off a
  hand-off in flight, and takes over one that is stuck.
* Rows of another kind are never touched; rows go with their sessions and are
  pruned once old.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import (
    AWAITING,
    BACKOFF_S,
    CLAIM_LEASE_S,
    CLAIMED,
    DELIVERED,
    DELIVERY_TIMEOUT_REASON,
    DROPPED,
    IN_FLIGHT_STALE_S,
    MAX_PENDING_AGE_S,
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
    clock.advance(CLAIM_LEASE_S)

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

    # Not due before the lease runs out, and in flight in this process after.
    assert await outbox.due() == []
    clock.advance(CLAIM_LEASE_S)
    assert await outbox.due() == []

    # A hand-off stuck for too long is taken over.
    clock.advance(IN_FLIGHT_STALE_S)
    assert [r["delivery_id"] for r in await outbox.due()] == ["d1"]


async def test_a_previous_process_leftover_is_due_after_the_lease(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock).stage(_delivery(text="x"))
    restarted = DurableOutbox(storage, KIND, clock=clock)

    assert await restarted.due() == []
    clock.advance(CLAIM_LEASE_S)
    assert [r["delivery_id"] for r in await restarted.due()] == ["d1"]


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
    clock.advance(CLAIM_LEASE_S + IN_FLIGHT_STALE_S)
    assert [r["delivery_id"] for r in await outbox.due()] == ["d1"]

    # The worker takes it over; the first attempt then reports a failure.
    outbox.begin("d1")
    await stale(RuntimeError("first attempt failed late"))

    # The takeover is still in flight: the row is not handed out a third time.
    clock.advance(BACKOFF_S[0])
    assert await outbox.due() == []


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
    previous = DurableOutbox(storage, KIND, clock=clock)
    await previous.stage(_delivery("a", text="1"))
    await previous.stage(_delivery("b", text="2"))
    clock.advance(CLAIM_LEASE_S)

    outbox = DurableOutbox(storage, KIND, clock=clock)
    sender = _Sender()
    assert await OutboxWorker(outbox, sender).run_once() == 2

    assert sender.sent == ["a", "b"]
    assert await _state(outbox, "a") == DELIVERED
    assert await _state(outbox, "b") == DELIVERED
    assert await OutboxWorker(outbox, sender).run_once() == 0


async def test_worker_retries_a_failed_send_and_then_delivers(
    storage: SessionStorage, clock: _Clock
) -> None:
    await DurableOutbox(storage, KIND, clock=clock).stage(_delivery(text="x"))
    clock.advance(CLAIM_LEASE_S)
    outbox = DurableOutbox(storage, KIND, clock=clock)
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
    await DurableOutbox(storage, KIND, clock=clock).stage(_delivery(text="x"))
    clock.advance(CLAIM_LEASE_S)
    outbox = DurableOutbox(storage, KIND, clock=clock)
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
    outbox = DurableOutbox(storage, KIND, claim_lease_s=0.0)
    await outbox.stage(_delivery(text="x"))
    outbox.release("d1")  # as if the first sender's process had died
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
    clock.advance(CLAIM_LEASE_S)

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


async def test_rows_go_with_either_session(storage: SessionStorage, clock: _Clock) -> None:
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

    assert await outbox.get("from-source") is None
    assert await outbox.get("to-source") is None
    assert await outbox.get("unrelated") is not None


def test_an_outbox_needs_a_kind_and_a_backoff(storage: SessionStorage) -> None:
    with pytest.raises(ValueError):
        DurableOutbox(storage, "")
    with pytest.raises(ValueError):
        DurableOutbox(storage, KIND, backoff_s=())


async def test_storage_refuses_unknown_fields(storage: SessionStorage) -> None:
    with pytest.raises(ValueError, match="unknown turn_deliveries fields"):
        await storage.update_turn_delivery("d1", kind="other")
