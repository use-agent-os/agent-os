"""What the shared outbox takes over from the outbox of subagent wakes.

* A row dropped for one reason can be given another reason, or put back to
  ``awaiting``; both only while it is still dropped for the reason named.
* Dropped rows are listed by reason, for one destination or for all.
* What a destination is still owed is its awaiting and its pending rows.
* A row given up on is reported to the drop listener with its reason.
* With no ordering asked for, one destination's rows do not wait for each
  other.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import (
    AWAITING,
    DELIVERY_TIMEOUT_REASON,
    DROPPED,
    MAX_PENDING_AGE_S,
    PENDING,
    Delivery,
    DurableOutbox,
)

KIND = "test_kind"
SOURCE = "agent:worker:main"
DEST = "agent:main:main"
OTHER_DEST = "agent:main:webchat:other"
HELD = "parent_recovering"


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


def _delivery(delivery_id: str = "d1", dest: str = DEST, **payload: Any) -> Delivery:
    return Delivery(
        delivery_id=delivery_id,
        source_session_key=SOURCE,
        dest_session_key=dest,
        payload=dict(payload),
    )


async def _row(outbox: DurableOutbox, delivery_id: str = "d1") -> dict[str, Any]:
    row = await outbox.get(delivery_id)
    assert row is not None
    return row


# -- hasten ----------------------------------------------------------------------


async def test_a_row_that_waits_for_its_next_try_can_be_made_due(outbox: DurableOutbox) -> None:
    await outbox.stage(_delivery())
    await outbox.failed("d1", "not now")
    assert await outbox.due() == []

    assert await outbox.hasten("d1") is True

    (row,) = await outbox.due()
    assert row["attempts"] == 1  # the failure still counts
    assert await outbox.hasten("d1") is False


async def test_a_row_that_is_being_sent_is_not_made_due(outbox: DurableOutbox) -> None:
    await outbox.stage(_delivery())
    await outbox.release("d1")
    (row,) = await outbox.due()
    assert await outbox.take(row)

    assert await outbox.hasten("d1") is False
    assert await outbox.due() == []
    assert await outbox.hasten("unknown") is False


# -- reopen ----------------------------------------------------------------------


async def test_a_row_dropped_for_the_reason_named_goes_back_to_awaiting(
    outbox: DurableOutbox,
) -> None:
    await outbox.expect(_delivery())
    await outbox.drop("d1", reason=HELD)

    assert await outbox.reopen("d1", reason=HELD) is True

    row = await _row(outbox)
    assert (row["state"], row["reason"]) == (AWAITING, None)
    # ... and is a delivery like any other from there: its result can be staged.
    assert await outbox.stage(_delivery(text="the results")) is True
    assert (await _row(outbox))["state"] == PENDING


async def test_a_row_dropped_for_another_reason_is_not_reopened(outbox: DurableOutbox) -> None:
    await outbox.drop(_delivery(), reason="parent_aborted")

    assert await outbox.reopen("d1", reason=HELD) is False

    row = await _row(outbox)
    assert (row["state"], row["reason"]) == (DROPPED, "parent_aborted")


@pytest.mark.parametrize("state", [AWAITING, PENDING])
async def test_a_row_that_is_not_dropped_is_not_reopened(outbox: DurableOutbox, state: str) -> None:
    await outbox.expect(_delivery())
    if state == PENDING:
        await outbox.stage(_delivery(text="the results"))

    assert await outbox.reopen("d1", reason=HELD) is False

    assert (await _row(outbox))["state"] == state


async def test_reopening_a_row_never_recorded_changes_nothing(outbox: DurableOutbox) -> None:
    assert await outbox.reopen("d1", reason=HELD) is False
    assert await outbox.get("d1") is None


async def test_a_row_of_another_kind_is_not_reopened(
    storage: SessionStorage, clock: _Clock, outbox: DurableOutbox
) -> None:
    theirs = DurableOutbox(storage, "another_kind", clock=clock)
    await theirs.drop(_delivery(), reason=HELD)

    assert await outbox.reopen("d1", reason=HELD) is False

    assert (await _row(theirs))["state"] == DROPPED


# -- redrop ----------------------------------------------------------------------


async def test_a_dropped_row_takes_a_new_reason_and_stays_dropped(outbox: DurableOutbox) -> None:
    await outbox.drop(_delivery(), reason=HELD)

    assert await outbox.redrop("d1", reason=HELD, new_reason="parent_resumed") is True

    row = await _row(outbox)
    assert (row["state"], row["reason"]) == (DROPPED, "parent_resumed")
    # Final: what reopens a held row no longer matches it.
    assert await outbox.reopen("d1", reason=HELD) is False


async def test_a_row_dropped_for_another_reason_keeps_it(outbox: DurableOutbox) -> None:
    await outbox.drop(_delivery(), reason="parent_aborted")

    assert await outbox.redrop("d1", reason=HELD, new_reason="parent_resumed") is False

    assert (await _row(outbox))["reason"] == "parent_aborted"


async def test_a_row_that_is_not_dropped_takes_no_reason(outbox: DurableOutbox) -> None:
    await outbox.expect(_delivery())

    assert await outbox.redrop("d1", reason=HELD, new_reason="parent_resumed") is False

    row = await _row(outbox)
    assert (row["state"], row["reason"]) == (AWAITING, None)


# -- listing ---------------------------------------------------------------------


async def test_dropped_rows_are_listed_by_reason_and_destination(
    outbox: DurableOutbox, clock: _Clock
) -> None:
    await outbox.drop(_delivery("d1"), reason=HELD)
    clock.advance(1)
    await outbox.drop(_delivery("d2", dest=OTHER_DEST), reason=HELD)
    clock.advance(1)
    await outbox.drop(_delivery("d3"), reason="parent_aborted")
    clock.advance(1)
    await outbox.drop(_delivery("d4"), reason=HELD)
    await outbox.expect(_delivery("d5"))

    def ids(rows: list[dict[str, Any]]) -> list[str]:
        return [row["delivery_id"] for row in rows]

    # Oldest first; any destination's when none is named.
    assert ids(await outbox.dropped(reason=HELD)) == ["d1", "d2", "d4"]
    assert ids(await outbox.dropped(reason=HELD, dest_session_key=DEST)) == ["d1", "d4"]
    assert ids(await outbox.dropped(reason="parent_aborted", dest_session_key=DEST)) == ["d3"]
    assert await outbox.dropped(reason="no_such_reason") == []


async def test_dropped_rows_of_another_kind_are_not_listed(
    storage: SessionStorage, clock: _Clock, outbox: DurableOutbox
) -> None:
    await DurableOutbox(storage, "another_kind", clock=clock).drop(_delivery(), reason=HELD)

    assert await outbox.dropped(reason=HELD) == []


async def test_what_a_destination_is_owed_is_its_awaiting_and_pending_rows(
    outbox: DurableOutbox,
) -> None:
    await outbox.expect(_delivery("waiting"))
    await outbox.stage(_delivery("written", text="the results"))
    await outbox.stage(_delivery("sent", text="sent"))
    await outbox.delivered("sent")
    await outbox.drop(_delivery("dropped"), reason="parent_aborted")
    await outbox.expect(_delivery("theirs", dest=OTHER_DEST))

    owed = await outbox.owed(DEST)

    assert [(row["delivery_id"], row["state"]) for row in owed] == [
        ("waiting", AWAITING),
        ("written", PENDING),
    ]


# -- the drop listener -----------------------------------------------------------


async def test_a_row_given_up_on_is_reported_with_its_row_and_reason(
    storage: SessionStorage, clock: _Clock
) -> None:
    told: list[tuple[dict[str, Any], str]] = []

    async def listener(row: dict[str, Any], reason: str) -> None:
        told.append((row, reason))

    outbox = DurableOutbox(storage, KIND, clock=clock, on_dropped=listener)
    await outbox.stage(_delivery(text="the results"))
    clock.advance(MAX_PENDING_AGE_S + 1)

    await outbox.failed("d1", "the runtime is draining")

    [(row, reason)] = told
    assert reason == DELIVERY_TIMEOUT_REASON
    assert (row["delivery_id"], row["dest_session_key"]) == ("d1", DEST)
    assert row["payload"] == {"text": "the results"}


async def test_a_delivery_dropped_on_purpose_is_not_reported(
    storage: SessionStorage, clock: _Clock
) -> None:
    told: list[str] = []

    async def listener(row: dict[str, Any], reason: str) -> None:
        told.append(reason)

    outbox = DurableOutbox(storage, KIND, clock=clock, on_dropped=listener)
    await outbox.expect(_delivery())

    await outbox.drop("d1", reason="parent_aborted")

    assert told == []


# -- no ordering -----------------------------------------------------------------


async def test_with_no_ordering_a_destinations_rows_do_not_wait_for_each_other(
    storage: SessionStorage, clock: _Clock
) -> None:
    """A client whose deliveries are independent of each other (one wake per
    spawn group) asks for no ordering: a second row is sent by its own
    sender while the first is still out."""
    outbox = DurableOutbox(storage, KIND, clock=clock, ordered_attempts=0)

    assert await outbox.stage(_delivery("first", text="1")) is True
    clock.advance(1)
    assert await outbox.stage(_delivery("second", text="2")) is True

    # Both are held by their senders; a failed one comes due on its own.
    await outbox.failed("first", "the runtime is draining")
    await outbox.failed("second", "the runtime is draining")
    clock.advance(10)
    assert {row["delivery_id"] for row in await outbox.due()} == {"first", "second"}
