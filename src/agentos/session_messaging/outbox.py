"""Durable, exactly-once delivery of a turn's result to another session.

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
* a failed send keeps the row ``pending`` with a backoff and the
  :class:`OutboxWorker` retries it, giving up (``dropped``) once it is older
  than ``max_pending_age_s``; at startup the worker drains whatever a previous
  process left pending, and it prunes finished rows.

Rows belong to a ``kind`` (one per client), and an outbox instance only ever
touches its own kind. The outbox knows nothing about what a payload means or
how it is sent: the client passes a ``deliver`` callable to the worker.

This module has no client yet besides its tests; ``gateway/subagent_wakes.py``
(the outbox of subagent wakes this one generalises) is unchanged.
"""

from __future__ import annotations

import asyncio
import time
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
#: How long a freshly staged delivery is left to its first sender before the
#: worker may take it (only matters when the sending process died meanwhile:
#: in-process the in-flight set already keeps the worker off it).
CLAIM_LEASE_S = 5.0
#: A hand-off still without an outcome after this long is taken over by the worker.
IN_FLIGHT_STALE_S = 10 * 60
#: Finished and never-settled rows older than this are deleted.
RETENTION_S = 7 * 24 * 60 * 60
#: How often the worker prunes.
PRUNE_INTERVAL_S = 60 * 60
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
    ) -> tuple[bool, dict[str, Any]]: ...

    async def get_turn_delivery(self, delivery_id: str) -> dict[str, Any] | None: ...

    async def update_turn_delivery(
        self, delivery_id: str, *, expected_state: str | None = None, **fields: Any
    ) -> bool: ...

    async def list_due_turn_deliveries(
        self, kind: str, now_ms: int, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    async def list_turn_deliveries(
        self,
        kind: str,
        state: str,
        limit: int = 200,
        *,
        source_task_id: str | None = None,
        dest_session_key: str | None = None,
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
        claim_lease_s: float = CLAIM_LEASE_S,
        in_flight_stale_s: float = IN_FLIGHT_STALE_S,
        retention_s: float = RETENTION_S,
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
        self._claim_lease_ms = int(claim_lease_s * 1000)
        self._in_flight_stale_ms = int(in_flight_stale_s * 1000)
        self._retention_ms = int(retention_s * 1000)
        #: Deliveries a sender in this process is handing over right now: the
        #: attempt's token and when it began (ms).
        self._in_flight: dict[str, tuple[int, int]] = {}
        self._tokens = 0

    @property
    def kind(self) -> str:
        return self._kind

    def set_drop_listener(self, listener: DropListener | None) -> None:
        self._on_dropped = listener

    # ── in-flight bookkeeping ────────────────────────────────────────────────

    def _enter(self, delivery_id: str) -> None:
        self._tokens += 1
        self._in_flight[delivery_id] = (self._tokens, self._clock())

    def _token(self, delivery_id: str) -> int | None:
        entry = self._in_flight.get(delivery_id)
        return entry[0] if entry is not None else None

    def _leave(self, delivery_id: str, token: int | None) -> None:
        """End an attempt; a stale one taken over meanwhile leaves the new one be."""

        entry = self._in_flight.get(delivery_id)
        if entry is not None and (token is None or entry[0] == token):
            del self._in_flight[delivery_id]

    def begin(self, delivery_id: str) -> None:
        """Mark a delivery as being handed over by this process (the worker's retry)."""

        self._enter(delivery_id)

    def release(self, delivery_id: str) -> None:
        """Undo :meth:`begin` for a hand-off that never started."""

        self._leave(delivery_id, self._token(delivery_id))

    def reporter(self, delivery_id: str) -> Report:
        """A once-only callback recording the outcome of the current attempt.

        The outcome may arrive long after the hand-off returned (the sender
        waits for the destination's own turn to release); whichever call comes
        first counts, and it only ends the attempt it belongs to.
        """

        token = self._token(delivery_id)
        reported = False

        async def _report(error: BaseException | None) -> None:
            nonlocal reported
            if reported:
                return
            reported = True
            if error is None:
                await self.delivered(delivery_id, token=token)
            else:
                await self.failed(delivery_id, str(error) or type(error).__name__, token=token)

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
        twice), or pending (the worker owns the retry).
        """

        now = self._clock()
        lease = now + self._claim_lease_ms
        created, row = await self._put(delivery, state=PENDING, next_attempt_at=lease)
        if not created and row.get("state") == AWAITING:
            created = await self._storage.update_turn_delivery(
                delivery.delivery_id,
                expected_state=AWAITING,
                state=PENDING,
                payload=delivery.payload,
                attempts=0,
                next_attempt_at=lease,
                updated_at=now,
            )
        if created:
            self._enter(delivery.delivery_id)
        else:
            log.info(
                "turn_outbox.already_recorded",
                kind=self._kind,
                delivery_id=delivery.delivery_id,
                state=row.get("state"),
            )
        return created

    async def claim(self, delivery_id: str, *, payload: dict[str, Any] | None = None) -> bool:
        """Take an ``awaiting`` delivery for the waiter itself (``claimed``).

        ``True`` for exactly one caller, and never once the row was staged:
        whoever moves the row out of ``awaiting`` first owns the result.
        """

        fields: dict[str, Any] = {"state": CLAIMED, "updated_at": self._clock()}
        if payload is not None:
            fields["payload"] = payload
        if await self.get(delivery_id) is None:
            return False
        return await self._storage.update_turn_delivery(
            delivery_id, expected_state=AWAITING, **fields
        )

    async def drop(self, delivery: Delivery | str, *, reason: str) -> bool:
        """Record that this delivery must not happen; ``True`` when that took effect.

        An ``awaiting`` or ``pending`` row is dropped; a delivery never
        recorded is created ``dropped`` when the caller passes the whole
        :class:`Delivery`, so a result arriving later is not sent after all.
        """

        delivery_id = delivery if isinstance(delivery, str) else delivery.delivery_id
        row = await self.get(delivery_id)
        if row is None:
            if isinstance(delivery, str):
                return False
            created, _row = await self._put(delivery, state=DROPPED, reason=reason)
            return created
        state = row.get("state")
        if state not in (AWAITING, PENDING):
            return False
        dropped = await self._storage.update_turn_delivery(
            delivery_id,
            expected_state=state,
            state=DROPPED,
            reason=reason,
            updated_at=self._clock(),
        )
        if dropped:
            self._in_flight.pop(delivery_id, None)
        return dropped

    async def delivered(self, delivery_id: str, *, token: int | None = None) -> None:
        try:
            # A row dropped meanwhile stays dropped.
            await self._storage.update_turn_delivery(
                delivery_id,
                expected_state=PENDING,
                state=DELIVERED,
                updated_at=self._clock(),
            )
        finally:
            # Only once the row is written: until then the worker must not
            # take it for a retry. Should the write fail, the retry repeats
            # the send under the same idempotency key.
            self._leave(delivery_id, token)

    async def failed(self, delivery_id: str, error: str, *, token: int | None = None) -> None:
        """Schedule a retry with backoff, or drop the delivery once it is too old."""

        try:
            await self._record_failure(delivery_id, error)
        finally:
            self._leave(delivery_id, token)

    async def _record_failure(self, delivery_id: str, error: str) -> None:
        row = await self.get(delivery_id)
        if row is None or row.get("state") != PENDING:
            return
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
            expected_state=PENDING,
            attempts=attempts,
            next_attempt_at=now + int(delay_s * 1000),
            last_error=error[:500],
            updated_at=now,
        )

    def _too_old(self, row: dict[str, Any], now: int) -> bool:
        return now - int(row.get("created_at") or now) >= self._max_pending_age_ms

    async def _give_up(self, row: dict[str, Any], *, attempts: int, error: str | None) -> None:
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
        dropped = await self._storage.update_turn_delivery(
            delivery_id, expected_state=PENDING, **fields
        )
        if dropped and self._on_dropped is not None:
            try:
                await self._on_dropped(row, DELIVERY_TIMEOUT_REASON)
            except Exception:  # noqa: BLE001 - a listener never blocks the outbox
                log.warning("turn_outbox.drop_listener_failed", kind=self._kind, exc_info=True)

    async def expire(self, row: dict[str, Any]) -> bool:
        """Drop *row* when it is past the age limit; ``True`` if it was."""

        if not self._too_old(row, self._clock()):
            return False
        self._in_flight.pop(row["delivery_id"], None)
        await self._give_up(
            row,
            attempts=int(row.get("attempts") or 0),
            error=row.get("last_error") or "not delivered in time",
        )
        return True

    async def due(self, limit: int = 50) -> list[dict[str, Any]]:
        """Pending rows to hand off now: due, and not being delivered right now.

        A hand-off in flight for longer than the stale limit no longer keeps
        the worker off its row.
        """

        now = self._clock()
        rows = await self._storage.list_due_turn_deliveries(self._kind, now, limit=limit)
        due: list[dict[str, Any]] = []
        for row in rows:
            entry = self._in_flight.get(row["delivery_id"])
            if entry is not None and now - entry[1] < self._in_flight_stale_ms:
                continue
            if entry is not None:
                log.warning(
                    "turn_outbox.in_flight_stale",
                    kind=self._kind,
                    delivery_id=row["delivery_id"],
                )
            due.append(row)
        return due

    async def prune(self) -> int:
        """Delete finished and never-settled rows past the retention time."""

        removed = await self._storage.prune_turn_deliveries(
            self._kind, self._clock() - self._retention_ms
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
        """Hand every due row off once; return how many were handed off."""

        handed_off = 0
        for row in await self._outbox.due():
            if self._stopping.is_set():
                break
            if not await self._outbox.still_pending(row):
                continue  # dropped or delivered since the pass began
            if await self._outbox.expire(row):
                continue
            delivery_id = row["delivery_id"]
            self._outbox.begin(delivery_id)
            report = self._outbox.reporter(delivery_id)
            try:
                await self._deliver(row, report)
            except Exception as exc:  # noqa: BLE001 - recorded, retried with backoff
                await report(exc)
                continue
            except BaseException:
                self._outbox.release(delivery_id)
                raise
            handed_off += 1
        return handed_off

    async def _prune(self) -> None:
        try:
            await self._outbox.prune()
        except Exception:  # noqa: BLE001 - pruning is housekeeping
            log.warning("turn_outbox.prune_failed", kind=self._outbox.kind, exc_info=True)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_prune = loop.time()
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
