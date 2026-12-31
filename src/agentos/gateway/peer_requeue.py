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

Some unstarted messages are not queued again either, and their sender is told
the same: the target is gone, closed or replaced by a retry; a request whose
asker can no longer take the answer (it could only take it inside a run that
is over, or it is gone, closed or replaced by a retry), so the target would
work for nobody; a message queued on a
chat session whose channel pairing was revoked while the gateway was down.

Run once per message: the old row is marked with the task that replaced it
(``REQUEUED_AS_KEY``), and a session that already holds another task with the
envelope's key is not given a second one. A message this boot could not queue
again (the gateway is stopping again, a write failed) is left for the next
boot, and its sender is not answered meanwhile (``Requeue.left``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

import structlog

from agentos import run_kinds
from agentos.gateway.task_runtime import (
    PEER_MESSAGE_TEXT_KEY,
    SHUTDOWN_INTERRUPTED_REASON,
    TaskRuntimeNotAdmittingError,
    harness_binding_of,
)
from agentos.gateway.turn_recovery_route import envelope_from_task
from agentos.session.models import AgentTaskStatus
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging.outbox import AWAITING
from agentos.session_messaging.policy import lifecycle_denial, superseded_denial
from agentos.session_messaging.replies import delivery_id_of

log = structlog.get_logger(__name__)

#: ``terminal_reason`` of a task the gateway stopped under.
STOPPED_UNDER_REASONS: Final = (SHUTDOWN_INTERRUPTED_REASON, "process_restart", "shutdown_timeout")
#: A message queued longer ago than this is not queued again.
MAX_AGE_MS: Final = 24 * 60 * 60 * 1000
#: Ledger ``details`` key of an abandoned message: the task that replaced it,
#: or ``NOT_REQUEUED_PREFIX`` and why it was not queued again.
REQUEUED_AS_KEY: Final = "requeued_as"
NOT_REQUEUED_PREFIX: Final = "not_requeued:"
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
    if str(getattr(record, "run_kind", "") or "") in run_kinds.CHILD_RUN_KINDS:
        # A parent's message to the child it spawned is that child's next
        # task: the restart reports it to the parent as abandoned
        # (``announce_restart_abandoned_children``), and the parent decides.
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
    #: Deliveries of the unstarted requests this boot neither queued again nor
    #: gave up: the next boot's. Their senders are not answered now.
    left: set[str] = field(default_factory=set)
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
    owed: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None,
) -> Requeue:
    """Queue again every peer message the last process left unstarted. Never raises.

    *queued(delivery_id, task_id)* tells the reply router which task now
    stands for a request; *gave_up(delivery_id)* that a held one will not be
    queued after all. A message on a session whose interrupted turn
    *turn_recovery* is resuming waits for that (it was queued behind it):
    *spawn* runs the wait off this call, and its delivery is in ``held``
    until then. *owed(delivery_id)* reads the reply a request still owes
    (the outbox row): a request nobody can take the answer to is not run.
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
    found = [
        (record, delivery_id_of(envelope))
        for record in reversed(list(candidates or []))
        if (envelope := unstarted_peer_message(record)) is not None
    ]
    # Until one is queued again or given up, its sender is not answered: a
    # request this pass fails on, or does not reach, still runs after the
    # next boot, and "abandoned" now would answer a request that is not.
    outcome.left = {delivery_id for _, delivery_id in found if delivery_id is not None}
    revalidate = getattr(turn_recovery, "revalidate_admission", None)
    for record, delivery_id in found:

        async def one(record: Any = record) -> str | None:
            return await _requeue_one(
                record,
                storage=storage,
                runtime=runtime,
                sessions=sessions,
                queued=queued,
                owed=owed,
                revalidate=revalidate if callable(revalidate) else None,
            )

        recovering = getattr(turn_recovery, "is_recovering", None)
        if callable(recovering) and recovering(record.session_key) and spawn is not None:
            if delivery_id is not None:
                outcome.held.add(delivery_id)
                outcome.left.discard(delivery_id)
            outcome.waiting.append(
                spawn(_after_resume(record, turn_recovery, one, delivery_id, gave_up))
            )
            continue
        try:
            new_id = await one()
        except TaskRuntimeNotAdmittingError:
            break  # the gateway is stopping again; the next boot carries on
        except Exception:  # noqa: BLE001 - one message never blocks the rest
            log.warning(
                "peer_requeue.failed",
                task_id=record.task_id,
                delivery_id=delivery_id,
                exc_info=True,
            )
            continue
        if delivery_id is not None:
            # Queued again (the reply router knows its task), or given up
            # (its sender is told it was abandoned).
            outcome.left.discard(delivery_id)
        if new_id is not None:
            outcome.requeued[record.task_id] = new_id
    if outcome.requeued or outcome.held or outcome.left:
        log.info(
            "peer_requeue.done",
            requeued=len(outcome.requeued),
            waiting=len(outcome.held),
            left=len(outcome.left),
        )
    return outcome


async def _after_resume(
    record: Any,
    turn_recovery: Any,
    one: Callable[[], Awaitable[str | None]],
    delivery_id: str | None,
    gave_up: Callable[[str], Awaitable[None]] | None,
) -> None:
    """Queue *record* again once the resume of the turn it was behind has settled."""
    try:
        await turn_recovery.wait_settled(record.session_key)
        new_id = await one()
    except TaskRuntimeNotAdmittingError:
        return  # stopping: the row is untouched, the next boot finds it
    except Exception:  # noqa: BLE001
        # Not queued, or queued and not marked: either way the next boot
        # settles it, and its sender is not answered "abandoned" now.
        log.warning(
            "peer_requeue.failed",
            task_id=record.task_id,
            delivery_id=delivery_id,
            exc_info=True,
        )
        return
    if new_id is None and delivery_id is not None and gave_up is not None:
        await gave_up(delivery_id)


async def _requeue_one(
    record: Any,
    *,
    storage: Any,
    runtime: Any,
    sessions: Any,
    queued: Callable[[str, str], Awaitable[None]] | None,
    owed: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None,
    revalidate: Callable[[dict[str, Any]], tuple[Any, Any]] | None = None,
) -> str | None:
    """Queue *record*'s message again; the new task id, or ``None`` when it is given up.

    Given up (and marked so, for the boots after this one): the cases the
    module lists. Raises when it could not be done now; the row is then as it
    was, or already stands for by its replacement, and the next boot goes on.
    """
    envelope = unstarted_peer_message(record)
    if envelope is None:
        return None
    details = _details(record)
    session_key = str(record.session_key)
    delivery_id = delivery_id_of(envelope)

    async def give_up(why: str) -> None:
        log.info("peer_requeue.not_requeued", task_id=record.task_id, reason=why)
        try:
            await storage.update_agent_task(
                record.task_id, details={**details, REQUEUED_AS_KEY: NOT_REQUEUED_PREFIX + why}
            )
        except Exception:  # noqa: BLE001 - a later boot gives it up again
            log.debug("peer_requeue.mark_failed", task_id=record.task_id, exc_info=True)

    replaced_by = await _already_replaced(storage, record, envelope)
    if replaced_by is None:
        session = await sessions.get_session(session_key)
        if session is None or lifecycle_denial(session_key, session) is not None:
            # Gone or closed meanwhile: its sender is told it was abandoned.
            await give_up("target_closed")
            return None
        if superseded_denial(session_key, session) is not None:
            # A retry replaced it (the restart came before its close): a turn
            # there would run next to the new attempt.
            await give_up("target_superseded")
            return None
        if delivery_id is not None and owed is not None:
            nobody = await _nobody_takes_the_answer(await owed(delivery_id), sessions)
            if nobody is not None:
                await give_up(nobody)
                return None
        metadata = dict(details.get("metadata") or {})
        metadata[REQUEUE_KEY] = {"origin_task_id": record.task_id}
        route = envelope_from_task(
            record, input_provenance=dict(details["input_provenance"]), metadata=metadata
        )
        grant = (details.get("route") or {}).get("channel_admission")
        if isinstance(grant, dict):
            # Queued under a channel pairing grant: it runs, and answers into
            # that chat, only while the grant still stands (as a resumed
            # turn does, ``TurnRecovery._envelope_for``).
            admission, validator = revalidate(grant) if revalidate is not None else (None, None)
            if admission is None or validator is None:
                await give_up("pairing_revoked")
                return None
            route.runtime_state.channel_admission = admission
            route.runtime_state.channel_admission_validator = validator
        handle = await runtime.enqueue(
            route,
            str(details[PEER_MESSAGE_TEXT_KEY]),
            mode="followup",
            run_kind=str(record.run_kind or "default"),
            no_memory_capture=details.get("no_memory_capture") is True,
            update_envelope_cache=False,
            idempotency_key=details.get("idempotency_key") or None,
            **({"harness_binding": binding} if (binding := harness_binding_of(record)) else {}),
        )
        replaced_by = str(handle.task_id)
        log.info(
            "peer_requeue.queued",
            session_key=session_key,
            origin_task_id=record.task_id,
            task_id=replaced_by,
            message_kind=envelope.message_kind,
        )
    # The reply router first: from here the request's answer is its
    # replacement's, even if marking the old row fails (the next boot finds
    # the replacement by its marker and marks then).
    if delivery_id is not None and queued is not None:
        await queued(delivery_id, replaced_by)
    await storage.update_agent_task(
        record.task_id, details={**details, REQUEUED_AS_KEY: replaced_by}
    )
    return replaced_by


async def _nobody_takes_the_answer(row: dict[str, Any] | None, sessions: Any) -> str | None:
    """Why the answer to a request could reach no one any more; ``None`` when it can."""
    if row is None or row.get("state") != AWAITING:
        return "reply_not_owed"
    if (row.get("payload") or {}).get("inline_only"):
        # Only the asking run could take it, and that run ended with the process.
        return "requester_run_ended"
    asker = str(row.get("dest_session_key") or "")
    session = await sessions.get_session(asker) if asker else None
    if session is None or lifecycle_denial(asker, session) is not None:
        return "requester_closed"
    if superseded_denial(asker, session) is not None:
        return "requester_superseded"
    return None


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
