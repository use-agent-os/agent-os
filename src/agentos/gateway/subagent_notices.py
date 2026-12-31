"""Held completion notices, as rows of the durable outbox.

A subagent that ends while the turn that spawned it still runs has its line
for the chat held until that turn ends (``subagent_announce``). The hold is
also written here, so a restart in between does not lose the line: a row of
kind :data:`SUBAGENT_NOTICE_KIND`, one per child run.

Nothing retries these rows, so none is ever ``pending``. A row is ``awaiting``
while its line is held; whoever sends the line claims the row first, and one
that must not go is ``dropped``. A line is therefore sent at most once: a crash
between the claim and the send loses it, it never repeats it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import structlog

from agentos.gateway.session_services import get_session_storage
from agentos.session_messaging.outbox import Delivery, DurableOutbox

log = structlog.get_logger(__name__)

SUBAGENT_NOTICE_KIND = "subagent_notice"
#: Most held lines one boot looks at.
_BOOT_LIMIT = 1000

#: A chat route: ``(channel, to, thread)``, the parent's ``last_*`` fields.
NoticeRoute = tuple[str | None, str | None, str | None]


@dataclass
class HeldNotice:
    payload: dict[str, Any]
    cancel_source: str | None
    #: The parent's conversation when the child ended: a reset meanwhile drops it.
    parent_session_id: str | None
    #: The chat route when the notice was held: on a session shared across
    #: channels, the chat that speaks last before the turn ends must not
    #: steal the line, so the watcher sends to this, not the parent's
    #: ``last_*`` fields as they stand then.
    route: NoticeRoute
    #: The spawning turn took the child's end in itself.
    heard: bool = False
    #: Its row was written: only then is it still there after a restart.
    recorded: bool = False
    #: When it was held (ms); only known for one read back from its row.
    held_at: int = 0

    @property
    def delivery(self) -> Delivery:
        parent = str(self.payload["parent_session_key"])
        parent_task_id = str(self.payload["parent_task_id"])
        return Delivery(
            delivery_id=(
                f"{SUBAGENT_NOTICE_KIND}:{parent}::{parent_task_id}::{self.payload.get('task_id')}"
            ),
            source_session_key=str(self.payload.get("child_session_key") or parent),
            source_task_id=parent_task_id,
            dest_session_key=parent,
            dest_session_id=self.parent_session_id,
            payload={
                "notice": self.payload,
                "cancel_source": self.cancel_source,
                "route": list(self.route),
                "heard": self.heard,
            },
        )


def _outbox(session_manager: Any) -> DurableOutbox | None:
    storage = get_session_storage(session_manager)
    if storage is None or not hasattr(storage, "put_turn_delivery"):
        return None
    return DurableOutbox(storage, SUBAGENT_NOTICE_KIND)


async def record_hold(notice: HeldNotice, *, session_manager: Any) -> None:
    """Write the hold down. Without a store, or a chat to tell, it stays in memory."""
    outbox = _outbox(session_manager)
    if outbox is None or not notice.route[0]:
        return
    try:
        await outbox.expect(notice.delivery)
        notice.recorded = True
    except Exception:  # noqa: BLE001 - the line is still held in memory
        log.warning("subagent_notices.record_failed", exc_info=True)


async def record_heard(notice: HeldNotice, *, session_manager: Any) -> None:
    """The spawning turn took in the end of a child whose line is already held."""
    notice.heard = True
    outbox = _outbox(session_manager)
    if outbox is None or not notice.route[0]:
        return
    try:
        await outbox.annotate(notice.delivery.delivery_id, notice.delivery.payload)
    except Exception:  # noqa: BLE001 - this process still knows it
        log.warning("subagent_notices.record_heard_failed", exc_info=True)


async def claim_line(notice: HeldNotice, *, session_manager: Any) -> bool:
    """Take the line for sending; ``False`` when it was sent or dropped before."""
    outbox = _outbox(session_manager)
    if outbox is None or not notice.route[0]:
        return True
    delivery = notice.delivery
    try:
        # Also when the hold is still being written: that write then finds this row.
        await outbox.expect(delivery)
        return await outbox.claim(delivery.delivery_id)
    except Exception:  # noqa: BLE001
        log.warning("subagent_notices.claim_failed", exc_info=True)
        # One that is written down is left to the next boot: sent now, it
        # would be sent again then.
        return not notice.recorded


async def drop_line(notice: HeldNotice, *, reason: str, session_manager: Any) -> None:
    """Record that the line must not go."""
    outbox = _outbox(session_manager)
    if outbox is None or not notice.route[0]:
        return
    try:
        await outbox.drop(notice.delivery, reason=reason)
    except Exception:  # noqa: BLE001 - the next boot decides again
        log.warning("subagent_notices.drop_failed", exc_info=True)


async def prune_lines(*, session_manager: Any) -> None:
    """Delete the rows of lines settled, or never settled, long ago."""
    outbox = _outbox(session_manager)
    if outbox is None:
        return
    try:
        await outbox.prune()
    except Exception:  # noqa: BLE001 - pruning is housekeeping
        log.warning("subagent_notices.prune_failed", exc_info=True)


async def lines_left_held(*, session_manager: Any, before_ms: int) -> list[HeldNotice]:
    """The lines a previous process still held, oldest first."""
    outbox = _outbox(session_manager)
    if outbox is None:
        return []
    found: list[HeldNotice] = []
    for row in await outbox.awaiting(_BOOT_LIMIT):
        held_at = int(row.get("created_at") or 0)
        stored = row.get("payload")
        stored = stored if isinstance(stored, dict) else {}
        payload, route = stored.get("notice"), stored.get("route")
        if held_at > before_ms or not isinstance(payload, dict):
            continue
        if not isinstance(route, list) or len(route) != 3:
            continue
        found.append(
            HeldNotice(
                payload=payload,
                cancel_source=stored.get("cancel_source"),
                parent_session_id=row.get("dest_session_id"),
                route=(route[0], route[1], route[2]),
                heard=stored.get("heard") is True,
                recorded=True,
                held_at=held_at,
            )
        )
    return found
