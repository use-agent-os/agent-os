"""Messages between sessions that a restart found still queued are queued again.

A message one session sends another becomes a queued turn on the target
(``agentos.session_messaging.service``). When the gateway stops before that
turn starts, its ledger row ends ``abandoned`` like every unfinished task, but
nothing of it ran: the row still holds the text (``PEER_MESSAGE_TEXT_KEY``),
the envelope (``input_provenance``) and the route it was queued with. On the
next boot :func:`requeue_unstarted` queues such a message again, with the
same envelope, so the turn that answers it is the turn the sender asked for
and its reply settles the delivery the sender is still owed.

A message whose turn had started is left alone: running it again could repeat
what it already did. Its sender is told how it ended
(``ReplyRouter.reconcile``).

Run once per message: the old row is marked with the task that replaced it
(``REQUEUED_AS_KEY``), and a session that already holds another task with the
envelope's key is not given a second one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

import structlog

from agentos.gateway.task_runtime import (
    PEER_MESSAGE_TEXT_KEY,
    SHUTDOWN_INTERRUPTED_REASON,
    TaskRuntimeNotAdmittingError,
)
from agentos.gateway.turn_recovery_route import envelope_from_task
from agentos.session.models import AgentTaskStatus
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging.policy import lifecycle_denial
from agentos.session_messaging.replies import delivery_id_of

log = structlog.get_logger(__name__)

#: ``terminal_reason`` of a task the gateway stopped under.
STOPPED_UNDER_REASONS: Final = (SHUTDOWN_INTERRUPTED_REASON, "process_restart", "shutdown_timeout")
#: A message queued longer ago than this is not queued again.
MAX_AGE_MS: Final = 24 * 60 * 60 * 1000
#: Ledger ``details`` key of an abandoned message: the task that replaced it.
REQUEUED_AS_KEY: Final = "requeued_as"
#: Route metadata key of the replacing turn: ``{"origin_task_id": ...}``.
REQUEUE_KEY: Final = "peer_requeue"
_SCAN_LIMIT = 500
_SESSION_TASKS_WINDOW = 200


def _details(record: Any) -> dict[str, Any]:
    details = getattr(record, "details", None)
    return details if isinstance(details, dict) else {}


def _status(record: Any) -> str:
    status = getattr(record, "status", None)
    return str(getattr(status, "value", status) or "")


def unstarted_peer_message(record: Any) -> peer_envelope.PeerEnvelope | None:
    """The envelope of *record* when it is a peer message a restart found unstarted."""
    if _status(record) != AgentTaskStatus.ABANDONED.value:
        return None
    if getattr(record, "started_at", None):
        return None
    if getattr(record, "terminal_reason", None) not in STOPPED_UNDER_REASONS:
        return None
    details = _details(record)
    if details.get(REQUEUED_AS_KEY):
        return None
    text = details.get(PEER_MESSAGE_TEXT_KEY)
    if not isinstance(text, str) or not text:
        return None
    return peer_envelope.from_provenance(details.get("input_provenance"))


def is_peer_task(record: Any) -> bool:
    """Whether another session's message started (or was to start) the task *record*."""
    return peer_envelope.from_provenance(_details(record).get("input_provenance")) is not None


@dataclass(slots=True)
class Requeue:
    """What one boot did with the messages it found."""

    #: Old task id -> the task that replaced it.
    requeued: dict[str, str] = field(default_factory=dict)
    #: Deliveries whose request waits for a person's turn to be resumed first.
    held: set[str] = field(default_factory=set)
    #: The waits behind ``held`` (awaited by tests and at shutdown).
    waiting: list[Awaitable[None]] = field(default_factory=list)


