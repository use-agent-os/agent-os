"""Durable delivery of a turn's result to another session, once.

A turn on one session can owe another session something: a peer its reply, a
parent its children's results. Handing that over with a bare
``TaskRuntime.send`` is best-effort -- a restart between the result and the
send loses it, a retry after a lost acknowledgement repeats it, and a runtime
that is draining refuses it. :class:`DurableOutbox` is the one place that
solves this, for every client:

* a delivery is a row of ``turn_deliveries``, keyed by ``delivery_id``, which
  is also its idempotency key: recording the same delivery twice changes
  nothing;
* a client that knows a result is coming records it first (``awaiting``), so a
  crash before the result exists leaves a row the next boot can settle;
* the result is written to the row (``pending``) *before* it is sent, and the
  row turns ``delivered`` only once the destination accepted it;
* a waiter that takes the result itself moves the row to ``claimed``. Every
  transition names the state it leaves, so of two parties racing for one row
  exactly one wins;
* sending a pending row is itself a transition in the table: whoever sends
  first *takes* the row (one conditional ``UPDATE`` that moves
  ``next_attempt_at`` to when its hold lapses), so two workers, or two outbox
  instances of one kind, never send the same row at the same time. An outcome
  reported for an attempt that was since taken over changes nothing;
* a failed send keeps the row ``pending`` with a backoff and the
  :class:`OutboxWorker` retries it, giving up (``dropped``) once the result has
  been waiting longer than ``max_pending_age_s`` (counted from when the result
  was written, not from when it was first expected); at startup the worker
  takes back whatever a previous process left held or pending, and it prunes
  finished rows.

A send can still repeat: the process may die after the destination accepted
the message and before the row says so. The destination sees the same
``delivery_id`` both times and is expected to ignore the second.

Rows belong to a ``kind`` (one per client), and an outbox instance only ever
touches its own kind. The outbox knows nothing about what a payload means or
how it is sent: the client passes a ``deliver`` callable to the worker.

A row that was dropped is final, with two exceptions a client asks for by
the reason the row was dropped for: :meth:`DurableOutbox.reopen` puts it back
to ``awaiting`` (a delivery that was only held back), and
:meth:`DurableOutbox.redrop` gives it another reason (the hold became final).

Its first client is :mod:`agentos.session_messaging.replies` (kind
``peer_reply``). The second is ``gateway/subagent_wakes.py`` (kind
``subagent_wake``), the outbox of subagent wakes this one generalises: its
``SubagentWakeOutbox`` keeps the names the announce flow uses and makes every
transition here. The two name some steps differently:

==============================  =============================================
``SubagentWakeOutbox``          ``DurableOutbox``
==============================  =============================================
``await_group``                 ``expect``
``claim`` (write the wake and   ``stage`` (``claim`` here is something else:
send it now)                    the waiter takes the result itself)
``begin`` / ``release``         ``take`` / ``release`` (the wakes keep theirs
                                in memory, see there)
``reporter``                    ``reporter``
``delivered`` / ``failed``      ``delivered`` / ``failed``
``drop``                        ``drop`` (with the whole :class:`Delivery`)
``dropped(reason)``             ``dropped(reason=...)``
``redrop`` / ``reopen``         ``redrop`` / ``reopen``
``owed(parent)``                ``owed(dest_session_key)``
``awaiting`` / ``row``          ``awaiting`` / ``get``
``due`` / ``expire`` / ``prune``  the same names
drop listener ``(parent,        drop listener ``(row, reason)``
task, reason)``
==============================  =============================================

One difference is a setting: this outbox sends one destination's rows in the
order they were recorded, and wakes of different spawn groups do not wait for
each other. A client with independent deliveries passes ``ordered_attempts=0``.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import structlog

log = structlog.get_logger(__name__)

AWAITING = "awaiting"
CLAIMED = "claimed"
PENDING = "pending"
DELIVERED = "delivered"
DROPPED = "dropped"

#: Seconds between attempts: 1st retry, 2nd, 3rd, then every last value.
BACKOFF_S: tuple[float, ...] = (1.0, 5.0, 30.0, 60.0)
#: A delivery still not accepted this long after it was first written is dropped.
MAX_PENDING_AGE_S = 30 * 60
#: How long one attempt at sending holds its row. An attempt still without an
#: outcome after this long is taken over by the worker.
ATTEMPT_LEASE_S = 10 * 60
#: A destination's rows go out in the order they were recorded, as long as
#: the row at the head keeps its chance: it holds the later ones back for
#: its first few attempts only, and while a sender holds it without an
#: outcome only this long. Past that the order is best effort.
ORDERED_ATTEMPTS = 3
ORDER_HOLD_S = 60
#: Names this process as the holder of the rows it is sending, so the process
#: that replaces it can tell its own holds from a dead one's.
PROCESS_OWNER = uuid.uuid4().hex
#: Finished and never-settled rows older than this are deleted.
RETENTION_S = 7 * 24 * 60 * 60
#: How often the worker prunes.
PRUNE_INTERVAL_S = 60 * 60
#: Most pages of due rows one worker pass reads (each page moves at least one row).
_MAX_ROUNDS_PER_PASS = 200
#: Why a row the worker gave up on was dropped.
DELIVERY_TIMEOUT_REASON = "delivery_timeout"

#: Records one delivery's outcome: ``None`` once the destination accepted it,
#: the error otherwise.
Report = Callable[[BaseException | None], Awaitable[None]]
#: Told when a pending delivery is given up on: the row and the reason.
DropListener = Callable[[dict[str, Any], str], Awaitable[None]]
#: Hands one pending row off for delivery and reports the outcome through the
#: callback (maybe after it returned); raises when the hand-off itself failed.
Deliver = Callable[[dict[str, Any], Report], Awaitable[None]]


class OutboxStorage(Protocol):
    """What the outbox needs of session storage (``turn_deliveries`` rows)."""

    async def put_turn_delivery(
        self,
        *,
        delivery_id: str,
        kind: str,
        source_session_key: str,
        source_task_id: str | None,
        dest_session_key: str,
        dest_session_id: str | None,
        dest_task_id: str | None,
        state: str,
        payload: dict[str, Any],
        now_ms: int,
        next_attempt_at: int | None = None,
        reason: str | None = None,
        lease_owner: str | None = None,
        staged_at: int | None = None,
    ) -> tuple[bool, dict[str, Any]]: ...

    async def get_turn_delivery(self, delivery_id: str) -> dict[str, Any] | None: ...

    async def update_turn_delivery(
        self,
        delivery_id: str,
        *,
        kind: str | None = None,
        expected_state: str | tuple[str, ...] | None = None,
        expected_next_attempt_at: int | None = None,
        expected_reason: str | None = None,
        **fields: Any,
    ) -> bool: ...

    async def release_turn_delivery_leases(self, kind: str, owner: str, now_ms: int) -> int: ...

    async def list_due_turn_deliveries(
        self,
        kind: str,
        now_ms: int,
        limit: int = 50,
        *,
        ordered_attempts: int = ...,
        order_hold_ms: int = ...,
    ) -> list[dict[str, Any]]: ...

    async def list_turn_deliveries(
        self,
        kind: str,
        state: str,
        limit: int = 200,
        *,
        source_task_id: str | None = None,
        dest_session_key: str | None = None,
        reason: str | None = None,
    ) -> list[dict[str, Any]]: ...

    async def prune_turn_deliveries(self, kind: str, before_ms: int) -> int: ...


@dataclass(frozen=True, slots=True)
class Delivery:
    """Who owes what to whom. ``delivery_id`` is the idempotency key."""

    delivery_id: str
    source_session_key: str
    dest_session_key: str
    source_task_id: str | None = None
    dest_session_id: str | None = None
    dest_task_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


def _now_ms() -> int:
    return int(time.time() * 1000)


class DurableOutbox:
    """State transitions of one client's ``turn_deliveries`` rows."""

    def __init__(
        self,
        storage: OutboxStorage,
        kind: str,
        *,
        clock: Callable[[], int] = _now_ms,
        on_dropped: DropListener | None = None,
        backoff_s: tuple[float, ...] = BACKOFF_S,
        max_pending_age_s: float = MAX_PENDING_AGE_S,
        attempt_lease_s: float = ATTEMPT_LEASE_S,
        retention_s: float = RETENTION_S,
        owner: str = PROCESS_OWNER,
        ordered_attempts: int = ORDERED_ATTEMPTS,
        order_hold_s: float = ORDER_HOLD_S,
    ) -> None:
        if not kind:
            raise ValueError("an outbox needs a kind")
        if not backoff_s:
            raise ValueError("backoff_s must not be empty")
        self._storage = storage
        self._kind = kind
        self._clock = clock
        self._on_dropped = on_dropped
        self._backoff_s = backoff_s
        self._max_pending_age_ms = int(max_pending_age_s * 1000)
        self._attempt_lease_ms = max(1, int(attempt_lease_s * 1000))
        self._retention_ms = int(retention_s * 1000)
        self._owner = owner
        self._ordered_attempts = ordered_attempts
        self._order_hold_ms = int(order_hold_s * 1000)
        #: The attempt this instance last began on a delivery: the value it
        #: wrote to ``next_attempt_at`` when it took the row. The table decides
        #: who holds a row; this only lets an outcome name its attempt.
        self._attempts: dict[str, int] = {}

    @property
    def kind(self) -> str:
        return self._kind

    def set_drop_listener(self, listener: DropListener | None) -> None:
        self._on_dropped = listener

    # ── attempts ─────────────────────────────────────────────────────────────

    def _hold_until(self, row: dict[str, Any] | None, now: int) -> int:
        """When a hold taken now lapses; never the value the row already has.

        Taking a row is conditional on ``next_attempt_at`` still being what the
        taker read, so the new value must differ from it.
        """

        until = now + self._attempt_lease_ms
        if row is not None and until <= int(row.get("next_attempt_at") or 0):
            until = int(row["next_attempt_at"]) + 1
        return until

    async def take(self, row: dict[str, Any]) -> bool:
        """Take the pending *row* (from :meth:`due`) for one attempt at sending.

        ``True`` for exactly one taker: the row must still be pending and not
        taken, rescheduled or settled since it was read.
        """

        delivery_id = row["delivery_id"]
        now = self._clock()
        until = self._hold_until(row, now)
        taken = await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            expected_next_attempt_at=int(row.get("next_attempt_at") or 0),
            next_attempt_at=until,
            lease_owner=self._owner,
            updated_at=now,
        )
        if taken:
            self._attempts[delivery_id] = until
        return taken

    async def release(self, delivery_id: str) -> None:
        """Give back a row taken for an attempt that never started: due again now."""

        attempt = self._attempts.pop(delivery_id, None)
        if attempt is None:
            return
        now = self._clock()
        await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            expected_next_attempt_at=attempt,
            next_attempt_at=min(now, attempt - 1),
            lease_owner=None,
            updated_at=now,
        )

    async def recover(self) -> int:
        """Take back rows a previous process was still holding; how many.

        Every hold not this process's own is treated as a dead process's. That
        is only true while one gateway process uses the database, which the
        gateway's pid lock guarantees; two live processes on one database
        would each take the other's rows back and send them twice.
        """

        released = await self._storage.release_turn_delivery_leases(
            self._kind, self._owner, self._clock()
        )
        if released:
            log.info("turn_outbox.recovered_held_rows", kind=self._kind, rows=released)
        return released

    def reporter(self, delivery_id: str) -> Report:
        """A once-only callback recording the outcome of the current attempt.

        The outcome may arrive long after the hand-off returned (the sender
        waits for the destination's own turn to release); whichever call comes
        first counts. A failure reported for an attempt that was taken over
        since leaves the newer attempt alone.
        """

        attempt = self._attempts.get(delivery_id)
        reported = False

        async def _report(error: BaseException | None) -> None:
            nonlocal reported
            if reported:
                return
            reported = True
            if error is None:
                await self.delivered(delivery_id, attempt=attempt)
            else:
                await self.failed(delivery_id, str(error) or type(error).__name__, attempt=attempt)

        return _report

    # ── reading ──────────────────────────────────────────────────────────────

    async def get(self, delivery_id: str) -> dict[str, Any] | None:
        row = await self._storage.get_turn_delivery(delivery_id)
        if row is None or row.get("kind") != self._kind:
            return None
        return row

    async def awaiting(
        self,
        limit: int = 200,
        *,
        source_task_id: str | None = None,
        dest_session_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """Deliveries whose result does not exist yet, oldest first."""

        return list(
            await self._storage.list_turn_deliveries(
                self._kind,
                AWAITING,
                limit,
                source_task_id=source_task_id,
                dest_session_key=dest_session_key,
            )
        )

    async def owed(self, dest_session_key: str, limit: int = 200) -> list[dict[str, Any]]:
        """What *dest_session_key* is still to receive: its awaiting, then its pending rows."""

        rows: list[dict[str, Any]] = []
        for state in (AWAITING, PENDING):
            rows.extend(
                await self._storage.list_turn_deliveries(
                    self._kind, state, limit, dest_session_key=dest_session_key
                )
            )
        return rows

    async def dropped(
        self, *, reason: str, dest_session_key: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Rows dropped for *reason*, oldest first; any destination's when none is named."""

        return list(
            await self._storage.list_turn_deliveries(
                self._kind, DROPPED, limit, dest_session_key=dest_session_key, reason=reason
            )
        )

    async def still_pending(self, row: dict[str, Any]) -> bool:
        """Whether *row* (from :meth:`due`) is still waiting to be delivered."""

        current = await self.get(row["delivery_id"])
        return current is not None and current.get("state") == PENDING

    # ── transitions ──────────────────────────────────────────────────────────

    async def expect(self, delivery: Delivery) -> bool:
        """Record that a result is owed before it exists (``awaiting``).

        ``False`` when the delivery was recorded before, in any state.
        """

        created, _row = await self._put(delivery, state=AWAITING)
        return created

    async def stage(self, delivery: Delivery) -> bool:
        """Write the result to the row; ``True`` when this caller should send it now.

        An ``awaiting`` row takes the payload and turns ``pending``; a delivery
        never recorded is created ``pending``. ``False`` when the row already
        left ``awaiting``: claimed, delivered or dropped (do not deliver
        twice), or pending (the worker owns the retry). ``False`` too when the
        destination still has an older row to take first: the result is
        written and due, not held, and the worker sends it in its turn.
        """

        now = self._clock()
        behind = await self._behind_an_older_row(delivery, now)
        until = now if behind else self._hold_until(None, now)
        holder = None if behind else self._owner
        created, row = await self._put(
            delivery,
            state=PENDING,
            next_attempt_at=until,
            lease_owner=holder,
            staged_at=now,
        )
        if not created and row.get("state") == AWAITING:
            created = await self._storage.update_turn_delivery(
                delivery.delivery_id,
                kind=self._kind,
                expected_state=AWAITING,
                state=PENDING,
                payload=delivery.payload,
                attempts=0,
                next_attempt_at=until,
                lease_owner=holder,
                staged_at=now,
                updated_at=now,
            )
        if created and behind:
            log.info(
                "turn_outbox.staged_behind_older",
                kind=self._kind,
                delivery_id=delivery.delivery_id,
                dest_session_key=delivery.dest_session_key,
            )
            return False
        if created:
            self._attempts[delivery.delivery_id] = until
        else:
            log.info(
                "turn_outbox.already_recorded",
                kind=self._kind,
                delivery_id=delivery.delivery_id,
                state=row.get("state"),
            )
        return created

    def _keeps_its_place(self, row: dict[str, Any], now: int) -> bool:
        """Whether the pending *row* still holds its destination's later rows back.

        The rule of ``list_due_turn_deliveries``, for a row being staged.
        """

        if int(row.get("attempts") or 0) >= self._ordered_attempts:
            return False
        held_too_long = (
            row.get("lease_owner") is not None
            and int(row.get("updated_at") or 0) <= now - self._order_hold_ms
        )
        return not held_too_long

    async def _behind_an_older_row(self, delivery: Delivery, now: int) -> bool:
        recorded = await self._storage.get_turn_delivery(delivery.delivery_id)
        mine = (
            int(recorded.get("created_at") or 0)
            if recorded is not None and recorded.get("kind") == self._kind
            else None
        )
        pending = await self._storage.list_turn_deliveries(
            self._kind, PENDING, dest_session_key=delivery.dest_session_key
        )
        for row in pending:
            if row.get("delivery_id") == delivery.delivery_id:
                continue
            if mine is not None and int(row.get("created_at") or 0) >= mine:
                continue
            if self._keeps_its_place(row, now):
                return True
        return False

    async def annotate(self, delivery_id: str, payload: dict[str, Any]) -> bool:
        """Replace the payload of a delivery still ``awaiting`` its result.

        For what a client learns between recording a delivery and its result
        (the task it waits on, a result only a waiter may take). ``False``
        once the row left ``awaiting``.
        """

        return await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=AWAITING,
            payload=payload,
            updated_at=self._clock(),
        )

    async def claim(self, delivery_id: str, *, payload: dict[str, Any] | None = None) -> bool:
        """Take an ``awaiting`` delivery for the waiter itself (``claimed``).

        ``True`` for exactly one caller, and never once the row was staged:
        whoever moves the row out of ``awaiting`` first owns the result.
        """

        fields: dict[str, Any] = {"state": CLAIMED, "updated_at": self._clock()}
        if payload is not None:
            fields["payload"] = payload
        return await self._storage.update_turn_delivery(
            delivery_id, kind=self._kind, expected_state=AWAITING, **fields
        )

    async def drop(self, delivery: Delivery | str, *, reason: str) -> bool:
        """Record that this delivery must not happen; ``True`` when that took effect.

        An ``awaiting`` or ``pending`` row is dropped, in one step whichever of
        the two it is in by then; a delivery never recorded is created
        ``dropped`` when the caller passes the whole :class:`Delivery`, so a
        result arriving later is not sent after all. ``False`` means the
        delivery was already claimed, delivered or dropped (or, for a bare id,
        never recorded).
        """

        if isinstance(delivery, str):
            delivery_id = delivery
        else:
            delivery_id = delivery.delivery_id
            created, _row = await self._put(delivery, state=DROPPED, reason=reason)
            if created:
                return True
        dropped = await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=(AWAITING, PENDING),
            state=DROPPED,
            reason=reason,
            lease_owner=None,
            updated_at=self._clock(),
        )
        if dropped:
            self._attempts.pop(delivery_id, None)
        return dropped

    async def redrop(self, delivery_id: str, *, reason: str, new_reason: str) -> bool:
        """Give a delivery dropped for *reason* the reason *new_reason* instead.

        It stays dropped. A delivery that was only held back becomes final
        this way: :meth:`reopen` no longer matches it. ``False`` when the row
        is not dropped for *reason* (any more).
        """

        return await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=DROPPED,
            expected_reason=reason,
            reason=new_reason,
            updated_at=self._clock(),
        )

    async def reopen(self, delivery_id: str, *, reason: str) -> bool:
        """Put a delivery dropped for *reason* back to ``awaiting``.

        For a delivery that was only held back: it is owed again, and its
        result is staged like any other. A row dropped for another reason, or
        no longer dropped, is left as it is (``False``). One conditional
        update, so of two callers one reopens it.
        """

        return await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=DROPPED,
            expected_reason=reason,
            state=AWAITING,
            reason=None,
            lease_owner=None,
            updated_at=self._clock(),
        )

    async def hasten(self, delivery_id: str) -> bool:
        """Make a delivery that waits for its next try due now; whether it was one.

        For when what the last try failed on is gone. One that is being sent, or that
        somebody took since it was read, is left alone, or it would be sent twice.
        """

        row = await self.get(delivery_id)
        if row is None or row.get("state") != PENDING or row.get("lease_owner") is not None:
            return False
        now, due = self._clock(), int(row.get("next_attempt_at") or 0)
        if due <= now:
            return False
        return await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            expected_next_attempt_at=due,
            next_attempt_at=now,
            updated_at=now,
        )

    async def delivered(self, delivery_id: str, *, attempt: int | None = None) -> None:
        # A row dropped meanwhile stays dropped. Whichever attempt the
        # destination accepted, the delivery is done.
        await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            state=DELIVERED,
            lease_owner=None,
            updated_at=self._clock(),
        )
        self._forget(delivery_id, attempt)

    async def failed(self, delivery_id: str, error: str, *, attempt: int | None = None) -> None:
        """Schedule a retry with backoff, or drop the delivery once it is too old.

        With *attempt*, only while that attempt still holds the row.
        """

        try:
            await self._record_failure(delivery_id, error, attempt)
        finally:
            self._forget(delivery_id, attempt)

    def _forget(self, delivery_id: str, attempt: int | None) -> None:
        if attempt is None or self._attempts.get(delivery_id) == attempt:
            self._attempts.pop(delivery_id, None)

    async def _record_failure(self, delivery_id: str, error: str, attempt: int | None) -> None:
        row = await self.get(delivery_id)
        if row is None or row.get("state") != PENDING:
            return
        if attempt is not None and int(row.get("next_attempt_at") or 0) != attempt:
            return  # taken over since: the newer attempt decides
        now = self._clock()
        attempts = int(row.get("attempts") or 0) + 1
        if self._too_old(row, now):
            await self._give_up(row, attempts=attempts, error=error)
            return
        delay_s = self._backoff_s[min(attempts - 1, len(self._backoff_s) - 1)]
        log.warning(
            "turn_outbox.delivery_failed",
            kind=self._kind,
            delivery_id=delivery_id,
            attempts=attempts,
            retry_in_s=delay_s,
            error=error,
        )
        await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            expected_next_attempt_at=int(row.get("next_attempt_at") or 0),
            attempts=attempts,
            next_attempt_at=now + int(delay_s * 1000),
            lease_owner=None,
            last_error=error[:500],
            updated_at=now,
        )

    def _too_old(self, row: dict[str, Any], now: int) -> bool:
        # From when the result was written: a delivery may be expected long
        # before its result exists, and that wait is not the destination's.
        since = row.get("staged_at") or row.get("created_at") or now
        return now - int(since) >= self._max_pending_age_ms

    async def _give_up(self, row: dict[str, Any], *, attempts: int, error: str | None) -> bool:
        delivery_id = row["delivery_id"]
        log.warning(
            "turn_outbox.dropped_after_retries",
            kind=self._kind,
            delivery_id=delivery_id,
            attempts=attempts,
            error=error,
        )
        fields: dict[str, Any] = {
            "state": DROPPED,
            "attempts": attempts,
            "reason": DELIVERY_TIMEOUT_REASON,
            "updated_at": self._clock(),
        }
        if error:
            fields["last_error"] = error[:500]
        # Only as the row was read: a sender that took it since then decides.
        dropped = await self._storage.update_turn_delivery(
            delivery_id,
            kind=self._kind,
            expected_state=PENDING,
            expected_next_attempt_at=int(row.get("next_attempt_at") or 0),
            lease_owner=None,
            **fields,
        )
        if dropped and self._on_dropped is not None:
            try:
                await self._on_dropped(row, DELIVERY_TIMEOUT_REASON)
            except Exception:  # noqa: BLE001 - a listener never blocks the outbox
                log.warning("turn_outbox.drop_listener_failed", kind=self._kind, exc_info=True)
        return dropped

    async def expire(self, row: dict[str, Any]) -> bool:
        """Drop *row* (from :meth:`due`) when it is past the age limit; ``True`` if it was.

        A row another sender took since it was read is left to that sender.
        """

        if not self._too_old(row, self._clock()):
            return False
        dropped = await self._give_up(
            row,
            attempts=int(row.get("attempts") or 0),
            error=row.get("last_error") or "not delivered in time",
        )
        if dropped:
            self._attempts.pop(row["delivery_id"], None)
        return dropped

    async def due(self, limit: int = 50) -> list[dict[str, Any]]:
        """Pending rows that may be sent now, oldest first.

        A row someone is sending is not due until that hold lapses, so the
        rows held never crowd the ones that can be sent out of the page. A
        destination's rows come due one at a time, in the order they were
        recorded: a later row waits for the earlier one to be settled, for as
        long as the earlier one keeps its place (:data:`ORDERED_ATTEMPTS`,
        :data:`ORDER_HOLD_S`).
        :meth:`take` one before sending it.
        """

        return list(
            await self._storage.list_due_turn_deliveries(
                self._kind,
                self._clock(),
                limit=limit,
                ordered_attempts=self._ordered_attempts,
                order_hold_ms=self._order_hold_ms,
            )
        )

    async def prune(self, *, retention_s: float | None = None) -> int:
        """Delete finished and never-settled rows past the retention time.

        The outbox's own, or *retention_s* for this one pass.
        """

        retention_ms = self._retention_ms if retention_s is None else int(retention_s * 1000)
        removed = await self._storage.prune_turn_deliveries(
            self._kind, self._clock() - retention_ms
        )
        if removed:
            log.info("turn_outbox.pruned", kind=self._kind, rows=removed)
        return removed

    async def _put(
        self,
        delivery: Delivery,
        *,
        state: str,
        next_attempt_at: int | None = None,
        reason: str | None = None,
        lease_owner: str | None = None,
        staged_at: int | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        created, row = await self._storage.put_turn_delivery(
            delivery_id=delivery.delivery_id,
            kind=self._kind,
            source_session_key=delivery.source_session_key,
            source_task_id=delivery.source_task_id,
            dest_session_key=delivery.dest_session_key,
            dest_session_id=delivery.dest_session_id,
            dest_task_id=delivery.dest_task_id,
            state=state,
            payload=delivery.payload,
            now_ms=self._clock(),
            next_attempt_at=next_attempt_at,
            reason=reason,
            lease_owner=lease_owner,
            staged_at=staged_at,
        )
        if row.get("kind") != self._kind:
            # The id belongs to another client's delivery: never touch it.
            raise ValueError(
                f"delivery {delivery.delivery_id!r} is recorded for kind {row.get('kind')!r}"
            )
        return created, row


class OutboxWorker:
    """Retries pending deliveries; drains the leftovers of a previous process first."""

    def __init__(
        self,
        outbox: DurableOutbox,
        deliver: Deliver,
        *,
        interval_s: float = 1.0,
        prune_interval_s: float = PRUNE_INTERVAL_S,
    ) -> None:
        self._outbox = outbox
        self._deliver = deliver
        self._interval_s = interval_s
        self._prune_interval_s = prune_interval_s
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def start(self) -> asyncio.Task[None]:
        if self._task is None or self._task.done():
            self._stopping.clear()
            self._task = asyncio.create_task(
                self._run(), name=f"turn-outbox-worker:{self._outbox.kind}"
            )
        return self._task

    async def stop(self) -> None:
        self._stopping.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def run_once(self) -> int:
        """Hand every due row off once; return how many were handed off.

        A destination's rows come due one at a time, so the pass reads the due
        rows again for as long as it settled or handed off any: a backlog for
        one destination goes out in one pass, in order, unless a row fails or
        its outcome is still out.
        """

        handed_off = 0
        for _ in range(_MAX_ROUNDS_PER_PASS):
            sent, moved = await self._round()
            handed_off += sent
            if not moved or self._stopping.is_set():
                break
        return handed_off

    async def _round(self) -> tuple[int, bool]:
        """One page of due rows: how many were handed off, and whether any row moved."""

        handed_off = 0
        moved = False
        for row in await self._outbox.due():
            if self._stopping.is_set():
                break
            if await self._outbox.expire(row):
                moved = True
                continue
            if not await self._outbox.take(row):
                continue  # settled, or taken by another sender, since the pass began
            delivery_id = row["delivery_id"]
            report = self._outbox.reporter(delivery_id)
            try:
                await self._deliver(row, report)
            except Exception as exc:  # noqa: BLE001 - recorded, retried with backoff
                await report(exc)
                continue
            except BaseException:
                await self._outbox.release(delivery_id)
                raise
            handed_off += 1
            moved = True
        return handed_off, moved

    async def _prune(self) -> None:
        try:
            await self._outbox.prune()
        except Exception:  # noqa: BLE001 - pruning is housekeeping
            log.warning("turn_outbox.prune_failed", kind=self._outbox.kind, exc_info=True)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_prune = loop.time()
        try:
            await self._outbox.recover()
        except Exception:  # noqa: BLE001 - held rows come due when their hold lapses
            log.warning("turn_outbox.recover_failed", kind=self._outbox.kind, exc_info=True)
        while not self._stopping.is_set():
            if loop.time() >= next_prune:
                next_prune = loop.time() + self._prune_interval_s
                await self._prune()
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the worker must keep running
                log.warning("turn_outbox.worker_pass_failed", kind=self._outbox.kind, exc_info=True)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval_s)
            except TimeoutError:
                continue