async def requeue_unstarted(
    *,
    storage: Any,
    runtime: Any,
    sessions: Any,
    now_ms: int,
    queued: Callable[[str, str], Awaitable[None]] | None = None,
    gave_up: Callable[[str], Awaitable[None]] | None = None,
    turn_recovery: Any = None,
    spawn: Callable[[Awaitable[None]], Any] | None = None,
) -> Requeue:
    """Queue again every peer message the last process left unstarted. Never raises.

    *queued(delivery_id, task_id)* tells the reply router which task now
    stands for a request; *gave_up(delivery_id)* that a held one will not be
    queued after all. A message on a session whose interrupted turn
    *turn_recovery* is resuming waits for that (it was queued behind it):
    *spawn* runs the wait off this call, and its delivery is in ``held``
    until then.
    """
    outcome = Requeue()
    list_interrupted = getattr(storage, "list_interrupted_agent_tasks", None)
    if not callable(list_interrupted):
        return outcome
    try:
        candidates = await list_interrupted(
            list(STOPPED_UNDER_REASONS), since_ms=now_ms - MAX_AGE_MS, limit=_SCAN_LIMIT
        )
    except Exception:  # noqa: BLE001 - recovery never breaks boot
        log.warning("peer_requeue.scan_failed", exc_info=True)
        return outcome
    if turn_recovery is not None:
        wait_scanned = getattr(turn_recovery, "wait_scanned", None)
        if callable(wait_scanned):
            await wait_scanned()
    # Oldest first: a session's messages run in the order they were sent.
    for record in reversed(list(candidates or [])):
        envelope = unstarted_peer_message(record)
        if envelope is None:
            continue
        delivery_id = delivery_id_of(envelope)

        async def one(record: Any = record) -> str | None:
            return await _requeue_one(
                record, storage=storage, runtime=runtime, sessions=sessions, queued=queued
            )

        recovering = getattr(turn_recovery, "is_recovering", None)
        if callable(recovering) and recovering(record.session_key) and spawn is not None:
            if delivery_id is not None:
                outcome.held.add(delivery_id)
            outcome.waiting.append(
                spawn(_after_resume(record, turn_recovery, one, delivery_id, gave_up))
            )
            continue
        try:
            new_id = await one()
        except TaskRuntimeNotAdmittingError:
            return outcome  # the gateway is stopping again; the next boot carries on
        except Exception:  # noqa: BLE001 - one message never blocks the rest
            log.warning("peer_requeue.failed", task_id=record.task_id, exc_info=True)
            continue
        if new_id is not None:
            outcome.requeued[record.task_id] = new_id
    if outcome.requeued or outcome.held:
        log.info("peer_requeue.done", requeued=len(outcome.requeued), waiting=len(outcome.held))
    return outcome


async def _after_resume(
    record: Any,
    turn_recovery: Any,
    one: Callable[[], Awaitable[str | None]],
    delivery_id: str | None,
    gave_up: Callable[[str], Awaitable[None]] | None,
) -> None:
    """Queue *record* again once the resume of the turn it was behind has settled."""
    new_id: str | None = None
    try:
        await turn_recovery.wait_settled(record.session_key)
        new_id = await one()
    except TaskRuntimeNotAdmittingError:
        return  # stopping: the row is untouched, the next boot finds it
    except Exception:  # noqa: BLE001
        log.warning("peer_requeue.failed", task_id=record.task_id, exc_info=True)
    if new_id is None and delivery_id is not None and gave_up is not None:
        await gave_up(delivery_id)


async def _requeue_one(
    record: Any,
    *,
    storage: Any,
    runtime: Any,
    sessions: Any,
    queued: Callable[[str, str], Awaitable[None]] | None,
) -> str | None:
    """Queue *record*'s message again; the new task id, or ``None`` when it is left."""
    envelope = unstarted_peer_message(record)
    if envelope is None:
        return None
    details = _details(record)
    session_key = str(record.session_key)
    session = await sessions.get_session(session_key)
    if session is None or lifecycle_denial(session_key, session) is not None:
        return None  # gone or closed meanwhile: its sender is told it was abandoned
    delivery_id = delivery_id_of(envelope)
    replaced_by = await _already_replaced(storage, record, envelope)
    if replaced_by is None:
        metadata = dict(details.get("metadata") or {})
        metadata[REQUEUE_KEY] = {"origin_task_id": record.task_id}
        route = envelope_from_task(
            record, input_provenance=dict(details["input_provenance"]), metadata=metadata
        )
        handle = await runtime.enqueue(
            route,
            str(details[PEER_MESSAGE_TEXT_KEY]),
            mode="followup",
            run_kind=str(record.run_kind or "default"),
            update_envelope_cache=False,
            idempotency_key=details.get("idempotency_key") or None,
        )
        replaced_by = str(handle.task_id)
        log.info(
            "peer_requeue.queued",
            session_key=session_key,
            origin_task_id=record.task_id,
            task_id=replaced_by,
            message_kind=envelope.message_kind,
        )
    await storage.update_agent_task(
        record.task_id, details={**details, REQUEUED_AS_KEY: replaced_by}
    )
    if delivery_id is not None and queued is not None:
        await queued(delivery_id, replaced_by)
    return replaced_by


async def _already_replaced(
    storage: Any, record: Any, envelope: peer_envelope.PeerEnvelope
) -> str | None:
    """Another task of the session that already stands for this message, if any.

    A boot that queued the message again and died before marking the old row
    must not queue it a second time.
    """
    if not envelope.idempotency_key:
        return None
    rows = await storage.list_agent_tasks(
        session_key=record.session_key, limit=_SESSION_TASKS_WINDOW, newest_first=True
    )
    for row in rows or []:
        if row.task_id == record.task_id:
            continue
        other = peer_envelope.from_provenance(_details(row).get("input_provenance"))
        if other is None or other.idempotency_key != envelope.idempotency_key:
            continue
        marker = (_details(row).get("metadata") or {}).get(REQUEUE_KEY)
        if isinstance(marker, dict) and marker.get("origin_task_id") == record.task_id:
            return str(row.task_id)
    return None
