"""In-process task runtime for agent turns.

Lock ordering invariant:
    TaskRuntime owns two per-session lock classes used by gateway-dispatched turns.
    Gateway construction injects ``TaskRuntime._get_session_lock_for_turn`` as
    TurnRunner's ``session_lock_provider``. That provider returns the short
    write lock for transcript/session state mutation.

    ``TaskRuntime._execute()`` acquires a separate execution lock before
    calling the turn handler. ``TurnRunner.run()`` detects that TaskRuntime is
    already serializing the turn lifecycle and skips the old coarse acquire;
    TurnRunner append adapters still acquire the short write lock.

    CLI or standalone TurnRunner instances may use a different provider, but
    they are not nested inside TaskRuntime execution. Keep external I/O outside
    the short write lock.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import functools
import re
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, cast

import structlog

from agentos import run_kinds
from agentos.acp.attachments import discard_snapshots, names_snapshots
from agentos.engine.outcome import completed_outcome, outcome_from_error
from agentos.engine.steering import SteeringMessage, bind_steering
from agentos.engine.turn_progress import TurnStopSignal, bind_turn_stop_signal
from agentos.gateway.background_completion import TurnAnswerWatch
from agentos.gateway.routing import (
    PARENT_COLLECTS_METADATA_KEY,
    RouteEnvelope,
    SourceKind,
    build_api_route_envelope,
    build_subagent_route_envelope,
    route_wake_unlock,
    without_operator_origin,
)
from agentos.gateway.session_lifecycle import TaskLifecycleEvent, TaskLifecycleListener
from agentos.gateway.terminal_events import TerminalPublications, runtime_terminal_frame
from agentos.gateway.turn_recovery_route import route_snapshot
from agentos.session.attempts import ATTEMPT_METADATA_KEY, completion_outcome
from agentos.session.keys import (
    canonicalize_session_key,
    is_subagent_key,
    normalize_agent_id,
    parse_agent_id,
)
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.terminal_reply import (
    REQUEST_VETOED_REASON,
    build_terminal_reply,
    is_context_payload_too_large,
    sanitize_agent_error,
)
from agentos.session.turn_write import REPLY_NOT_SAVED, REPLY_NOT_SAVED_MESSAGE
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging.errors import QueueFullError
from agentos.session_messaging.queue_modes import RunningTurn
from agentos.tools.authority import (
    API_REQUESTER,
    AUTHORITY_METADATA_KEY,
    CONSOLE_ROOT,
    authority_covers,
    authority_from_metadata,
    authority_from_stored_metadata,
    authority_to_metadata,
    ceiling_root,
    narrow_authority,
    stored_metadata,
)
from agentos.tools.types import (
    ClientTools,
    InteractionMode,
    ToolAuthority,
    TurnInputWatch,
    UnlockRef,
    current_tool_context,
)
from agentos.util.bounded_registry import BoundedRegistry

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Core metrics — names are LOCKED. Do not rename without updating
# README "Observability: Core Metrics" and the corresponding CI grep.
#   agentos_queue_depth   (gauge)   — pending queue depth across all sessions
#   in_flight_turns_total     (counter) — cumulative turns entering _execute
#   turn_cancellations_total  (counter) — cumulative cancel/interrupt/timeout
#   queue_full_errors_total   (counter) — cumulative TaskQueueFullError raises
# ---------------------------------------------------------------------------


def _emit_metric(name: str, value: int = 1, **labels: Any) -> None:
    """Emit a structured log line for a core metric.

    Format: event=<name> metric=<name> value=<int> [labels...]
    Grep pattern: ``metric=<name>``
    """
    log.info(name, metric=name, value=value, **labels)
    try:
        from agentos.observability.metrics import record_metric

        # Drop session_key and unbounded session identifiers from exported Prometheus labels
        metric_labels = {
            k: v for k, v in labels.items() if k not in {"session_key", "session_id", "turn_id"}
        }
        record_metric(name, value, **metric_labels)
    except Exception as exc:
        # record_metric() swallows its own registry errors, so what lands here
        # is the import or the label build failing — a metric that never
        # reaches Prometheus while the log line above says it was emitted.
        # Debug level: an observability gap must not add noise to a good turn.
        log.debug(
            "metric_record_failed",
            metric=name,
            error_type=type(exc).__name__,
            error=str(exc),
        )


TERMINAL_STATUSES = frozenset(
    {
        AgentTaskStatus.SUCCEEDED,
        AgentTaskStatus.FAILED,
        AgentTaskStatus.CANCELLED,
        AgentTaskStatus.TIMEOUT,
        AgentTaskStatus.ABANDONED,
        AgentTaskStatus.BLOCKED,
    }
)

#: Run kinds that are children of another session: they share the subagent
#: reserved-slot budget and announce completion to the parent. ``acp`` is a
#: coding-harness child spawned by ``sessions_spawn(runtime="acp")``.
_CHILD_RUN_KINDS = run_kinds.CHILD_RUN_KINDS

#: ``cancel_source`` of a task the gateway's own shutdown cancels.
SHUTDOWN_CANCEL_SOURCE = "gateway_shutdown"
#: ``terminal_reason`` of a turn a graceful shutdown or restart cut short.
SHUTDOWN_INTERRUPTED_REASON = "shutdown_interrupted"

TaskStreamEventSink = Callable[[Any], Awaitable[None]]
#: Writes a deferred user message to the transcript; returns the stored text
#: and the row's message id (see ``TaskRuntime.enqueue(deferred_input=...)``).
DeferredUserInput = Callable[[], Awaitable[tuple[str, str | None]]]
#: Task-ledger ``details`` key holding a deferred message's text until its
#: user row is written: a crash before then must not lose the message
#: (restart recovery writes the row, ``agentos.gateway.turn_recovery``).
DEFERRED_USER_TEXT_KEY = "deferred_user_text"
#: Task-ledger ``details`` key holding the text of a message another session
#: sent, from the moment it is queued and for as long as the task row lives
#: (``DEFERRED_USER_TEXT_KEY`` is dropped when the task ends): what was asked
#: stays readable next to the envelope in ``input_provenance``.
PEER_MESSAGE_TEXT_KEY = "peer_message_text"
#: Task-ledger ``details`` key of a coding-harness turn's sender
#: (``TaskRun.harness_binding``).
HARNESS_BINDING_KEY = "harness_binding"

#: Told when a turn ended, however it ended: ``(task_id, session_key,
#: input_provenance, status, reason)``. Runs after the turn's waiters were
#: released and its end was reported to a parent.
TurnEndListener = Callable[[str, str, dict[str, Any], str, str | None], Awaitable[None]]

#: The ceiling work started from a console route of yours carries, or ``None``
#: for any other route (``TaskRuntime.set_owner_standing``).
OwnerStanding = Callable[[RouteEnvelope], ToolAuthority | None]

#: Queue mode of a message meant for the running turn (mid-turn steering).
STEER_QUEUE_MODE = "steer"
#: ``terminal_reason`` of a queued task whose message a running turn took.
STEERED_TERMINAL_REASON = "steered"
#: ``terminal_reason`` of a queued task its sender withdrew.
WITHDRAWN_TERMINAL_REASON = "withdrawn"
#: Longest message text a ``pending_inputs`` entry carries.
PENDING_INPUT_TEXT_MAX_CHARS = 4000
#: Newest ledger rows of a session searched for a send's idempotency key.
_IDEMPOTENCY_SCAN_LIMIT = 50
#: Console turns remembered for their wakes (``TaskRuntime._note_owner_spawn``).
_OWNER_SPAWNS_MAX = 4096
#: Turns remembered for the unlock their wakes follow (``TaskRuntime._note_wake_unlock``).
_WAKE_UNLOCKS_MAX = 4096

#: How many ended turns' answered chats are remembered.
_ANSWERED_CHATS_MAX = 4096


@dataclass(frozen=True)
class TaskHandle:
    task_id: str
    session_key: str
    status: AgentTaskStatus
    #: :meth:`TaskRuntime.send` found a task with the same idempotency key
    #: and returned it instead of queueing another.
    deduplicated: bool = False
    #: Why the task was not queued with the mode it was sent with, when it was
    #: not (``TURN_CHANGED_REASON``): it waits its turn as a follow-up.
    mode_reason: str | None = None


def same_standing(turn: RouteEnvelope, sender: RouteEnvelope) -> bool:
    """Whether text from *sender*'s route may join *turn* (merged or steered into it).

    The joined turn runs under its own authority whoever wrote the text, so both
    must carry the same ceiling, the same operator origin and the same agent
    connection mark. Text from a turn with a different ceiling would run under
    the first one's (an operator's, or none); with a different origin (``None``
    included) it would run as the operator's own, or lose the operator's origin.
    Turns without a ceiling or origin (plain channel, web, cron) compare equal
    (``None == None``) and keep joining as before.
    """
    return (
        authority_from_metadata(turn.metadata) == authority_from_metadata(sender.metadata)
        and turn.runtime_state.operator_origin == sender.runtime_state.operator_origin
        and turn.runtime_state.agent_connection == sender.runtime_state.agent_connection
    )


#: The provenance kinds of an input nobody typed, sent or scheduled: another
#: session's message, a parent's task for its subagent or harness, a wake, a
#: goal continuation, any other text the runtime itself queued.
DERIVED_INPUT_KINDS = frozenset(
    {
        peer_envelope.INTER_SESSION_KIND,
        "subagent_task",
        "subagent",
        "runtime_send",
        "internal_system",
        "system",
    }
)

#: ``TaskHandle.mode_reason`` of a ``preempt`` send that found another turn
#: running than the one its sender was allowed to stop.
TURN_CHANGED_REASON = "running_turn_changed"


def owner_turn(turn: RouteEnvelope) -> bool:
    """Whether *turn* is a person's own: no session steers or stops it.

    Every turn is, unless its input is derived (``DERIVED_INPUT_KINDS``): a
    message typed on a console, sent in a chat channel, through the API, or
    by a schedule a person set (cron) is theirs, whatever ceiling it runs
    under, and so is a turn whose input says nothing of where it came from.
    A turn carrying an operator origin is theirs whatever its input says.
    """
    if turn.runtime_state.operator_origin is not None:
        return True
    provenance = turn.input_provenance
    kind = provenance.get("kind") if isinstance(provenance, dict) else None
    return kind not in DERIVED_INPUT_KINDS


def _a_persons_turn(task: _RuntimeTask) -> bool:
    """Whether running *task* is a person's: started by one, or steered by one since."""
    return task.took_a_persons_message or owner_turn(task.envelope)


def peer_may_steer(turn: RouteEnvelope, sender: ToolAuthority | None) -> bool:
    """Whether a message another session sent under *sender* may join *turn*.

    The rule for steering across sessions, where :func:`same_standing` almost
    never holds (a ceiling names the session that created it): the turn is not
    the operator's own and can do nothing the sender could not
    (``authority.authority_covers``).
    """
    return not owner_turn(turn) and authority_covers(sender, authority_from_metadata(turn.metadata))


def _sender_session_key(task_envelope: RouteEnvelope) -> str | None:
    """The session that sent the message on *task_envelope*, when another session did."""
    sent = peer_envelope.for_framing(task_envelope.input_provenance)
    return sent.source_session_key if sent is not None else None


def _peer_steer(task_envelope: RouteEnvelope) -> bool:
    """Whether the queued message on *task_envelope* is another session's steering message."""
    sent = peer_envelope.for_framing(task_envelope.input_provenance)
    return sent is not None and sent.delivery_mode == peer_envelope.STEER


def _in_exchange(route: RouteEnvelope, exchange: dict[str, Any] | None) -> RouteEnvelope:
    """*route* for a turn in *exchange* (``peer_envelope.exchange_metadata``), or in none.

    A turn the runtime queues is in the exchange of the turn that caused it
    and in no other: whatever the route it is built from carried is replaced.
    """
    key = peer_envelope.EXCHANGE_METADATA_KEY
    if exchange is None and key not in route.metadata:
        return route
    metadata = {name: value for name, value in route.metadata.items() if name != key}
    if exchange is not None:
        metadata[key] = exchange
    return replace(route, metadata=metadata)


def _api_derived_route(base: RouteEnvelope) -> RouteEnvelope:
    """The route for a turn an OpenAI-compatible API turn led to, queued on *base*'s session.

    Usually a subagent's or background command's wake on the API session after
    the request ended, when the runtime has dropped the cached route and *base*
    is the bare ``SYSTEM`` fallback (an interactive ``AGENT`` turn). It runs as
    the API turn did: its own caller kind, unattended, no reply target. An
    unattended API or subagent route is kept (a subagent's session runs on its
    spawn route, cached or rebuilt from the ledger). Never a client message, so the
    ``api_message`` provenance is not carried over.
    """
    if base.interaction_mode != InteractionMode.UNATTENDED or base.source_kind not in (
        SourceKind.API,
        SourceKind.SUBAGENT,
    ):
        base = build_api_route_envelope(
            session_key=base.session_key,
            agent_id=base.agent_id,
            session_id=base.session_id,
        )
    if base.input_provenance.get("kind") == "api_message":
        base = replace(base, input_provenance={"kind": "runtime_send"})
    return base


def harness_binding_of(record: Any) -> dict[str, Any] | None:
    """The ``harness_binding`` the ledger row *record* was queued with, if any."""
    details = getattr(record, "details", None)
    binding = details.get(HARNESS_BINDING_KEY) if isinstance(details, dict) else None
    return dict(binding) if isinstance(binding, dict) else None


@dataclass(frozen=True)
class TaskRun:
    task_id: str
    envelope: RouteEnvelope
    message: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    queue_mode: str = "followup"
    run_kind: str = "default"
    no_memory_capture: bool = False
    # Per-call ingress observability. Lives here, NOT on
    # ``envelope.metadata``, so the cached envelope in
    # ``_last_envelope_by_session`` cannot leak stale ingress markers into
    # later runtime sends (e.g. ``TaskRuntime.send`` reusing the cache).
    ingress_pipeline_steps: tuple[Any, ...] = ()
    # Raw user text used by semantic runtime processing when the runtime path
    # needs to diverge from ``message``. Channels
    # set this to the pre-stamping content; web/CLI leave it ``None`` so
    # ``TurnRunner.run`` falls back to ``message`` as the semantic input.
    semantic_message: str | None = None
    # Optional transcript entry id for the user message already persisted by
    # the ingress surface. Kept off RouteEnvelope.metadata so cached envelopes
    # cannot leak stale one-turn ids into later runtime sends.
    persisted_user_message_id: str | None = None
    # True when the ingress surface observed an empty user transcript before
    # persisting this turn's user message.
    fresh_user_session: bool = False
    # The provider model the ingress surface chose for this one turn (the HTTP
    # API's ``X-AgentOS-Model``), ahead of the session's and the agent's. Kept
    # off RouteEnvelope.metadata so a cached envelope cannot carry it into a
    # later runtime send, and never stored: it ends with the turn.
    model_override: str | None = None
    client_tools: ClientTools | None = None
    # Who queued this turn on a coding-harness session: whose mode bounds it
    # and who answers its prompts (``acp_spawn.harness_binding``). Only the
    # tools pass one. Kept off the envelope, whose metadata can hold what a
    # client or a channel sent, and which the session's next turns reuse.
    harness_binding: dict[str, Any] | None = None
    # Optional in-process sink for the structured events produced by this
    # specific task's turn stream. Used by channel delivery to mirror the
    # same live text stream that WebUI already receives without changing
    # the public WS event payload.
    stream_event_sink: TaskStreamEventSink | None = None
    # The runtime's own look at each event of the turn's stream, before
    # ``stream_event_sink``: it keeps the tool the turn is in (``tasks.active``).
    # Called synchronously; the turn handler that streams the turn calls it.
    stream_observer: Callable[[Any], None] | None = None
    # The runtime's terminal reservation: the turn stream claims the run's
    # ``done`` / ``error`` here before emitting it (see ``terminal_events``).
    terminal_publications: TerminalPublications | None = None
    # The task's own watch on its input: set once another message was merged
    # into this turn, arrived behind it, or was steered into it. The turn
    # handler shares it with the turn's ``ToolContext`` (Auto mode's judge).
    input_watch: TurnInputWatch | None = None

    @property
    def session_key(self) -> str:
        return self.envelope.session_key

    @property
    def agent_id(self) -> str:
        return self.envelope.agent_id

    @property
    def input_provenance(self) -> dict[str, Any]:
        return self.envelope.input_provenance


@dataclass(frozen=True)
class SubagentCompletionEvent:
    """Terminal event for a runtime-backed subagent task."""

    parent_session_key: str
    child_session_key: str
    task_id: str
    status: AgentTaskStatus
    terminal_reason: str
    agent_id: str | None = None
    parent_task_id: str | None = None
    error_class: str | None = None
    error_message: str | None = None
    #: Who cancelled a ``cancelled`` task (``TaskRuntime.cancel`` source).
    cancel_source: str | None = None
    #: The session that stopped it, when a session did (``TaskRuntime.preempt``).
    stopped_by_session: str | None = None
    #: The parent takes this child's result inside its own turn (a scheduled
    #: run): record the completion, never wake the parent's session for it.
    parent_collects: bool = False
    #: The parent's conversation (``session_id``) when the child ended: a
    #: report that lands after the parent's chat was reset is not written into
    #: the new one. Not part of the payload.
    parent_session_id: str | None = None
    #: The child's attempt this run belonged to (``session.attempts``): a
    #: completion of a superseded attempt is ignored.
    attempt_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "subagent_completion",
            "parent_session_key": self.parent_session_key,
            "child_session_key": self.child_session_key,
            "task_id": self.task_id,
            "status": self.status.value,
            "outcome": completion_outcome(self.status.value),
            "terminal_reason": self.terminal_reason,
        }
        if self.attempt_id:
            payload["attempt_id"] = self.attempt_id
        if self.agent_id:
            payload["agent_id"] = self.agent_id
        if self.parent_task_id:
            payload["parent_task_id"] = self.parent_task_id
        if self.error_class:
            payload["error_class"] = self.error_class
        if self.error_message:
            payload["error_message"] = self.error_message
        if self.cancel_source:
            payload["cancel_source"] = self.cancel_source
        if self.stopped_by_session:
            payload["stopped_by_session"] = self.stopped_by_session
        if self.parent_collects:
            payload[PARENT_COLLECTS_METADATA_KEY] = True
        if self.status != AgentTaskStatus.SUCCEEDED:
            payload["terminal_message"] = build_terminal_reply(payload)
        return payload


def _attempt_id_of(task: _RuntimeTask) -> str | None:
    value = task.envelope.metadata.get(ATTEMPT_METADATA_KEY)
    return value if isinstance(value, str) and value else None


def _child_task_cause(envelope: RouteEnvelope) -> str | None:
    """The task a child's turn follows from: the one that sent it this message, or spawned it."""
    sent = peer_envelope.from_provenance(envelope.input_provenance)
    cause = sent.source_task_id if sent is not None else envelope.metadata.get("parent_task_id")
    return cause if isinstance(cause, str) and cause else None


def _parent_session_of(task: _RuntimeTask) -> str | None:
    """The parent session of a child run (subagent / ACP), else ``None``."""

    if task.run_kind not in _CHILD_RUN_KINDS:
        return None
    parent = task.envelope.metadata.get("parent_session_key")
    return parent if isinstance(parent, str) and parent else None


# ``eq=False``: a task is itself, not its field values. ``_remove_pending``
# finds it in a session's queue by identity, instead of building and
# comparing a tuple of every field for each queued task it passes.
@dataclass(eq=False)
class _RuntimeTask:
    task_id: str
    envelope: RouteEnvelope
    message: str
    attachments: list[dict[str, Any]]
    queue_mode: str
    run_kind: str
    no_memory_capture: bool
    status: AgentTaskStatus = AgentTaskStatus.QUEUED
    asyncio_task: asyncio.Task[None] | None = None
    ingress_pipeline_steps: tuple[Any, ...] = ()
    semantic_message: str | None = None
    persisted_user_message_id: str | None = None
    fresh_user_session: bool = False
    model_override: str | None = None
    client_tools: ClientTools | None = None
    harness_binding: dict[str, Any] | None = None
    stream_event_sink: TaskStreamEventSink | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set once the run's end has been through the terminal listener (a child
    #: run's report to its parent), which runs after ``done``.
    reported: asyncio.Event = field(default_factory=asyncio.Event)
    terminal_emitted: bool = False
    cancel_requested: bool = False
    acquired_slot: bool = False
    #: The slot came from the nested pool, which only child runs use (see
    #: ``_acquire_fair_slot``). A child keeps it until it ends.
    nested_slot: bool = False
    #: The running turn gave its slot back while it waits inline on another
    #: task (``wait_inline``); it takes one in the same pool before going on.
    parked: bool = False
    #: A slot in the pool this parked turn left is kept for it: new
    #: admissions leave it alone (``_shared_slot_free``, ``_nested_slot_free``).
    resume_reserved: bool = False
    overflow_dropped: bool = False
    cancel_source: str | None = None
    cancel_reason: str | None = None
    #: The session that stopped this turn (:meth:`TaskRuntime.preempt`), when
    #: one did and said who it was.
    stopped_by_session: str | None = None
    #: Set once the task reached ``running``: only a run that started has a
    #: stream, so only it owes a terminal stream frame.
    started: bool = False
    #: Set once the turn handler returned or raised. From then on the task only
    #: does its terminal bookkeeping, which a cancel must not cut short.
    turn_settled: bool = False
    #: Writes the user message when the task is taken or starts, instead of
    #: at send time (a ``steer`` message lands where the model meets it).
    deferred_input: DeferredUserInput | None = None
    #: The running task that took this queued message (mid-turn steering).
    steered_into: str | None = None
    #: The wait for a slot of a task that holds its session's turn and has not
    #: started; ``preempt`` cancels it to have the task step aside.
    slot_wait: asyncio.Future[None] | None = None
    step_aside_requested: bool = False
    #: It holds its session's turn (the execution lock is its own). False
    #: while it stands aside for a preempting message, so that a task
    #: cancelled there does not give up a turn another task now holds.
    holds_turn: bool = False
    #: The exchange between sessions a steering message moved this turn into
    #: (conversation, depth); ``None`` while it is where its own input put it.
    joined_exchange: tuple[str | None, int] | None = None
    queued_at_ms: int = field(default_factory=lambda: _epoch_time_ms())
    #: Set when a running turn's agent picked up the steering source.
    steering_attached: bool = False
    #: The turn took a steering message a person sent (typed, from a chat):
    #: from then on it is doing what they asked, and is theirs
    #: (:func:`owner_turn`), whatever started it.
    took_a_persons_message: bool = False
    #: Tells the turn a gateway shutdown is what cancels it.
    stop_signal: TurnStopSignal = field(default_factory=TurnStopSignal)
    #: The ``idempotency_key`` the task was queued with.
    idempotency_key: str | None = None
    #: Set once this task's message is no longer all that was said: another
    #: message was collected into it, queued behind it, or steered into it.
    input_watch: TurnInputWatch = field(default_factory=TurnInputWatch)
    #: When the task reached ``running`` (epoch ms).
    started_at_ms: int | None = None
    #: The tool the running turn is in, and since when (epoch ms): the most
    #: recent of ``open_tools``, read by ``tasks.active``. ``None`` between tools.
    current_tool: str | None = None
    tool_started_ms: int | None = None
    #: Tool calls started and not yet answered: tool use id -> (name, start ms).
    open_tools: dict[str, tuple[str | None, int]] = field(default_factory=dict)
    #: What the turn has told its chat (:meth:`TaskRuntime.answered_chat`).
    answer: TurnAnswerWatch = field(default_factory=TurnAnswerWatch)

    def note_stream_event(self, event: Any) -> bool:
        """Follow the turn's tool calls from its stream; True when the current tool changed.

        Model output (text or thinking) means no tool is in flight: tools run
        between model calls, so a call the engine dropped without a result
        (a repetition stop, an interrupted stream) is forgotten there. A
        call without an id is not followed.
        """
        kind = getattr(event, "kind", None)
        before = (self.current_tool, self.tool_started_ms)
        if kind in ("text_delta", "thinking"):
            if not self.open_tools:
                return False
            self.open_tools.clear()
            self.current_tool = self.tool_started_ms = None
            return before != (None, None)
        if kind not in ("tool_use_start", "tool_result"):
            return False
        tool_use_id = str(getattr(event, "tool_use_id", "") or "")
        if not tool_use_id:
            return False
        if kind == "tool_use_start":
            name = tool_identifier(getattr(event, "tool_name", None))
            self.open_tools.pop(tool_use_id, None)
            self.open_tools[tool_use_id] = (name, _epoch_time_ms())
        else:
            self.open_tools.pop(tool_use_id, None)
        if self.open_tools:
            self.current_tool, self.tool_started_ms = next(reversed(self.open_tools.values()))
        else:
            self.current_tool, self.tool_started_ms = None, None
        return (self.current_tool, self.tool_started_ms) != before


#: A tool's registered name: letters, digits and ``_ . : -``. A stream may
#: name a tool with a free-text label instead (a coding harness's "Run git
#: status"), which can carry a command or a path; such a name is not kept.
_TOOL_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")


def tool_identifier(name: Any) -> str | None:
    """*name* when it is a tool identifier, else ``None`` (see ``_TOOL_IDENTIFIER``)."""
    if isinstance(name, str) and _TOOL_IDENTIFIER.fullmatch(name):
        return name
    return None


@dataclass(frozen=True)
class LiveTaskView:
    """A queued or running task, as ``tasks.active`` lists it."""

    task_id: str
    session_key: str
    agent_id: str
    run_kind: str
    status: AgentTaskStatus
    queued_at_ms: int
    started_at_ms: int | None
    parent_session_key: str | None
    current_tool: str | None
    tool_started_ms: int | None


class _TaskSteeringSource:
    """A running task's view of its session's steering queue.

    Implements ``agentos.engine.steering.SteeringSource``. Bound for the whole
    turn handler; the session only accepts ``steer`` sends for the running
    task once the turn's agent picked it up (:meth:`attach`), so a turn that
    never reaches a checkpoint (a coding-harness turn) keeps the old
    ``steer`` = interrupt behaviour.
    """

    def __init__(self, runtime: TaskRuntime, task: _RuntimeTask) -> None:
        self._runtime = runtime
        self._task = task

    @property
    def session_key(self) -> str:
        return self._task.envelope.session_key

    def attach(self) -> None:
        self._task.steering_attached = True

    def has_pending(self) -> bool:
        return self._runtime._steering_candidate(self._task) is not None

    async def take(self) -> SteeringMessage | None:
        return await self._runtime._take_steering(self._task)


@dataclass(frozen=True)
class WithdrawOutcome:
    """What :meth:`TaskRuntime.withdraw` did with a task id.

    ``status`` is ``withdrawn`` (it was queued and is now cancelled),
    ``running`` (it already started; stop it with an abort), ``delivered``
    (a running turn already took the message) or ``not_found``.
    """

    status: str
    task_id: str
    persisted_user_message_id: str | None = None


TaskHandler = Callable[[TaskRun], Awaitable[Any]]
EventEmitter = Callable[[str, str, dict[str, Any]], Awaitable[None]]
TerminalListener = Callable[[SubagentCompletionEvent], Awaitable[None]]


class PendingOverflowPolicy(StrEnum):
    """Per-session pending queue overflow policy.

    ``REJECT_NEWEST``
        Default — refuse the new enqueue with ``TaskQueueFullError``.
        Backwards compatible behaviour.

    ``DROP_OLDEST``
        Evict the oldest QUEUED pending task on the same session, mark it
        ``CANCELLED`` with ``terminal_reason="dropped_by_overflow"``, and
        accept the new enqueue. Running tasks are never evicted.
    """

    REJECT_NEWEST = "reject_newest"
    DROP_OLDEST = "drop_oldest"


class TaskRuntimeNotAdmittingError(RuntimeError):
    """Raised by :meth:`TaskRuntime.enqueue` once admission has been stopped.

    The gateway stops admitting work while it drains for a restart: a turn
    accepted after the drain began would either be abandoned at the deadline
    or keep the drain from ever finishing.
    """

    def __init__(self) -> None:
        super().__init__("the gateway is restarting and is not accepting new turns")


class TaskQueueFullError(RuntimeError, QueueFullError):
    """Raised when a session's waiting queue reaches its configured limit.

    Also a ``session_messaging`` :class:`QueueFullError`, so a sender that
    only knows that package recognises a full queue by type.
    """

    def __init__(self, *, session_key: str, max_pending: int) -> None:
        super().__init__(
            f"task queue overflow for session '{session_key}': "
            f"max_pending_per_session={max_pending}"
        )
        self.session_key = session_key
        self.max_pending = max_pending


class _TurnHardDeadlineExceeded(TimeoutError):  # noqa: N818
    """Internal breaker error raised when a turn exceeds its hard deadline.

    Subclasses TimeoutError so legacy ``except TimeoutError`` paths still
    classify the run as timed out, but the dedicated type lets the runtime
    annotate the terminal record with the breaker-specific reason.
    """

    def __init__(self, *, deadline_s: float) -> None:
        super().__init__(f"turn exceeded hard deadline of {deadline_s:g}s")
        self.deadline_s = deadline_s


#: ``queue_mode`` of a turn that replaces the one running on its session and
#: runs next, ahead of the turns already queued (:meth:`TaskRuntime.preempt`).
PREEMPT_QUEUE_MODE = "preempt"
#: ``cancel_source`` of a turn a preempting turn stopped.
PREEMPT_CANCEL_SOURCE = "preempt"

#: Stops what a turn started (its subagents, its harness children) and
#: everything under them: ``(session_key, task_id) -> stopped session keys``.
TurnChildrenStopper = Callable[[str, str], Awaitable[Any]]
#: ``cancel_source`` of a turn its own parent session stopped through session
#: messaging (``sessions_cancel``, a message sent with ``mode="preempt"``):
#: the parent did it in a turn of its own and is not woken to hear of it.
PREEMPT_BY_PARENT_SOURCE = "preempt_by_parent"
#: Told who is stopping a session's turn, just before it is stopped:
#: ``(session_key, "agent" | "session")``.
TurnStopNoter = Callable[[str, str], None]


def _clean_cancel_detail(value: str | None, default: str) -> str:
    text = str(value or "").strip()
    if not text:
        return default
    safe = "".join(ch if ch.isalnum() or ch in {"_", "-", ".", ":"} else "_" for ch in text)
    return (safe.strip("_") or default)[:80]


class TaskRuntime:
    """Serialize same-session turns while allowing cross-session concurrency.

    Gateway lock invariant:
        ``self._session_execution_locks`` serializes task execution for a
        session. ``self._session_locks`` stores the short critical-section
        locks shared with TurnRunner and RPC ingress through
        ``_get_session_lock_for_turn``.

        The write lock serializes transcript/session mutations; it must not
        cover model streaming, tool execution, slot waits, or approval waits.
    """

    def __init__(
        self,
        *,
        storage: Any,
        turn_handler: TaskHandler,
        event_emitter: EventEmitter | None = None,
        terminal_listener: TerminalListener | None = None,
        lifecycle_listener: TaskLifecycleListener | None = None,
        max_concurrency: int = 4,
        max_pending_per_session: int | None = 64,
        subagent_reserved_slots: int = 0,
        max_concurrent_children: int | None = None,
        max_nested_concurrency: int | None = None,
        children_limit_resolver: Callable[[str], Awaitable[int | None]] | None = None,
        turn_hard_deadline_s: float | None = None,
        running_heartbeat_interval_s: float | None = 30.0,
        cancel_grace_s: float = 5.0,
        pending_overflow_policy: PendingOverflowPolicy | str = (
            PendingOverflowPolicy.REJECT_NEWEST
        ),
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if max_pending_per_session is not None and max_pending_per_session < 1:
            raise ValueError("max_pending_per_session must be >= 1")
        if subagent_reserved_slots < 0:
            raise ValueError("subagent_reserved_slots must be >= 0")
        if max_concurrent_children is not None and max_concurrent_children < 1:
            raise ValueError("max_concurrent_children must be >= 1 or None")
        if max_nested_concurrency is not None and max_nested_concurrency < 1:
            raise ValueError("max_nested_concurrency must be >= 1 or None")
        if turn_hard_deadline_s is not None and turn_hard_deadline_s <= 0:
            raise ValueError("turn_hard_deadline_s must be > 0 or None")
        if running_heartbeat_interval_s is not None and running_heartbeat_interval_s <= 0:
            raise ValueError("running_heartbeat_interval_s must be > 0 or None")
        if cancel_grace_s < 0:
            raise ValueError("cancel_grace_s must be >= 0")
        try:
            pending_overflow_policy = PendingOverflowPolicy(pending_overflow_policy)
        except ValueError as exc:
            valid = ", ".join(member.value for member in PendingOverflowPolicy)
            raise ValueError(f"pending_overflow_policy must be one of {{{valid}}}") from exc
        # Clamp so subagents can always acquire eventually. A reservation that
        # consumes the entire pool would deadlock the subagent lane.
        if subagent_reserved_slots >= max_concurrency:
            import structlog

            structlog.get_logger("agentos.gateway.task_runtime").warning(
                "task_runtime.subagent_reserved_slots_clamped",
                requested=subagent_reserved_slots,
                max_concurrency=max_concurrency,
                clamped_to=max(0, max_concurrency - 1),
            )
            subagent_reserved_slots = max(0, max_concurrency - 1)
        self._storage = storage
        self._turn_handler = turn_handler
        self._event_emitter = event_emitter
        self._terminal_listener = terminal_listener
        self._turn_end_listener: TurnEndListener | None = None
        # Turns being taken off the books: from before a task leaves ``_tasks``
        # until its end-of-turn listener has returned (``_mark_terminal``).
        self._turn_ends_in_flight = 0
        self._turn_ends_done = asyncio.Event()
        self._turn_ends_done.set()
        self._lifecycle_listener = lifecycle_listener
        self._max_pending_per_session = max_pending_per_session
        self._max_concurrency = max_concurrency
        self._subagent_reserved_slots = subagent_reserved_slots
        # Per-parent lane: at most this many children of one parent session run
        # at once (``None`` = no per-parent limit); the resolver may override
        # it per parent (an agent's ``subagents.max_concurrent_children``).
        self._max_concurrent_children = max_concurrent_children
        # Size of the nested pool, the slots only child runs use, on top of
        # the shared pool (``None`` = the same as ``max_concurrency``). Running
        # turns never exceed ``max_concurrency + max_nested_concurrency`` (see
        # ``_acquire_fair_slot_locked``), whatever the per-parent limit.
        self._max_nested_concurrency = (
            max_nested_concurrency if max_nested_concurrency is not None else max_concurrency
        )
        self._children_limit_resolver = children_limit_resolver
        self._turn_hard_deadline_s = turn_hard_deadline_s
        self._running_heartbeat_interval_s = running_heartbeat_interval_s
        # A running turn asked to stop gets this long to stop on its own (the
        # cooperative abort: provider stream closed, tools told) before its
        # task is cancelled. ``0`` cancels at once, as before.
        self._cancel_grace_s = cancel_grace_s
        self._cancel_fallbacks: set[asyncio.Task[None]] = set()
        self._pending_overflow_policy = pending_overflow_policy
        # Per-session write locks shared with TurnRunner and RPC ingress on
        # gateway-dispatched turns. These guard short transcript/session state
        # mutations only.
        # Bounded: a lock that is currently held is never evicted, so the
        # ceiling can only reclaim sessions that are genuinely idle. "Held" is
        # not enough on its own. A turn only *holds* its write lock for an
        # instant but relies on the object's identity for its whole run (the
        # bypass contextvars record ``id(write_lock)``), and a queued turn's
        # execution lock reads as unlocked between the previous turn's
        # ``release()`` and the woken waiter re-locking it. So every turn in
        # ``_execute`` also pins both of its locks here, by id, until it is
        # done. An evicted-and-replaced lock would let the turn's own writes
        # bypass a lock no concurrent RPC writer was taking, or let two turns
        # for one session run at once (#1965).
        self._pinned_locks: dict[int, int] = {}
        self._session_locks: BoundedRegistry[str, asyncio.Lock] = BoundedRegistry(
            name="TaskRuntime._session_locks",
            session_of=lambda key, _value: key,
            evictable=self._lock_is_evictable,
        )
        # Per-session execution locks serialize whole turn lifecycles without
        # blocking transcript writes, browser queue acknowledgements, or approval
        # status updates behind external I/O.
        self._session_execution_locks: BoundedRegistry[str, asyncio.Lock] = BoundedRegistry(
            name="TaskRuntime._session_execution_locks",
            session_of=lambda key, _value: key,
            evictable=self._lock_is_evictable,
        )
        self._tasks: dict[str, _RuntimeTask] = {}
        #: ``reported`` of the runs that left ``_tasks`` (they ended), for
        #: as long as the run is still being wound up: see ``wait_reported``.
        self._reporting: weakref.WeakValueDictionary[str, asyncio.Event] = (
            weakref.WeakValueDictionary()
        )
        self._pending_by_session: dict[str, list[_RuntimeTask]] = {}
        self._running_by_session: dict[str, _RuntimeTask] = {}
        # The session's turn: the task that holds its execution lock, from the
        # moment it takes it (before it is ``running``) until it gives it up.
        self._turn_holders: dict[str, _RuntimeTask] = {}
        # Preempting turns that have not taken their session's turn yet. While
        # a session has one, every other task that reaches the turn steps aside.
        self._preempt_pending: dict[str, set[str]] = {}
        # The tasks that stepped aside, in the order they reached the turn,
        # each with the future that hands the turn back to it.
        self._stepped_aside: dict[str, deque[tuple[_RuntimeTask, asyncio.Future[None]]]] = {}
        self._stepped_aside_locks: dict[str, asyncio.Lock] = {}
        self._turn_children_stopper: TurnChildrenStopper | None = None
        self._turn_stop_noter: TurnStopNoter | None = None
        self._last_envelope_by_session: dict[str, RouteEnvelope] = {}
        #: task id of a console turn you started -> its route and the ceiling
        #: the subagents it spawned carry (:meth:`_note_owner_spawn`), or the one
        #: work it started would have carried (:meth:`_note_owner_turn_end`).
        self._owner_spawns: OrderedDict[str, tuple[RouteEnvelope, ToolAuthority]] = OrderedDict()
        #: task id of a turn that follows a browser chat's unlock -> the unlock the
        #: wake its children send back follows (:meth:`_note_wake_unlock`). In
        #: memory only: after a restart every wake runs locked.
        self._wake_unlocks: OrderedDict[str, UnlockRef] = OrderedDict()
        #: task id of a turn that succeeded -> the chat it answered
        #: (:meth:`answered_chat`). In memory only.
        self._answered_chats: OrderedDict[str, tuple[str, str | None, str | None]] = OrderedDict()
        self._owner_standing: OwnerStanding | None = None
        self._state_lock = asyncio.Lock()
        # In-flight counters track tasks that have actually acquired a slot.
        # They drive the reserved-slot fairness gate for subagent runs.
        self._global_in_flight = 0
        self._subagent_in_flight = 0
        # Children holding a nested slot, not counted in ``_global_in_flight``.
        self._nested_in_flight = 0
        # Turns parked in an inline wait (``wait_inline``): still running, but
        # holding no slot until the wait ends. One that is about to come back
        # reserves a slot in the pool it left, by pool here, so the turn in
        # progress goes before queued ones.
        self._parked_turns = 0
        self._resume_reserved_shared = 0
        self._resume_reserved_nested = 0
        # Parked turns' task ids by the task id each one waits on.
        self._inline_waiters: dict[str, set[str]] = {}
        # Tasks waiting for the last shared slot only because of the
        # round-robin tie-break, by session (``_shared_slot_free``).
        self._slot_contenders: dict[str, set[str]] = {}
        # Per-parent lane state: running children and the FIFO of waiting ones.
        self._parent_in_flight: dict[str, int] = {}
        self._parent_queue: dict[str, deque[str]] = {}
        # Per-agent-id fair-queuing state (true round-robin).
        #
        # Design: true round-robin across sessions of the same agent_id.
        # ``_agent_session_rr[agent_id]`` is a deque of session_keys that have
        # active (pending or running) tasks for that agent.  When a task needs a
        # slot it must be at the front of its agent's deque; after acquiring the
        # slot the deque entry rotates to the tail so the next session goes next.
        # When a session has no more pending/running tasks it is removed from the
        # deque in ``_mark_terminal``.
        #
        # ``_agent_active_sessions[agent_id]`` tracks the set of session_keys
        # that currently have at least one pending or running task.  It is the
        # membership oracle that ``_mark_terminal`` uses to decide whether to
        # evict a session_key from the deque.
        #
        # The global slot cap (``_global_in_flight < _max_concurrency``) is
        # enforced as before.  Per-agent RR is the fairness layer inside that cap.
        self._agent_session_rr: dict[str, deque[str]] = {}
        self._agent_active_sessions: dict[str, set[str]] = {}
        self._agent_in_flight: dict[str, int] = {}
        # Lazily constructed so the runtime can be instantiated outside an
        # event loop (some tests do this).
        self._fair_cond: asyncio.Condition | None = None
        # Flipped off by ``stop_admission`` while the gateway drains for a
        # restart; ``enqueue`` refuses new work until ``resume_admission``.
        self._admitting = True
        # One terminal stream frame per run, whichever path ends it.
        self._terminal_publications = TerminalPublications()
        self._finalizers: set[asyncio.Task[None]] = set()
        # Told about every task as it is admitted (restart recovery cancels a
        # pending resume when the user writes first). Called synchronously.
        self._enqueue_listeners: builtins.list[Callable[[AgentTaskRecord], None]] = []
        # Told, with a reason word, whenever the set of queued and running work
        # or a running turn's current tool changes (``tasks.changed``).
        self._change_listeners: builtins.list[Callable[[str], None]] = []
        # Serializes keyed ``send`` calls so two cannot both miss the other.
        self._idempotent_send_lock = asyncio.Lock()

    @property
    def active_turns(self) -> int:
        """Turns in progress: those holding a shared or nested slot, plus the
        ones parked in an inline wait (``wait_inline``)."""

        return self._global_in_flight + self._nested_in_flight + self._parked_turns

    def stop_admission(self) -> None:
        """Refuse every further :meth:`enqueue` until :meth:`resume_admission`."""
        self._admitting = False

    def resume_admission(self) -> None:
        """Accept new work again after a restart that did not go through."""
        self._admitting = True

    @property
    def admitting(self) -> bool:
        return self._admitting

    def add_enqueue_listener(self, listener: Callable[[AgentTaskRecord], None]) -> None:
        """Call *listener* with each task record right after it is admitted."""
        self._enqueue_listeners.append(listener)

    def add_change_listener(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Call *listener* with a reason word (``queued``, ``running``,
        ``finished``, ``tool``) when work is queued, starts, ends, or a running
        turn enters or leaves a tool. Called synchronously; returns the remover."""
        self._change_listeners.append(listener)

        def _remove() -> None:
            with contextlib.suppress(ValueError):
                self._change_listeners.remove(listener)

        return _remove

    def _notify_changed(self, reason: str) -> None:
        for listener in builtins.list(self._change_listeners):
            try:
                listener(reason)
            except Exception:  # noqa: BLE001 - a listener never blocks the runtime
                log.debug("task_runtime.change_listener_failed", exc_info=True)

    def live_tasks(self) -> builtins.list[LiveTaskView]:
        """Every queued and running task, oldest first."""
        views = [
            LiveTaskView(
                task_id=task.task_id,
                session_key=task.envelope.session_key,
                agent_id=task.envelope.agent_id,
                run_kind=task.run_kind,
                status=task.status,
                queued_at_ms=task.queued_at_ms,
                started_at_ms=task.started_at_ms,
                parent_session_key=_parent_session_of(task),
                current_tool=task.current_tool,
                tool_started_ms=task.tool_started_ms,
            )
            for task in builtins.list(self._tasks.values())
            if not task.terminal_emitted
        ]
        views.sort(key=lambda view: view.queued_at_ms)
        return views

    def _observe_stream(self, task: _RuntimeTask, event: Any) -> None:
        """``TaskRun.stream_observer``: note the tool the turn is in."""
        if task.terminal_emitted:
            return
        try:
            task.answer.note(event)
            changed = task.note_stream_event(event)
        except Exception:  # noqa: BLE001 - bookkeeping never fails a turn
            log.debug("task_runtime.tool_tracking_failed", exc_info=True)
            return
        if changed:
            self._notify_changed("tool")

    def _note_answered_chat(self, task: _RuntimeTask) -> None:
        try:
            chat = task.answer.answered_chat(task.envelope, task.stream_event_sink)
        except Exception:  # noqa: BLE001 - unknown is "not answered"; a turn still ends
            log.debug("task_runtime.answered_chat_failed", exc_info=True)
            return
        if chat is None:
            return
        self._answered_chats[task.task_id] = chat
        while len(self._answered_chats) > _ANSWERED_CHATS_MAX:
            self._answered_chats.popitem(last=False)

    def answered_chat(self, task_id: str) -> tuple[str, str | None, str | None] | None:
        """The chat ``(channel, to, thread)`` the ended turn *task_id* answered.

        Known from the moment the turn is no longer active. ``None`` unless it
        succeeded and surely gave that chat an answer, after it last took a
        subagent's result in; also for a turn that still runs, and after a
        restart.
        """
        return self._answered_chats.get(task_id)

    @property
    def terminal_publications(self) -> TerminalPublications:
        return self._terminal_publications

    async def enqueue(
        self,
        envelope: RouteEnvelope,
        message: str,
        attachments: list[dict[str, Any]] | None = None,
        mode: str | None = None,
        run_kind: str = "default",
        no_memory_capture: bool = False,
        ingress_pipeline_steps: tuple[Any, ...] | list[Any] | None = None,
        semantic_message: str | None = None,
        persisted_user_message_id: str | None = None,
        fresh_user_session: bool = False,
        stream_event_sink: TaskStreamEventSink | None = None,
        *,
        update_envelope_cache: bool = True,
        overflow_policy: PendingOverflowPolicy | str | None = None,
        idempotency_key: str | None = None,
        idempotency_fingerprint: str | None = None,
        deferred_input: DeferredUserInput | None = None,
        expected_running_task_id: str | None = None,
        preempt_by: str | None = None,
        model_override: str | None = None,
        client_tools: ClientTools | None = None,
        harness_binding: dict[str, Any] | None = None,
    ) -> TaskHandle:
        """Queue a turn for ``envelope.session_key``.

        ``model_override`` is the provider model for this turn alone, ahead of
        the session's and the agent's (``TaskRun.model_override``).

        ``no_memory_capture`` keeps the turn out of long-term memory. A child's
        turn is kept out as well when the turn that spawned it, or sent it this
        message, was.

        ``harness_binding`` is the sender of a turn on a coding-harness session
        (``TaskRun.harness_binding``). It is on the task's ledger row, so a
        message queued again after a restart keeps its sender.

        ``deferred_input`` writes the user message to the transcript later
        instead of before the call: when a running turn takes it (mode
        ``steer``, see ``agentos.engine.steering``) or, failing that, when the
        task starts its own turn. ``message`` is then the text to send.

        Mode ``preempt`` stops the turn running on the session and runs this
        one next, ahead of the turns already queued, which then run in the
        order they were queued (:meth:`preempt`). Mode ``interrupt`` cancels
        the queued turns as well.

        With *expected_running_task_id*, a ``preempt`` is for that turn alone:
        if it is no longer the one running, the task is queued as a follow-up
        and the handle says so (``mode_reason``). *preempt_by* names the
        session a ``preempt`` is for when the envelope does not (a parent's
        own task on its child carries no message between sessions).
        """
        if not self._admitting:
            raise TaskRuntimeNotAdmittingError()
        envelope = replace(
            envelope,
            agent_id=normalize_agent_id(envelope.agent_id),
            session_key=canonicalize_session_key(envelope.session_key),
        )
        if not no_memory_capture and run_kind in _CHILD_RUN_KINDS:
            caused_by = _child_task_cause(envelope)
            no_memory_capture = await self._task_skips_memory(caused_by) if caused_by else False
        queue_mode = mode or "followup"
        mode_reason: str | None = None
        if (
            queue_mode == PREEMPT_QUEUE_MODE
            and expected_running_task_id is not None
            and not self._is_the_running_turn(envelope.session_key, expected_running_task_id)
        ):
            queue_mode, mode_reason = "followup", TURN_CHANGED_REASON
        if queue_mode == "collect":
            collected = await self._try_collect(
                envelope=envelope,
                message=message,
                run_kind=run_kind,
                no_memory_capture=no_memory_capture,
            )
            if collected is not None:
                return collected
        if queue_mode == "interrupt":
            await self.cancel(
                session_key=envelope.session_key,
                source="queue_interrupt",
                reason="queue_mode_interrupt",
            )
        elif self._max_pending_per_session is not None:
            effective_policy = self._pending_overflow_policy
            if overflow_policy is not None:
                try:
                    effective_policy = PendingOverflowPolicy(overflow_policy)
                except ValueError as exc:
                    valid = ", ".join(member.value for member in PendingOverflowPolicy)
                    raise ValueError(f"overflow_policy must be one of {{{valid}}}") from exc
            await self._apply_overflow_policy(
                envelope.session_key,
                policy=effective_policy,
            )

        record = AgentTaskRecord(
            session_key=envelope.session_key,
            agent_id=envelope.agent_id,
            source_kind=envelope.source_kind.value,
            queue_mode=queue_mode,
            run_kind=run_kind,
            status=AgentTaskStatus.QUEUED,
            details={
                "source_name": envelope.source_name,
                "input_provenance": envelope.input_provenance,
                "no_memory_capture": no_memory_capture,
                # The root token stays in memory (``authority.stored_metadata``).
                "metadata": stored_metadata(envelope.metadata),
                "persisted_user_message_id": persisted_user_message_id,
                "fresh_user_session": fresh_user_session,
                # Who to answer, so a turn a restart cut short can be resumed.
                "route": route_snapshot(envelope),
            },
        )
        if (
            isinstance(record.details, dict)
            and peer_envelope.from_provenance(envelope.input_provenance) is not None
        ):
            record.details[PEER_MESSAGE_TEXT_KEY] = message
        if harness_binding is not None and isinstance(record.details, dict):
            record.details[HARNESS_BINDING_KEY] = dict(harness_binding)
        if deferred_input is not None and isinstance(record.details, dict):
            record.details["deferred_user_message"] = True
            record.details[DEFERRED_USER_TEXT_KEY] = message
        if idempotency_key and isinstance(record.details, dict):
            # On the task record, not the envelope: the cached envelope is
            # reused by later runtime sends, which must not inherit the key.
            # A retry after a restart finds the turn it already started here.
            record.details["idempotency_key"] = idempotency_key
            if idempotency_fingerprint:
                record.details["idempotency_fingerprint"] = idempotency_fingerprint
        await self._storage.create_agent_task(record)
        for listener in builtins.list(self._enqueue_listeners):
            try:
                listener(record)
            except Exception:  # noqa: BLE001 - a listener never blocks admission
                log.debug("task_runtime.enqueue_listener_failed", exc_info=True)
        runtime_task = _RuntimeTask(
            task_id=record.task_id,
            envelope=envelope,
            message=message,
            attachments=list(attachments or []),
            queue_mode=queue_mode,
            run_kind=run_kind,
            no_memory_capture=no_memory_capture,
            ingress_pipeline_steps=tuple(ingress_pipeline_steps or ()),
            semantic_message=semantic_message,
            persisted_user_message_id=persisted_user_message_id,
            fresh_user_session=fresh_user_session,
            model_override=model_override or None,
            client_tools=client_tools,
            harness_binding=dict(harness_binding) if harness_binding is not None else None,
            stream_event_sink=stream_event_sink,
            deferred_input=deferred_input,
            idempotency_key=idempotency_key or None,
        )
        if run_kind in _CHILD_RUN_KINDS:
            # A subagent or a coding harness: either one's result wakes its parent.
            self._note_owner_spawn(envelope)
        self._note_wake_unlock(record.task_id, envelope)
        async with self._state_lock:
            # A message arriving behind a turn that waits or runs may correct it
            # ("wait, no, keep dist"): what started that turn no longer speaks for
            # its sender, so nothing may be allowed on its strength alone.
            self._supersede_session_input(envelope.session_key)
            self._tasks[record.task_id] = runtime_task
            if (
                queue_mode == PREEMPT_QUEUE_MODE
                and expected_running_task_id is not None
                and not self._is_the_running_turn(envelope.session_key, expected_running_task_id)
            ):
                # The turn changed while the task was being recorded: nothing
                # is stopped for it and it does not go ahead of the queue.
                queue_mode = runtime_task.queue_mode = "followup"
                mode_reason = TURN_CHANGED_REASON
            if queue_mode == PREEMPT_QUEUE_MODE:
                # Before the running turn is stopped: whoever reaches the
                # session's turn from now on lets this task go first.
                self._preempt_pending.setdefault(envelope.session_key, set()).add(record.task_id)
            self._pending_by_session.setdefault(envelope.session_key, []).append(runtime_task)
            # Register session in per-agent RR deque (if not already).
            agent_id = envelope.agent_id
            session_key = envelope.session_key
            if agent_id not in self._agent_session_rr:
                self._agent_session_rr[agent_id] = deque()
                self._agent_active_sessions[agent_id] = set()
            active = self._agent_active_sessions[agent_id]
            rr = self._agent_session_rr[agent_id]
            if session_key not in active:
                active.add(session_key)
                rr.append(session_key)
            if update_envelope_cache:
                self._last_envelope_by_session[envelope.session_key] = envelope
            runtime_task.asyncio_task = asyncio.create_task(self._execute(runtime_task))
            runtime_task.asyncio_task.add_done_callback(
                functools.partial(self._finalize_unstarted, task=runtime_task)
            )
            _queue_depth = len(self._pending_by_session.get(envelope.session_key, []))
            _queue_position = _queue_depth
            _total_queue_depth = sum(len(v) for v in self._pending_by_session.values())
        _emit_metric(
            "agentos_queue_depth",
            value=_total_queue_depth,
            session_key=envelope.session_key,
        )
        await self._emit(
            envelope.session_key,
            "task.queued",
            {
                "task_id": record.task_id,
                "session_key": envelope.session_key,
                "queue_depth": _queue_depth,
                "queue_position": _queue_position,
            },
        )
        self._notify_changed("queued")
        if queue_mode == PREEMPT_QUEUE_MODE:
            await self.preempt(
                envelope.session_key,
                source=PREEMPT_CANCEL_SOURCE,
                reason=f"preempted_by:{record.task_id}",
                expected_task_id=expected_running_task_id,
                by_session_key=preempt_by or _sender_session_key(envelope),
            )
        return TaskHandle(
            task_id=record.task_id,
            session_key=envelope.session_key,
            status=AgentTaskStatus.QUEUED,
            mode_reason=mode_reason,
        )

    def _is_the_running_turn(self, session_key: str, task_id: str) -> bool:
        """Whether *task_id* is the turn running on *session_key* right now."""
        holder = self._turn_holders.get(canonicalize_session_key(session_key))
        return (
            holder is not None
            and holder.task_id == task_id
            and holder.started
            and not holder.terminal_emitted
            and not holder.turn_settled
            and holder.status not in TERMINAL_STATUSES
        )

    def set_turn_children_stopper(
        self, stopper: TurnChildrenStopper | None, *, note_stop: TurnStopNoter | None = None
    ) -> None:
        """Install what stops the children of a turn that is preempted.

        The gateway installs :func:`agentos.gateway.run_abort.stop_turn_children`
        bound to its session manager; without one a preempted turn's children
        are left to finish. *note_stop* is told who stops a turn just before
        :meth:`preempt` stops it (a coding harness records it on the turn).
        """
        self._turn_children_stopper = stopper
        self._turn_stop_noter = note_stop

    async def preempt(
        self,
        session_key: str,
        *,
        source: str = PREEMPT_CANCEL_SOURCE,
        reason: str | None = None,
        expected_task_id: str | None = None,
        by_session_key: str | None = None,
    ) -> str | None:
        """Stop the turn running on ``session_key``, and only that turn.

        The turns queued behind it are left alone and keep their order, unlike
        ``cancel(session_key=...)`` and the ``interrupt`` queue mode, which
        cancel them all. The turn is stopped the way :meth:`cancel` stops one
        (at its next checkpoint when it can, at once otherwise), and what it
        started -- its subagents, its harness children, everything under them
        -- is stopped with it: nobody is left to take their answer. Children
        an earlier turn left working are not touched.

        With *expected_task_id*, only that turn is stopped: the caller was
        found allowed to stop it, and no other. A different turn holding the
        session by now (the expected one ended while the caller was busy) is
        left alone.

        *by_session_key* is the session that asked. When it is the stopped
        turn's own parent, the turn ends as stopped by its parent
        (``PREEMPT_BY_PARENT_SOURCE``): recorded there, but the parent is not
        woken to be told what it just did.

        Returns the stopped turn's task id; ``None`` when no turn runs, the
        one that does is not the expected one, or it has already produced its
        answer and is only being recorded (its children are then its
        hand-off, and stay).
        """
        session_key = canonicalize_session_key(session_key)
        holder = self._turn_holders.get(session_key)
        if (
            holder is not None
            and expected_task_id is not None
            and holder.task_id != expected_task_id
        ):
            return None
        if (
            holder is None
            or holder.terminal_emitted
            or holder.turn_settled
            or holder.status in TERMINAL_STATUSES
        ):
            return None
        if not holder.started:
            # It holds the session's turn but is still waiting for a slot: a
            # queued message whose time came, maybe another sender's, and
            # nothing of it has run. It is not the turn to stop. With a
            # preempting message waiting it lets that one go first and runs
            # right after it; with none, nothing is stopped.
            if self._preempt_is_pending(session_key) and not holder.cancel_requested:
                holder.step_aside_requested = True
                waiting = holder.slot_wait
                if waiting is not None and not waiting.done():
                    waiting.cancel()
            return None
        parent = holder.envelope.metadata.get("parent_session_key")
        by_parent = (
            source == PREEMPT_CANCEL_SOURCE
            and bool(by_session_key)
            and isinstance(parent, str)
            and canonicalize_session_key(parent) == canonicalize_session_key(str(by_session_key))
        )
        if by_parent:
            source = PREEMPT_BY_PARENT_SOURCE
        if by_session_key:
            holder.stopped_by_session = canonicalize_session_key(str(by_session_key))
        noter = self._turn_stop_noter
        if noter is not None:
            try:
                noter(session_key, "agent" if by_parent else "session")
            except Exception:  # noqa: BLE001 - the turn is stopped either way
                log.debug("task_runtime.turn_stop_note_failed", exc_info=True)
        await self.cancel(task_id=holder.task_id, source=source, reason=reason or "preempted")
        stopper = self._turn_children_stopper
        if stopper is not None:
            try:
                await stopper(session_key, holder.task_id)
            except Exception:  # noqa: BLE001 - the turn is stopped either way
                log.warning(
                    "task_runtime.preempt_children_failed",
                    session_key=session_key,
                    task_id=holder.task_id,
                    exc_info=True,
                )
        return holder.task_id

    def child_session_keys_of_task(self, parent_task_id: str) -> builtins.list[str]:
        """Sessions with a live child run (subagent / ACP) turn *parent_task_id* spawned."""
        keys: builtins.list[str] = []
        for task in self._tasks.values():
            if task.status in TERMINAL_STATUSES or task.run_kind not in _CHILD_RUN_KINDS:
                continue
            if task.envelope.metadata.get("parent_task_id") != parent_task_id:
                continue
            if task.envelope.session_key not in keys:
                keys.append(task.envelope.session_key)
        return keys

    # -- the session's turn ---------------------------------------------------
    #
    # A session runs one task at a time: the one holding its execution lock.
    # Tasks take the lock in the order they were queued (the lock is fair),
    # with one exception. A preempting task runs next, ahead of the tasks
    # already waiting, and those then run in the order they were queued:
    #
    # * a task that reaches the turn while a preempting task is still to run
    #   steps aside (``_stepped_aside``, in arrival order) and gives the turn up;
    # * a task that gives the turn up hands it to the first task that stepped
    #   aside, unless a preempting task is still to run; the lock is released
    #   only when nobody stepped aside;
    # * a task that arrives through the lock while others stand aside joins
    #   them at the back, so it does not overtake them.
    #
    # With no preempting task none of this happens: take the lock, release it.

    def _preempt_is_pending(self, session_key: str) -> bool:
        return bool(self._preempt_pending.get(session_key))

    async def _enter_execution(
        self, task: _RuntimeTask, lock: asyncio.Lock, *, holding: bool = False
    ) -> None:
        """Wait for the session's turn. Returns holding ``lock``.

        With *holding*, the task already has the turn and gives it to a
        preempting message that arrived before it started
        (:meth:`_acquire_slot_in_turn`): it stands aside at the head of the
        line, where it was.
        """
        session_key = task.envelope.session_key
        if not holding:
            await lock.acquire()
        handed = holding
        task.holds_turn = True
        while True:
            if task.task_id in self._preempt_pending.get(session_key, ()):
                break
            if task.cancel_requested or task.terminal_emitted:
                # Only here to record its end: nothing to keep in order.
                break
            waiting = self._stepped_aside.get(session_key)
            if not self._preempt_is_pending(session_key) and (handed or not waiting):
                break
            entry = (task, asyncio.get_running_loop().create_future())
            if waiting is None:
                waiting = self._stepped_aside[session_key] = deque()
            self._stepped_aside_locks[session_key] = lock
            if handed:
                # It was first in line and still is.
                waiting.appendleft(entry)
            else:
                waiting.append(entry)
            task.holds_turn = False
            self._pass_execution(session_key, lock)
            try:
                await entry[1]
            except asyncio.CancelledError:
                if entry[1].done() and not entry[1].cancelled():
                    # Handed the turn in the instant it was cancelled.
                    self._pass_execution(session_key, lock)
                else:
                    self._forget_stepped_aside(session_key, entry)
                raise
            handed = True
            task.holds_turn = True
        self._clear_preempt_pending(task)
        self._turn_holders[session_key] = task

    def _leave_execution(self, task: _RuntimeTask, lock: asyncio.Lock) -> None:
        """Give the session's turn up: to whoever stepped aside, else to the lock."""
        session_key = task.envelope.session_key
        if self._turn_holders.get(session_key) is task:
            self._turn_holders.pop(session_key, None)
        if not task.holds_turn:
            # Cancelled while it stood aside: the turn is somebody else's.
            return
        task.holds_turn = False
        self._pass_execution(session_key, lock)

    def _pass_execution(self, session_key: str, lock: asyncio.Lock) -> None:
        """The caller holds ``lock`` and is done with it."""
        if not self._preempt_is_pending(session_key):
            waiting = self._stepped_aside.get(session_key)
            while waiting:
                _task, handover = waiting.popleft()
                if not waiting:
                    self._stepped_aside.pop(session_key, None)
                    self._stepped_aside_locks.pop(session_key, None)
                if not handover.done():
                    # The lock stays taken: it is theirs now.
                    handover.set_result(None)
                    return
        lock.release()

    def _forget_stepped_aside(
        self, session_key: str, entry: tuple[_RuntimeTask, asyncio.Future[None]]
    ) -> None:
        waiting = self._stepped_aside.get(session_key)
        if not waiting:
            return
        try:
            waiting.remove(entry)
        except ValueError:
            return
        if not waiting:
            self._stepped_aside.pop(session_key, None)
            self._stepped_aside_locks.pop(session_key, None)

    def _clear_preempt_pending(self, task: _RuntimeTask) -> None:
        """*task* took its turn or ended without one: nobody waits for it any more."""
        session_key = task.envelope.session_key
        pending = self._preempt_pending.get(session_key)
        if not pending or task.task_id not in pending:
            return
        pending.discard(task.task_id)
        if pending:
            return
        self._preempt_pending.pop(session_key, None)
        lock = self._stepped_aside_locks.get(session_key)
        if lock is None or lock.locked() or not self._stepped_aside.get(session_key):
            # Nobody stands aside, or the turn's holder will hand it on.
            return
        # The preempting task ended before it ran and the turn is free: take
        # it for the tasks that stepped aside, or they would wait forever.
        try:
            resume = asyncio.ensure_future(self._resume_stepped_aside(session_key, lock))
        except RuntimeError:
            return
        self._finalizers.add(resume)
        resume.add_done_callback(self._finalizers.discard)

    async def _resume_stepped_aside(self, session_key: str, lock: asyncio.Lock) -> None:
        await lock.acquire()
        self._pass_execution(session_key, lock)

    async def status(self, task_id: str) -> AgentTaskRecord:
        record = await self._storage.get_agent_task(task_id)
        if record is None:
            raise KeyError(f"Agent task not found: {task_id}")
        return cast(AgentTaskRecord, record)

    async def list(
        self,
        session_key: str | None = None,
        status: str | AgentTaskStatus | None = None,
        *,
        limit: int | None = None,
    ) -> list[AgentTaskRecord]:
        """The newest tasks (the store's default count, or *limit*), oldest first."""
        if session_key is not None:
            session_key = canonicalize_session_key(session_key)
        extra: dict[str, Any] = {} if limit is None else {"limit": limit}
        return cast(
            list[AgentTaskRecord],
            await self._storage.list_agent_tasks(
                session_key=session_key,
                status=status,
                newest_first=True,
                **extra,
            ),
        )

    async def list_finished(
        self,
        *,
        limit: int,
        exclude_run_kinds: Iterable[str] = (),
        only_run_kinds: Iterable[str] | None = None,
    ) -> builtins.list[AgentTaskRecord]:
        """The *limit* tasks that ended last, the latest first, in a read bounded
        by *limit* (``SessionStorage.list_finished_agent_tasks``); ``[]`` on a
        store without it."""
        reader = getattr(self._storage, "list_finished_agent_tasks", None)
        if not callable(reader):
            return []
        return cast(
            builtins.list[AgentTaskRecord],
            await reader(
                limit=limit, exclude_run_kinds=exclude_run_kinds, only_run_kinds=only_run_kinds
            ),
        )

    async def cancel(
        self,
        task_id: str | None = None,
        session_key: str | None = None,
        *,
        source: str | None = None,
        reason: str | None = None,
    ) -> int:
        if task_id is None and session_key is None:
            raise ValueError("task_id or session_key is required")
        if session_key is not None:
            session_key = canonicalize_session_key(session_key)
        async with self._state_lock:
            tasks = [
                task
                for task in self._tasks.values()
                if (task_id is None or task.task_id == task_id)
                and (session_key is None or task.envelope.session_key == session_key)
                and task.status not in TERMINAL_STATUSES
            ]
            for task in tasks:
                task.cancel_requested = True
                task.cancel_source = _clean_cancel_detail(source, "unknown")
                task.stop_signal.shutdown = False
                task.cancel_reason = _clean_cancel_detail(reason, "cancelled")
                if task.asyncio_task is None or task.asyncio_task.done() or task.turn_settled:
                    # Nothing left to stop: a settled turn only records its
                    # outcome, and cancelling that leaves waiters hanging.
                    continue
                signal = task.stop_signal
                if (
                    task.started
                    and self._cancel_grace_s > 0
                    and signal.accepts_abort
                    and not signal.in_tool_batch
                    # A second stop while the first one's grace runs is the
                    # user insisting: cancel now, not after another grace.
                    and not signal.aborted
                ):
                    # Cooperative first: an agent-loop turn that is streaming
                    # or between steps stops at its next checkpoint; cancel
                    # the task only if it does not. Anything else -- a tool
                    # batch, an ACP harness turn -- is cancelled at once.
                    task.stop_signal.request_abort(task.cancel_reason or "cancelled")
                    fallback = asyncio.create_task(self._cancel_after_grace(task))
                    self._cancel_fallbacks.add(fallback)
                    fallback.add_done_callback(self._cancel_fallbacks.discard)
                else:
                    task.asyncio_task.cancel()
        return len(tasks)

    async def _cancel_after_grace(self, task: _RuntimeTask) -> None:
        running = task.asyncio_task
        if running is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(running), timeout=self._cancel_grace_s)
        except TimeoutError:
            # Only a turn still running is cancelled: one that honoured the
            # abort near the deadline may be recording its outcome now, and a
            # cancel there would skip ``done`` (waiters hang) or cut the
            # subagent announce short.
            if not running.done() and not task.turn_settled:
                running.cancel()
        except BaseException:  # noqa: BLE001 - the task's own outcome is not ours to raise
            return

    async def send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None = None,
        stream_event_sink: TaskStreamEventSink | None = None,
        *,
        idempotency_key: str | None = None,
        authority: ToolAuthority | None = None,
        origin_task_id: str | None = None,
        mode: str = "followup",
        deferred_input: DeferredUserInput | None = None,
        expected_running_task_id: str | None = None,
        owner_turn_id: str | None = None,
        console_route: RouteEnvelope | None = None,
        harness_binding: dict[str, Any] | None = None,
    ) -> TaskHandle:
        """Queue a turn on *session_key*: a follow-up, unless *mode* says otherwise.

        *mode* is ``followup``, ``steer`` (the running turn takes the message
        at its next checkpoint if it may, :func:`peer_may_steer`; else it
        waits and runs as its own turn) or ``preempt`` (the running turn is
        stopped and this one runs next, see :meth:`preempt`). The caller has
        decided the sender may ask for it
        (:mod:`agentos.session_messaging.queue_modes`). A ``steer`` send
        gives *deferred_input*, which writes the message's user row when it
        is taken or when its own turn starts. A ``preempt`` send gives
        *expected_running_task_id*, the turn its sender was found allowed to
        stop: when another turn runs by the time this one is queued, nothing
        is stopped and the message waits its turn as a follow-up
        (``TaskHandle.mode_reason``).

        With *idempotency_key*, a task of the session already carrying that
        key (queued, running or recorded in the ledger) is returned instead,
        marked ``deduplicated``: a retried send does not run the turn twice.

        *authority* is the sending context's tool authority. The queued turn
        is clipped to it -- tools and elevation -- whatever the target
        session's own route would grant (see :mod:`agentos.tools.authority`).

        *origin_task_id* names the turn this one is a consequence of (a
        subagent or background-command wake wakes its parent's session): with
        no explicit *authority*, the turn takes the ceiling that turn ran
        under, from memory or the task ledger, so a wake never runs with more
        than the turn that caused it. A turn without a ceiling adds none.
        When that turn was a subagent's run on this same session (a team
        coordinator that yielded to children of its own), the queued turn
        continues it as the subagent it is, on its spawn route: its end is
        reported to the coordinator's own parent like the first turn's would
        have been (:meth:`_continued_child_route`).

        A turn caused by one that belongs to an exchange between sessions
        belongs to it too, at the same depth (:meth:`_task_exchange`): a
        message sent from the wake counts against that exchange's limits.

        *owner_turn_id* names the turn this one answers or continues without
        being its wake (the reply to a request it sent, the next turn of its
        goal); *console_route* is a console route the request for this turn
        came in on, when no turn stands behind it (``/goal`` typed at the
        console). When that turn, or that route, is yours at the console, the
        queued turn is built from its route and ceiling as a wake of your own
        chain is (:meth:`_owner_spawn`, :meth:`_owner_route`); for anyone
        else's, and after a restart, neither changes anything. They never
        widen *authority*: a ceiling given with them still bounds the turn,
        and one that carries no console root keeps the bare route.

        *harness_binding* is the sender of a turn on a coding-harness session
        (:meth:`enqueue`). Without one, a turn that *origin_task_id* or
        *owner_turn_id* caused on its own session keeps that turn's. A turn
        either of them caused also skips memory capture when that turn did.
        """
        if mode not in ("followup", STEER_QUEUE_MODE, PREEMPT_QUEUE_MODE):
            raise ValueError(f"send mode must be followup, steer or preempt (got {mode!r})")
        if (mode == STEER_QUEUE_MODE) != (deferred_input is not None):
            raise ValueError("a steer send, and only a steer send, gives deferred_input")
        session_key = canonicalize_session_key(session_key)
        child_route: RouteEnvelope | None = None
        owner_route: RouteEnvelope | None = None
        exchange = await self._task_exchange(origin_task_id) if origin_task_id else None
        caused_by = origin_task_id or owner_turn_id
        if harness_binding is None and caused_by:
            harness_binding = await self._task_harness_binding(caused_by, session_key)
        no_memory_capture = await self._task_skips_memory(caused_by) if caused_by else False
        wake_unlock: UnlockRef | None = None
        if authority is None and origin_task_id:
            authority = await self._task_ceiling(origin_task_id)
            # A wake of a turn that followed a browser chat's unlock follows it too.
            authority, wake_unlock = self._wake_follows(origin_task_id, authority)
            child_route = await self._continued_child_route(
                session_key, origin_task_id, authority=authority
            )
            if child_route is None:
                owner_route, authority = self._owner_spawn(session_key, origin_task_id, authority)
        if child_route is None and owner_route is None:
            if owner_turn_id:
                owner_route, authority = self._owner_spawn(session_key, owner_turn_id, authority)
            elif console_route is not None:
                owner_route, authority = self._owner_route(session_key, console_route, authority)
        if idempotency_key is None:
            if child_route is not None:
                return await self._send_as_child(
                    child_route,
                    message,
                    provenance,
                    stream_event_sink,
                    exchange=exchange,
                    no_memory_capture=no_memory_capture,
                )
            return await self._send(
                session_key,
                message,
                provenance,
                stream_event_sink,
                authority=authority,
                owner_route=owner_route,
                exchange=exchange,
                mode=mode,
                expected_running_task_id=expected_running_task_id,
                deferred_input=deferred_input,
                wake_unlock=wake_unlock,
                harness_binding=harness_binding,
                no_memory_capture=no_memory_capture,
            )
        async with self._idempotent_send_lock:
            existing = await self._task_with_idempotency_key(session_key, idempotency_key)
            if existing is not None:
                return existing
            if child_route is not None:
                return await self._send_as_child(
                    child_route,
                    message,
                    provenance,
                    stream_event_sink,
                    idempotency_key=idempotency_key,
                    exchange=exchange,
                    no_memory_capture=no_memory_capture,
                )
            return await self._send(
                session_key,
                message,
                provenance,
                stream_event_sink,
                idempotency_key=idempotency_key,
                authority=authority,
                owner_route=owner_route,
                exchange=exchange,
                mode=mode,
                expected_running_task_id=expected_running_task_id,
                deferred_input=deferred_input,
                wake_unlock=wake_unlock,
                harness_binding=harness_binding,
                no_memory_capture=no_memory_capture,
            )

    def _note_wake_unlock(self, task_id: str, envelope: RouteEnvelope) -> None:
        """Remember the unlock the wake of task *task_id* follows, when it follows one.

        A turn that follows a browser chat's unlock (the browser's own turn, its
        subagents, a wake that follows) has the wake its children send back follow
        it too (``authority.wake_unlock``). Its token is never stored, so the wake,
        queued once the turn ended and its ceiling is read from the ledger, would
        otherwise run locked. Any other turn records nothing.
        """
        ref = route_wake_unlock(envelope)
        if ref is None:
            return
        self._wake_unlocks[task_id] = ref
        self._wake_unlocks.move_to_end(task_id)
        while len(self._wake_unlocks) > _WAKE_UNLOCKS_MAX:
            self._wake_unlocks.popitem(last=False)

    def _wake_follows(
        self, origin_task_id: str, authority: ToolAuthority | None
    ) -> tuple[ToolAuthority | None, UnlockRef | None]:
        """*authority* for the wake of *origin_task_id*, with the unlock it follows.

        The token goes back in the ceiling, held to the bound :meth:`_note_wake_unlock`
        recorded, and the ref is what the wake's route carries. ``(authority, None)``
        unchanged when the turn followed no unlock or had no ceiling.
        """
        ref = self._wake_unlocks.get(origin_task_id)
        if ref is None or authority is None:
            return authority, None
        return replace(authority, unlock=ref.token, unlock_elevated=ref.elevated), ref

    def _note_owner_spawn(self, child: RouteEnvelope) -> None:
        """Remember the console turn that spawned child route *child*, when it is yours.

        *child* is the route of a subagent or of an ACP coding harness (both are
        queued on a subagent route). It carries the ceiling captured from the turn
        that spawned it. When that turn runs on a console session (Web, desktop or
        CLI) and the ceiling holds a live console root (``authority.ceiling_root``:
        the turn was your own, or itself a wake of a chain you started), the wake
        that later resumes the session is built from the turn's route and that
        ceiling (:meth:`_owner_spawn`) instead of a bare system route. Work anyone
        else spawned records nothing.
        """
        parent_task_id = child.metadata.get("parent_task_id")
        parent = self._tasks.get(parent_task_id) if isinstance(parent_task_id, str) else None
        if parent is None or parent.run_kind == run_kinds.SUBAGENT:
            return
        if parent.envelope.source_kind not in (SourceKind.WEB, SourceKind.CLI):
            return
        ceiling = authority_from_metadata(child.metadata)
        if ceiling is None or ceiling.session_key != parent.envelope.session_key:
            return
        if ceiling_root(ceiling) != CONSOLE_ROOT:
            return
        self._owner_spawns[parent.task_id] = (without_operator_origin(parent.envelope), ceiling)
        self._owner_spawns.move_to_end(parent.task_id)
        while len(self._owner_spawns) > _OWNER_SPAWNS_MAX:
            self._owner_spawns.popitem(last=False)

    def _owner_spawn(
        self, session_key: str, origin_task_id: str, authority: ToolAuthority | None
    ) -> tuple[RouteEnvelope | None, ToolAuthority | None]:
        """The route and ceiling for a wake of *origin_task_id*, a console turn of yours.

        ``(None, authority)`` unchanged for any other turn, and once the root is
        gone (a restart, an evicted token). The ceiling is the turn's own when it
        had one, else the one its subagents were given: what the turn itself had.
        """
        noted = self._owner_spawns.get(origin_task_id)
        if noted is None or noted[0].session_key != session_key:
            return None, authority
        ceiling = authority or noted[1]
        if ceiling_root(ceiling) != CONSOLE_ROOT:
            return None, authority
        return noted[0], ceiling

    def set_owner_standing(self, standing: OwnerStanding | None) -> None:
        """Have *standing* say which console routes are yours, and with what ceiling.

        It is given a turn's route and returns the ceiling work that turn
        starts would carry when the turn is yours at the console (it holds a
        live console root), else ``None``. The gateway builds it from the same
        context a turn on that route runs with. Without one, only turns that
        spawned a child are remembered (:meth:`_note_owner_spawn`).
        """
        self._owner_standing = standing

    def _standing_of(self, route: RouteEnvelope) -> ToolAuthority | None:
        """*route*'s ceiling when it is a console route of yours, else ``None``."""
        if self._owner_standing is None:
            return None
        if route.source_kind not in (SourceKind.WEB, SourceKind.CLI):
            return None
        try:
            ceiling = self._owner_standing(route)
        except Exception:  # noqa: BLE001 - unreadable: nobody's, the bare route as before
            log.debug("task_runtime.owner_standing_failed", exc_info=True)
            return None
        if ceiling is None or ceiling.session_key != route.session_key:
            return None
        return ceiling if ceiling_root(ceiling) == CONSOLE_ROOT else None

    def _note_owner_turn_end(self, task: _RuntimeTask) -> None:
        """Remember *task* as it ends, when it was a console turn of yours.

        What follows from such a turn after it ended, without being the wake of
        a child it spawned (the reply to a request it sent another session, the
        next turn of the session's goal), is then built from its route and the
        ceiling its own work would have carried, like that wake
        (:meth:`_owner_spawn`). A turn already remembered for a child keeps the
        ceiling that child was given. A subagent's or harness's run, and a turn
        anyone else started, records nothing.
        """
        if task.run_kind in _CHILD_RUN_KINDS or task.task_id in self._owner_spawns:
            return
        ceiling = self._standing_of(task.envelope)
        if ceiling is None:
            return
        self._owner_spawns[task.task_id] = (without_operator_origin(task.envelope), ceiling)
        while len(self._owner_spawns) > _OWNER_SPAWNS_MAX:
            self._owner_spawns.popitem(last=False)

    def _owner_route(
        self, session_key: str, route: RouteEnvelope, authority: ToolAuthority | None
    ) -> tuple[RouteEnvelope | None, ToolAuthority | None]:
        """The route and ceiling for a turn asked for on console route *route*.

        As :meth:`_owner_spawn`, for a request no turn stands behind:
        ``(None, authority)`` unchanged unless *route* is a console route of
        yours on *session_key* and the ceiling to run under still holds a
        console root.
        """
        if canonicalize_session_key(route.session_key) != session_key:
            return None, authority
        noted = self._standing_of(route)
        if noted is None:
            return None, authority
        ceiling = authority or noted
        if ceiling_root(ceiling) != CONSOLE_ROOT:
            return None, authority
        return without_operator_origin(route), ceiling

    async def _continued_child_route(
        self,
        session_key: str,
        origin_task_id: str,
        *,
        authority: ToolAuthority | None,
    ) -> RouteEnvelope | None:
        """The spawn route of the subagent run *origin_task_id*, when it ran on *session_key*.

        ``None`` for any other turn, and for a child under a scheduled run
        (its parent collects inline and is never told twice). Read from the
        live task, else from the ledger row (the task may have finished, or
        the gateway restarted).
        """
        live = self._tasks.get(origin_task_id)
        if live is not None:
            run_kind = live.run_kind
            origin_session_key = live.envelope.session_key
            agent_id: str | None = live.envelope.agent_id
            metadata: Any = live.envelope.metadata
        else:
            row = await self._storage.get_agent_task(origin_task_id)
            if row is None:
                return None
            run_kind = str(getattr(row, "run_kind", "") or "")
            origin_session_key = str(getattr(row, "session_key", "") or "")
            agent_id = getattr(row, "agent_id", None)
            details = getattr(row, "details", None)
            metadata = details.get("metadata") if isinstance(details, dict) else None
        if run_kind != run_kinds.SUBAGENT or not isinstance(metadata, dict):
            return None
        if canonicalize_session_key(origin_session_key) != session_key:
            return None
        parent_session_key = metadata.get("parent_session_key")
        if not isinstance(parent_session_key, str) or not parent_session_key:
            return None
        if metadata.get(PARENT_COLLECTS_METADATA_KEY) is True:
            return None
        parent_task_id = metadata.get("parent_task_id")
        run_id = metadata.get("run_id")
        try:
            spawn_depth = int(metadata.get("spawn_depth") or 0)
        except (TypeError, ValueError):
            spawn_depth = 0
        return build_subagent_route_envelope(
            session_key=session_key,
            parent_session_key=parent_session_key,
            agent_id=agent_id,
            run_id=run_id if isinstance(run_id, str) else None,
            parent_task_id=parent_task_id if isinstance(parent_task_id, str) else None,
            spawn_depth=spawn_depth,
            origin="subagent_wake",
            authority=authority,
        )

    async def _subagent_session_route(self, session_key: str) -> RouteEnvelope | None:
        """The spawn route of subagent session *session_key*, rebuilt from the ledger.

        While the session has work queued or running, a turn sent to it runs on
        the route cached from its spawn. Once that work ends the cache is
        dropped, and a later message (its parent's follow-up, a peer's) would
        run on a bare ``SYSTEM`` route: no longer a subagent turn, so neither
        the chain's elevation nor the subagent tool policy, and a strict
        workspace. This gives the same route back from the newest subagent run
        on the session, ceiling included (its root only while the token is
        still in memory), so the turn is the one it would have been while the
        session was busy.

        One-time fields of the spawn (its attempt) are not carried over: the
        turn is queued as a plain follow-up, not a new delegated run. ``None``
        for a session no subagent run is on record for (ACP children have their
        own path), for any session whose key is not a subagent's (the ledger is
        not read), or when the ledger cannot be read. The newest subagent run is
        found however many follow-ups the session ran since (filtered in SQL).
        """
        if not is_subagent_key(session_key):
            return None
        try:
            row = await self._storage.latest_agent_task(
                session_key, run_kinds=(run_kinds.SUBAGENT,)
            )
        except Exception:  # noqa: BLE001 - no ledger: the bare route, as before
            log.debug("task_runtime.subagent_route_lookup_failed", exc_info=True)
            return None
        if row is None:
            return None
        details = getattr(row, "details", None)
        metadata = details.get("metadata") if isinstance(details, dict) else None
        if not isinstance(metadata, dict):
            return None
        parent_session_key = metadata.get("parent_session_key")
        if not isinstance(parent_session_key, str) or not parent_session_key:
            return None
        parent_task_id = metadata.get("parent_task_id")
        run_id = metadata.get("run_id")
        origin = metadata.get("origin")
        try:
            spawn_depth = int(metadata.get("spawn_depth") or 0)
        except (TypeError, ValueError):
            spawn_depth = 0
        return build_subagent_route_envelope(
            session_key=session_key,
            parent_session_key=parent_session_key,
            agent_id=getattr(row, "agent_id", None),
            run_id=run_id if isinstance(run_id, str) else None,
            parent_task_id=parent_task_id if isinstance(parent_task_id, str) else None,
            spawn_depth=spawn_depth,
            origin=origin if isinstance(origin, str) and origin else "sessions_spawn",
            authority=authority_from_stored_metadata(metadata),
            parent_collects=metadata.get(PARENT_COLLECTS_METADATA_KEY) is True,
        )

    async def _send_as_child(
        self,
        route: RouteEnvelope,
        message: str,
        provenance: dict[str, Any] | None,
        stream_event_sink: TaskStreamEventSink | None,
        *,
        idempotency_key: str | None = None,
        exchange: dict[str, Any] | None = None,
        no_memory_capture: bool = False,
    ) -> TaskHandle:
        envelope = replace(route, input_provenance=provenance or route.input_provenance)
        envelope = _in_exchange(envelope, exchange)
        return await self.enqueue(
            envelope,
            message,
            mode="followup",
            run_kind=run_kinds.SUBAGENT,
            no_memory_capture=no_memory_capture,
            stream_event_sink=stream_event_sink,
            update_envelope_cache=False,
            idempotency_key=idempotency_key,
        )

    def set_turn_end_listener(self, listener: TurnEndListener | None) -> None:
        """Have *listener* told of every turn's end (see :data:`TurnEndListener`)."""
        self._turn_end_listener = listener

    @property
    def turn_ends_in_flight(self) -> int:
        """How many turns are ending right now (see :meth:`wait_turn_ends`)."""
        return self._turn_ends_in_flight

    async def wait_turn_ends(self) -> None:
        """Wait until no turn is in the middle of ending.

        A turn that ended is off the task table before everything its end
        owes has been done: its terminal frame, its parent's wake, and the
        end-of-turn listener, which may still be reading and writing storage
        (a reply to the session that asked). This returns once all of that
        has returned for every turn that had begun to end. Turns that are
        still queued or running are not waited for.
        """
        await self._turn_ends_done.wait()

    async def _notify_turn_end(
        self, task: _RuntimeTask, status: AgentTaskStatus, *, reason: str | None
    ) -> None:
        if self._turn_end_listener is None:
            return
        try:
            await self._turn_end_listener(
                task.task_id,
                task.envelope.session_key,
                task.envelope.input_provenance,
                status.value,
                reason,
            )
        except Exception:
            # What the listener owes (a reply to a requesting session) stays
            # recorded; the boot reconcile settles it.
            log.warning(
                "task_runtime.turn_end_listener_failed", task_id=task.task_id, exc_info=True
            )

    async def task_input_provenance(self, task_id: str) -> dict[str, Any] | None:
        """What the task *task_id* was queued with (its input's provenance), if on record."""
        live = self._tasks.get(task_id)
        if live is not None:
            provenance: Any = live.envelope.input_provenance
        else:
            row = await self._storage.get_agent_task(task_id)
            details = getattr(row, "details", None)
            provenance = details.get("input_provenance") if isinstance(details, dict) else None
        return dict(provenance) if isinstance(provenance, dict) else None

    async def task_ceiling(self, task_id: str) -> ToolAuthority | None:
        """The authority ceiling the turn *task_id* ran under; ``None`` when it had none.

        Raises ``LookupError`` when no such turn is on record (never one, or
        its ledger row is gone): the caller must not take that for "no
        ceiling".
        """
        if task_id not in self._tasks and await self._storage.get_agent_task(task_id) is None:
            raise LookupError(f"no turn {task_id!r} on record")
        return await self._task_ceiling(task_id)

    async def _task_ceiling(self, task_id: str) -> ToolAuthority | None:
        """The authority ceiling task *task_id* ran under, if it had one.

        Read from the live task's route metadata, else from the ledger row's
        stored metadata (the task may have finished, or the gateway restarted).
        """
        live = self._tasks.get(task_id)
        if live is not None:
            return authority_from_metadata(live.envelope.metadata)
        # A ledger error propagates: the wake is retried (outbox) rather than
        # sent without the ceiling it may owe.
        row = await self._storage.get_agent_task(task_id)
        details = getattr(row, "details", None)
        if not isinstance(details, dict):
            return None
        return authority_from_stored_metadata(details.get("metadata"))

    async def _task_skips_memory(self, task_id: str) -> bool:
        """Whether the turn *task_id* was queued to leave nothing in long-term memory.

        Read as :meth:`_task_ceiling` reads the ceiling, a ledger error included.
        """
        live = self._tasks.get(task_id)
        if live is not None:
            return live.no_memory_capture
        row = await self._storage.get_agent_task(task_id)
        details = getattr(row, "details", None)
        return isinstance(details, dict) and details.get("no_memory_capture") is True

    async def _task_harness_binding(self, task_id: str, session_key: str) -> dict[str, Any] | None:
        """Who queued the harness turn *task_id*, when it ran on *session_key*.

        Read as :meth:`_task_ceiling` reads the ceiling, a ledger error included.
        """
        live = self._tasks.get(task_id)
        if live is not None:
            ran_on, binding = live.envelope.session_key, live.harness_binding
        else:
            row = await self._storage.get_agent_task(task_id)
            ran_on = str(getattr(row, "session_key", "") or "")
            binding = harness_binding_of(row)
        if binding is None or canonicalize_session_key(ran_on) != session_key:
            return None
        return binding

    async def _task_exchange(self, task_id: str) -> dict[str, Any] | None:
        """The exchange between sessions the turn *task_id* belongs to, as route metadata.

        ``None`` when it is in none, or is on no record. Read from the live
        task, else from the ledger row (as :meth:`_task_ceiling`).
        """
        live = self._tasks.get(task_id)
        if live is not None:
            if live.joined_exchange is not None:
                return peer_envelope.exchange_metadata(*live.joined_exchange)
            provenance: Any = live.envelope.input_provenance
            metadata: Any = live.envelope.metadata
        else:
            row = await self._storage.get_agent_task(task_id)
            details = getattr(row, "details", None)
            if not isinstance(details, dict):
                return None
            provenance = details.get("input_provenance")
            metadata = details.get("metadata")
        found = peer_envelope.exchange_of(provenance, metadata)
        return peer_envelope.exchange_metadata(*found) if found is not None else None

    async def _send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None,
        stream_event_sink: TaskStreamEventSink | None,
        *,
        idempotency_key: str | None = None,
        authority: ToolAuthority | None = None,
        owner_route: RouteEnvelope | None = None,
        exchange: dict[str, Any] | None = None,
        mode: str = "followup",
        deferred_input: DeferredUserInput | None = None,
        expected_running_task_id: str | None = None,
        wake_unlock: UnlockRef | None = None,
        harness_binding: dict[str, Any] | None = None,
        no_memory_capture: bool = False,
    ) -> TaskHandle:
        cached = self._last_envelope_by_session.get(session_key)
        if cached is not None:
            # A turn the runtime sends is derived work, never the operator's own.
            cached = without_operator_origin(cached)
            # ... and is in the exchange of the turn that caused it (*exchange*),
            # not in whichever one the session's last route was in.
            cached = _in_exchange(cached, exchange)
        if authority is not None:
            # Built from the target's route (reply target, channel admission)
            # but not its authority: the cached envelope's elevation is the
            # target's, and the sender's ceiling narrows any it already had.
            # An idle console session of yours is woken on the route of the
            # turn that started the work (``_owner_spawn``); an idle subagent
            # session on its spawn route, as while it was busy
            # (``_subagent_session_route``).
            spawn_route = (
                await self._subagent_session_route(session_key)
                if cached is None and owner_route is None
                else None
            )
            base = (
                cached
                or owner_route
                or spawn_route
                or RouteEnvelope(
                    source_kind=SourceKind.SYSTEM,
                    source_name="task_runtime",
                    agent_id=parse_agent_id(session_key),
                    session_key=session_key,
                )
            )
            if authority.caller_kind == API_REQUESTER:
                if base.source_kind is not SourceKind.SUBAGENT:
                    # A route someone else's turn left on a subagent session (you
                    # wrote to it in the console) is not the child's own.
                    base = await self._subagent_session_route(session_key) or base
                base = _api_derived_route(base)
            metadata = {key: value for key, value in base.metadata.items() if key != "elevated"}
            metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(
                narrow_authority(authority, authority_from_metadata(base.metadata))
            )
            bound = replace(
                base,
                metadata=metadata,
                input_provenance=provenance or base.input_provenance or {"kind": "runtime_send"},
            )
            if wake_unlock is not None:
                # A wake of a turn that followed a browser chat's unlock: its route
                # carries the ref (``authority.wake_unlock``) on a copy of the state.
                bound = replace(
                    bound, runtime_state=replace(bound.runtime_state, unlock=wake_unlock)
                )
            bound = _in_exchange(bound, exchange)
            return await self.enqueue(
                bound,
                message,
                mode=mode,
                no_memory_capture=no_memory_capture,
                expected_running_task_id=expected_running_task_id,
                deferred_input=deferred_input,
                stream_event_sink=stream_event_sink,
                update_envelope_cache=False,
                idempotency_key=idempotency_key,
                harness_binding=harness_binding,
            )
        if cached is None:
            envelope = RouteEnvelope(
                source_kind=SourceKind.SYSTEM,
                source_name="task_runtime",
                agent_id=parse_agent_id(session_key),
                session_key=session_key,
                input_provenance=provenance or {"kind": "runtime_send"},
            )
            envelope = _in_exchange(envelope, exchange)
            return await self.enqueue(
                envelope,
                message,
                mode=mode,
                no_memory_capture=no_memory_capture,
                expected_running_task_id=expected_running_task_id,
                deferred_input=deferred_input,
                stream_event_sink=stream_event_sink,
                # A provenance the caller gave is this one turn's (see below):
                # cached, the session's next plain send would carry it again,
                # a peer's envelope and its idempotency key included.
                update_envelope_cache=provenance is None,
                idempotency_key=idempotency_key,
                harness_binding=harness_binding,
            )
        if provenance is None:
            return await self.enqueue(
                cached,
                message,
                mode=mode,
                no_memory_capture=no_memory_capture,
                expected_running_task_id=expected_running_task_id,
                deferred_input=deferred_input,
                stream_event_sink=stream_event_sink,
                idempotency_key=idempotency_key,
                harness_binding=harness_binding,
            )
        # Caller-provided provenance is a one-shot override: build an
        # ephemeral envelope from the cached metadata but with this
        # provenance, and skip writing it back to the cache so subsequent
        # ``send(provenance=None)`` calls fall back to the original cached
        # provenance instead of inheriting the override.
        ephemeral = replace(cached, input_provenance=provenance)
        return await self.enqueue(
            ephemeral,
            message,
            mode=mode,
            no_memory_capture=no_memory_capture,
            expected_running_task_id=expected_running_task_id,
            deferred_input=deferred_input,
            stream_event_sink=stream_event_sink,
            update_envelope_cache=False,
            idempotency_key=idempotency_key,
            harness_binding=harness_binding,
        )

    async def task_with_idempotency_key(self, session_key: str, key: str) -> TaskHandle | None:
        """The task of *session_key* queued with *key* (live or in the ledger), if any."""
        return await self._task_with_idempotency_key(canonicalize_session_key(session_key), key)

    async def _task_with_idempotency_key(self, session_key: str, key: str) -> TaskHandle | None:
        for task in self._tasks.values():
            if task.envelope.session_key == session_key and task.idempotency_key == key:
                return TaskHandle(
                    task_id=task.task_id,
                    session_key=session_key,
                    status=task.status,
                    deduplicated=True,
                )
        try:
            rows = await self._storage.list_agent_tasks(
                session_key=session_key,
                limit=_IDEMPOTENCY_SCAN_LIMIT,
                newest_first=True,
            )
        except Exception:  # noqa: BLE001 - no ledger lookup: send as usual
            log.debug("task_runtime.idempotency_lookup_failed", exc_info=True)
            return None
        for row in reversed(builtins.list(rows or [])):
            details = getattr(row, "details", None)
            if isinstance(details, dict) and details.get("idempotency_key") == key:
                try:
                    status = AgentTaskStatus(getattr(row, "status", AgentTaskStatus.QUEUED))
                except ValueError:
                    status = AgentTaskStatus.QUEUED
                return TaskHandle(
                    task_id=str(row.task_id),
                    session_key=session_key,
                    status=status,
                    deduplicated=True,
                )
        return None

    async def wait(self, task_id: str, timeout: float | None = None) -> AgentTaskRecord:
        runtime_task = self._tasks.get(task_id)
        if runtime_task is None:
            return await self.status(task_id)
        await asyncio.wait_for(runtime_task.done.wait(), timeout=timeout)
        return await self.status(task_id)

    async def wait_reported(self, task_id: str, timeout: float | None = None) -> bool:
        """Wait until the ended run *task_id* has been reported to its parent.

        :meth:`wait` returns when the run's end is persisted; a child run's
        report (the terminal listener) is made after that. ``False`` when
        *timeout* ran out first. A run this runtime does not hold has
        nothing left to report.
        """
        runtime_task = self._tasks.get(task_id)
        reported = runtime_task.reported if runtime_task else self._reporting.get(task_id)
        if reported is None:
            return True
        try:
            await asyncio.wait_for(reported.wait(), timeout=timeout)
        except TimeoutError:
            return False
        return True

    async def wait_inline(
        self,
        task_id: str,
        *,
        waiter_task_id: str | None,
        timeout: float | None = None,
    ) -> AgentTaskRecord:
        """:meth:`wait` for *task_id* from inside the running turn *waiter_task_id*.

        The waiting turn holds no slot while it waits. It gives its slot back
        here and, before this returns (the awaited task ended, or *timeout*
        ran out and ``TimeoutError`` is raised), takes one back in the same
        pool, ahead of queued turns. A turn blocked on its child
        (``sessions_yield(session_key=...)``) that kept its slot made a chain
        of such waits hold one slot per level, and a few chains filled both
        pools while the deepest children waited for a slot nothing freed
        until the waits timed out.

        Anything else (no such running turn, the task already ended) is a
        plain :meth:`wait`.
        """
        target = self._tasks.get(task_id)
        waiter = self._tasks.get(waiter_task_id) if waiter_task_id else None
        if (
            target is None
            or target.done.is_set()
            or waiter is None
            or waiter is target
            or not waiter.acquired_slot
            or waiter.parked
            or waiter.turn_settled
        ):
            return await self.wait(task_id, timeout=timeout)
        self._park(waiter, task_id)
        try:
            await self._notify_slot_change()
            await asyncio.wait_for(target.done.wait(), timeout=timeout)
        except asyncio.CancelledError:
            self._unpark_on_cancel(waiter, task_id)
            raise
        except TimeoutError:
            await self._unpark(waiter, task_id)
            raise
        await self._unpark(waiter, task_id)
        return await self.status(task_id)

    def sessions_awaited_inline_by(self, session_key: str) -> set[str]:
        """The sessions a turn of *session_key* is waiting for inside itself, right now.

        A turn parked in :meth:`wait_inline` waits on the task it named, and,
        when it is a parent waiting for the children it spawned
        (``sessions_yield`` of a turn that cannot be woken), on every one of
        them still at work: it goes from one to the next. A session that waits
        for an answer from *session_key* meanwhile would wait on a turn that
        waits on it (``ReplyRouter.would_wait_in_a_circle``).
        """
        key = canonicalize_session_key(session_key)
        parked = {
            task.task_id
            for task in self._tasks.values()
            if task.parked
            and task.envelope.session_key == key
            and task.status not in TERMINAL_STATUSES
        }
        if not parked:
            return set()
        awaited: set[str] = set()
        for target_id, waiters in self._inline_waiters.items():
            target = self._tasks.get(target_id)
            if target is not None and waiters & parked:
                awaited.add(target.envelope.session_key)
        for task in self._tasks.values():
            if (
                task.status not in TERMINAL_STATUSES
                and task.envelope.metadata.get("parent_task_id") in parked
            ):
                awaited.add(task.envelope.session_key)
        awaited.discard(key)
        return awaited

    def _park(self, task: _RuntimeTask, target_id: str) -> None:
        """Give *task*'s slot back while it waits on *target_id*.

        Synchronous, so a cancel cannot land between the counters and the
        flag. The turn keeps its place in its parent's lane
        (``_parent_in_flight``) and stays alive for its own children's
        nested-first admission (``_parent_run_alive``).
        """
        task.parked = True
        self._parked_turns += 1
        self._inline_waiters.setdefault(target_id, set()).add(task.task_id)
        if task.nested_slot:
            self._nested_in_flight = max(0, self._nested_in_flight - 1)
        else:
            self._global_in_flight = max(0, self._global_in_flight - 1)
        log.debug(
            "task_runtime.inline_wait_parked",
            task_id=task.task_id,
            waits_on=target_id,
            nested=task.nested_slot,
        )

    async def _unpark(self, task: _RuntimeTask, target_id: str) -> None:
        """Take a slot back for the parked *task*, before any queued turn."""
        self._drop_inline_waiter(task, target_id)
        if not task.parked:
            return
        self._reserve_resume_slot(task)
        cond = self._ensure_fair_cond()
        try:
            async with cond:
                while not self._resume_slot_free(task):
                    await cond.wait()
                self._take_back_slot(task)
        except asyncio.CancelledError:
            self._unpark_on_cancel(task, target_id)
            raise

    def _unpark_on_cancel(self, task: _RuntimeTask, target_id: str) -> None:
        """Settle a parked *task* whose wait was cancelled, without waiting."""
        self._drop_inline_waiter(task, target_id)
        if not task.parked:
            return
        if task.cancel_requested or task.stop_signal.shutdown:
            # The run is being stopped and needs no slot to end. Its parked
            # state, and a slot kept for it, are settled when the run
            # releases (``_release_slot``), which wakes the waiting turns.
            return
        # Cancelled from inside the turn (a tool's execution timeout): the
        # turn goes on, so it takes its slot back now, past the cap if it
        # must, rather than run uncounted. Its release brings it back down.
        over_cap = not self._resume_slot_free(task)
        self._take_back_slot(task)
        if over_cap:
            log.info(
                "task_runtime.inline_wait_resumed_over_cap",
                task_id=task.task_id,
                nested=task.nested_slot,
            )

    def _drop_inline_waiter(self, task: _RuntimeTask, target_id: str) -> None:
        waiters = self._inline_waiters.get(target_id)
        if waiters is None:
            return
        waiters.discard(task.task_id)
        if not waiters:
            del self._inline_waiters[target_id]

    def _reserve_resume_slot(self, task: _RuntimeTask) -> None:
        if task.resume_reserved:
            return
        task.resume_reserved = True
        if task.nested_slot:
            self._resume_reserved_nested += 1
        else:
            self._resume_reserved_shared += 1

    def _drop_resume_reservation(self, task: _RuntimeTask) -> None:
        if not task.resume_reserved:
            return
        task.resume_reserved = False
        if task.nested_slot:
            self._resume_reserved_nested = max(0, self._resume_reserved_nested - 1)
        else:
            self._resume_reserved_shared = max(0, self._resume_reserved_shared - 1)

    def _resume_slot_free(self, task: _RuntimeTask) -> bool:
        # Reservations do not hold back the turns they were made for.
        if task.nested_slot:
            return self._nested_in_flight < self._max_nested_concurrency
        return self._global_in_flight < self._max_concurrency

    def _take_back_slot(self, task: _RuntimeTask) -> None:
        self._drop_resume_reservation(task)
        if task.nested_slot:
            self._nested_in_flight += 1
        else:
            self._global_in_flight += 1
        task.parked = False
        self._parked_turns = max(0, self._parked_turns - 1)

    async def _notify_slot_change(self) -> None:
        cond = self._ensure_fair_cond()
        async with cond:
            cond.notify_all()

    def is_task_active(self, task_id: str) -> bool:
        """True while ``task_id`` is queued or running in this process."""
        task = self._tasks.get(task_id)
        return task is not None and task.status not in TERMINAL_STATUSES

    def is_task_started(self, task_id: str) -> bool:
        """True once ``task_id`` reached ``running`` in this process (and is not done)."""
        task = self._tasks.get(task_id)
        return task is not None and task.started and task.status not in TERMINAL_STATUSES

    def active_task_ids(self, session_key: str) -> builtins.list[str]:
        """Ids of the queued and running tasks of ``session_key``, oldest first."""
        session_key = canonicalize_session_key(session_key)
        return [
            task.task_id
            for task in self._tasks.values()
            if task.envelope.session_key == session_key and task.status not in TERMINAL_STATUSES
        ]

    def has_unfinished_work(self, session_key: str) -> bool:
        """Whether a turn is queued or running on ``session_key`` in this process.

        Whatever started it: the session's own run, or a turn someone queued
        on it later. The session row cannot answer this -- a subagent that
        reported keeps its ``done`` row while a follow-up turn runs on it -- so
        whoever stops or counts work asks here.
        """
        session_key = canonicalize_session_key(session_key)
        return any(
            task.envelope.session_key == session_key and task.status not in TERMINAL_STATUSES
            for task in self._tasks.values()
        )

    def sessions_with_unfinished_work(self) -> builtins.list[str]:
        """Keys of the sessions a turn is queued or running on, oldest turn first."""
        keys: builtins.list[str] = []
        for task in self._tasks.values():
            if task.status in TERMINAL_STATUSES:
                continue
            if task.envelope.session_key not in keys:
                keys.append(task.envelope.session_key)
        return keys

    def active_child_session_keys(self, parent_session_key: str) -> builtins.list[str]:
        """Sessions with a live child run (subagent / ACP) spawned by the parent."""
        parent_session_key = canonicalize_session_key(parent_session_key)
        keys: builtins.list[str] = []
        for task in self._tasks.values():
            if task.status in TERMINAL_STATUSES or task.run_kind not in _CHILD_RUN_KINDS:
                continue
            parent = task.envelope.metadata.get("parent_session_key")
            if not isinstance(parent, str) or not parent:
                continue
            if canonicalize_session_key(parent) != parent_session_key:
                continue
            if task.envelope.session_key not in keys:
                keys.append(task.envelope.session_key)
        return keys

    def has_active_child_of_task(self, parent_task_id: str) -> bool:
        """Whether a child run (subagent / ACP) spawned by turn *parent_task_id* still runs."""
        return any(
            task.status not in TERMINAL_STATUSES
            and task.run_kind in _CHILD_RUN_KINDS
            and task.envelope.metadata.get("parent_task_id") == parent_task_id
            for task in self._tasks.values()
        )

    async def announce_child_end(self, event: SubagentCompletionEvent) -> None:
        """Report a child's end that no task of this runtime will report.

        A team coordinator stopped or killed while it waits for its own
        children has no turn running to end
        (``subagent_announce.end_waiting_session``): its end goes to its parent
        through the same terminal listener a turn's end does. Its last turn's ledger
        row (*event*'s task, the one that yielded) records that end first, so
        what reads the row (its parent's group summary, the session's last
        run) tells the same as the report: that turn's work was never
        delivered.
        """
        existing = await self._storage.get_agent_task(event.task_id)
        if (
            existing is not None
            and event.status == AgentTaskStatus.CANCELLED
            # A turn that was itself stopped already records how.
            and getattr(existing, "status", None) != AgentTaskStatus.CANCELLED
        ):
            current = getattr(existing, "details", None)
            details = dict(current) if isinstance(current, dict) else {}
            source = event.cancel_source or "unknown"
            details["cancellation"] = {"source": source, "reason": event.terminal_reason}
            turn_outcome = outcome_from_error(code=event.terminal_reason).to_dict()
            turn_outcome["cancellation_source"] = source
            details["turn_outcome"] = turn_outcome
            await self._storage.update_agent_task(
                event.task_id,
                status=AgentTaskStatus.CANCELLED,
                terminal_reason=event.terminal_reason,
                details=details,
            )
        if self._terminal_listener is None:
            return
        if event.parent_session_id is None:
            event = replace(
                event, parent_session_id=await self._session_id_of(event.parent_session_key)
            )
        try:
            await self._terminal_listener(event)
        except Exception:
            log.warning(
                "task_runtime.subagent_terminal_listener_failed",
                task_id=event.task_id,
                child_session_key=event.child_session_key,
                parent_session_key=event.parent_session_key,
                exc_info=True,
            )

    # -- server-side pending inputs and mid-turn steering --------------------

    def running_turn_for(
        self, session_key: str, sender: ToolAuthority | None
    ) -> RunningTurn | None:
        """The turn running on *session_key*, as a sender with ceiling *sender* stands to it.

        ``None`` when nothing runs there: no turn, one that already has its
        answer, or one that holds the session but has not started (a queued
        message is withdrawn, not stopped). What
        :mod:`agentos.session_messaging.queue_modes` decides a ``steer``,
        ``preempt`` or cancel from another session with.
        """
        key = canonicalize_session_key(session_key)
        holder = self._turn_holders.get(key)
        if (
            holder is None
            or not holder.started
            or holder.terminal_emitted
            or holder.turn_settled
            or holder.cancel_requested
            or holder.status in TERMINAL_STATUSES
        ):
            return None
        ceiling = authority_from_metadata(holder.envelope.metadata)
        theirs = _a_persons_turn(holder)
        return RunningTurn(
            task_id=holder.task_id,
            steerable=self.accepts_steering(key),
            owner_turn=theirs,
            covered=not theirs and peer_may_steer(holder.envelope, sender),
            same_standing=ceiling is not None and ceiling == sender,
        )

    def waiting_from_people(self, session_key: str) -> int:
        """How many messages people sent to *session_key* still wait their turn.

        What ending the session would drop without anyone having read it: the
        caller that ends it says so (``subagents kill``, ``acp close``).
        """
        return sum(
            1
            for task in self._pending_by_session.get(canonicalize_session_key(session_key), ())
            if task.status == AgentTaskStatus.QUEUED
            and not task.started
            and not task.cancel_requested
            and not task.terminal_emitted
            and task.steered_into is None
            and owner_turn(task.envelope)
        )

    def accepts_steering(self, session_key: str) -> bool:
        """True when a ``steer`` send would be taken by the session's running turn."""
        running = self._running_by_session.get(canonicalize_session_key(session_key))
        return (
            running is not None
            and running.steering_attached
            and running.status == AgentTaskStatus.RUNNING
            and not running.cancel_requested
            and not running.terminal_emitted
        )

    def running_turn_admits(self, session_key: str, sender: RouteEnvelope) -> bool:
        """True when a steering message from *sender*'s route may join the running turn.

        It would be read under that turn's authority, so the rule is the one for merging
        queued messages (:func:`same_standing`); only the operator's own connection steers
        any turn (``rpc_sessions._steer_fallback_reason``).
        """
        running = self._running_by_session.get(canonicalize_session_key(session_key))
        return running is not None and same_standing(running.envelope, sender)

    def pending_inputs(self, session_key: str) -> builtins.list[dict[str, Any]]:
        """The session's queued messages, oldest first (``chat.history``).

        Each entry: ``task_id``, ``queue_mode``, ``text`` (capped,
        ``text_truncated`` when cut), ``queued_at`` (epoch ms), ``attachments``
        (count), ``steer`` (the running turn will take it at its next
        checkpoint) and ``message_id`` when the user row is in the transcript
        already (a follow-up), so a client does not show it twice.
        """
        entries: builtins.list[dict[str, Any]] = []
        for task in self._pending_by_session.get(canonicalize_session_key(session_key), ()):
            if (
                task.status != AgentTaskStatus.QUEUED
                or task.cancel_requested
                or task.terminal_emitted
                or task.steered_into is not None
            ):
                continue
            text = task.message
            entry: dict[str, Any] = {
                "task_id": task.task_id,
                "queue_mode": task.queue_mode,
                "text": text[:PENDING_INPUT_TEXT_MAX_CHARS],
                "queued_at": task.queued_at_ms,
                "attachments": len(task.attachments),
                "steer": task.queue_mode == STEER_QUEUE_MODE and task.deferred_input is not None,
            }
            if len(text) > PENDING_INPUT_TEXT_MAX_CHARS:
                entry["text_truncated"] = True
            if task.persisted_user_message_id:
                entry["message_id"] = task.persisted_user_message_id
            entries.append(entry)
        return entries

    async def withdraw(self, task_id: str, *, session_key: str | None = None) -> WithdrawOutcome:
        """Cancel ``task_id`` if it is still a queued message nobody took."""
        if session_key is not None:
            session_key = canonicalize_session_key(session_key)
        async with self._state_lock:
            task = self._tasks.get(task_id)
            if task is None or (
                session_key is not None and task.envelope.session_key != session_key
            ):
                return WithdrawOutcome(status="not_found", task_id=task_id)
            if task.steered_into is not None:
                return WithdrawOutcome(status="delivered", task_id=task_id)
            if task.status == AgentTaskStatus.RUNNING:
                return WithdrawOutcome(status="running", task_id=task_id)
            if task.status in TERMINAL_STATUSES or task.terminal_emitted:
                return WithdrawOutcome(status="not_found", task_id=task_id)
            task.cancel_requested = True
            task.cancel_source = "withdraw"
            task.cancel_reason = WITHDRAWN_TERMINAL_REASON
            asyncio_task = task.asyncio_task
        if asyncio_task is not None and not asyncio_task.done():
            asyncio_task.cancel()
        await self._mark_terminal(
            task,
            AgentTaskStatus.CANCELLED,
            terminal_reason=WITHDRAWN_TERMINAL_REASON,
        )
        return WithdrawOutcome(
            status="withdrawn",
            task_id=task_id,
            persisted_user_message_id=task.persisted_user_message_id,
        )

    def _supersede_session_input(self, session_key: str) -> None:
        """Mark every waiting or running turn of *session_key* as followed by a message."""
        for task in self._pending_by_session.get(session_key, ()):
            task.input_watch.superseded = True
        running = self._running_by_session.get(session_key)
        if running is not None:
            running.input_watch.superseded = True

    def _steering_candidate(self, running: _RuntimeTask) -> _RuntimeTask | None:
        """The oldest queued ``steer`` message *running* may take, if any.

        The send admitted it against the turn running then, which need not be the
        one taking it (that turn may have ended first), so the rule is checked again
        here: the operator's own connection steers any turn, any other sender only a
        turn of the same standing (:func:`same_standing`). A message this turn may
        not take is left queued and runs as its own turn under its own authority;
        no later message is taken past it, so they keep their order.
        """
        if (
            running.status != AgentTaskStatus.RUNNING
            or running.cancel_requested
            or running.terminal_emitted
        ):
            return None
        for task in self._pending_by_session.get(running.envelope.session_key, ()):
            if (
                task.queue_mode == STEER_QUEUE_MODE
                and task.deferred_input is not None
                and task.steered_into is None
                and task.status == AgentTaskStatus.QUEUED
                and not task.cancel_requested
                and not task.terminal_emitted
            ):
                if _peer_steer(task.envelope):
                    # Another session's: its own rule, never the operator's
                    # (the route it is queued on is the target's, not its).
                    if not running.took_a_persons_message and peer_may_steer(
                        running.envelope, authority_from_metadata(task.envelope.metadata)
                    ):
                        return task
                    return None
                if task.envelope.runtime_state.operator_origin is not None or same_standing(
                    running.envelope, task.envelope
                ):
                    return task
                return None
        return None

    async def _take_steering(self, running: _RuntimeTask) -> SteeringMessage | None:
        """Hand the oldest queued ``steer`` message to the running turn.

        The message is in flight from the claim until its user row is
        written: it can no longer be withdrawn, and a failed write puts it
        back where it was (it is still at its place in the queue). Once
        written, its task ends ``succeeded`` / ``steered`` without a turn of
        its own.
        """
        candidate = self._steering_candidate(running)
        if candidate is None or candidate.deferred_input is None:
            return None
        candidate.steered_into = running.task_id
        # From the claim on, the running turn is no longer only what started it.
        running.input_watch.superseded = True
        try:
            text, message_id = await candidate.deferred_input()
        except asyncio.CancelledError:
            candidate.steered_into = None
            raise
        except Exception:
            candidate.steered_into = None
            log.warning(
                "task_runtime.steering_write_failed",
                task_id=candidate.task_id,
                running_task_id=running.task_id,
                exc_info=True,
            )
            return None
        candidate.message = text
        candidate.persisted_user_message_id = message_id
        if not _peer_steer(candidate.envelope) and owner_turn(candidate.envelope):
            # With a person's message in it, the turn is theirs: no session stops it.
            running.took_a_persons_message = True
        if candidate.no_memory_capture:
            await self._keep_out_of_memory(running)
        # _mark_terminal merges the ledger details: the text goes, the row
        # id and the turn it joined are kept (_terminal_details_update).
        await self._mark_terminal(
            candidate,
            AgentTaskStatus.SUCCEEDED,
            terminal_reason=STEERED_TERMINAL_REASON,
        )
        asyncio_task = candidate.asyncio_task
        if asyncio_task is not None and not asyncio_task.done():
            asyncio_task.cancel()
        log.info(
            "task_runtime.steered",
            task_id=candidate.task_id,
            running_task_id=running.task_id,
            session_key=running.envelope.session_key,
        )
        # Another session's message reaches the model framed, as it would at
        # the start of a turn of its own (the row keeps the text as sent).
        peer = peer_envelope.for_framing(candidate.envelope.input_provenance)
        if peer is not None:
            self._join_exchange(running, peer)
        return SteeringMessage(
            text=(
                peer_envelope.render_for_model(peer, text, message_id=message_id)
                if peer is not None
                else text
            ),
            message_id=message_id,
            task_id=candidate.task_id,
            no_memory_capture=candidate.no_memory_capture,
        )

    async def _keep_out_of_memory(self, running: _RuntimeTask) -> None:
        """*running* took a message sent with ``noMemoryCapture``: its flag is on from now on.

        What the turn spawns or wakes reads the flag from the task
        (:meth:`_task_skips_memory`), or from its row after a restart.
        """
        if running.no_memory_capture:
            return
        running.no_memory_capture = True
        try:
            existing = await self._storage.get_agent_task(running.task_id)
            current = getattr(existing, "details", None)
            details = dict(current) if isinstance(current, dict) else {}
            details["no_memory_capture"] = True
            await self._storage.update_agent_task(running.task_id, details=details)
        except Exception:  # noqa: BLE001 - the live flag holds; the message is already taken
            log.warning(
                "task_runtime.memory_flag_update_failed",
                task_id=running.task_id,
                exc_info=True,
            )

    def _join_exchange(self, running: _RuntimeTask, taken: peer_envelope.PeerEnvelope) -> None:
        """Move *running* into the exchange of the steering message it took.

        What the turn sends from now on answers that message: it continues
        the message's conversation, no shallower than the message was and no
        shallower than the turn already stood. Without this a session and the
        one steering it could pass messages back and forth outside the
        exchange limits, each steer starting the count again.
        """
        current = running.joined_exchange or peer_envelope.exchange_of(
            running.envelope.input_provenance, running.envelope.metadata
        )
        depth = max(taken.hop, current[1] if current is not None else 0)
        running.joined_exchange = (taken.conversation_id, depth)

    def joined_exchange(self, task_id: str | None) -> tuple[str | None, int] | None:
        """The exchange a steering message moved the live turn *task_id* into, if one did.

        ``(conversation_id, depth)``; ``None`` for a turn that took no
        steering message from another session, or that is not live.
        """
        live = self._tasks.get(task_id) if task_id else None
        return live.joined_exchange if live is not None else None

    async def _write_deferred_input(self, task: _RuntimeTask) -> None:
        """Write a deferred message that no running turn took, before its own turn."""
        deferred = task.deferred_input
        if deferred is None or task.persisted_user_message_id is not None:
            return
        text, message_id = await deferred()
        task.message = text
        task.persisted_user_message_id = message_id
        await self._record_deferred_written(task)

    async def _record_deferred_written(self, task: _RuntimeTask) -> None:
        """The deferred row is in the transcript: drop its text from the ledger."""
        try:
            existing = await self._storage.get_agent_task(task.task_id)
            current = getattr(existing, "details", None)
            if not isinstance(current, dict) or DEFERRED_USER_TEXT_KEY not in current:
                return
            details = dict(current)
            details.pop(DEFERRED_USER_TEXT_KEY, None)
            details["persisted_user_message_id"] = task.persisted_user_message_id
            await self._storage.update_agent_task(task.task_id, details=details)
        except Exception:  # noqa: BLE001 - recovery double-checks the transcript
            log.warning(
                "task_runtime.deferred_ledger_update_failed",
                task_id=task.task_id,
                exc_info=True,
            )

    async def shutdown(
        self,
        *,
        cancel: bool = True,
        timeout: float = 5.0,
        graceful: bool = False,
        graceful_timeout: float | None = None,
    ) -> None:
        """Shut down all in-flight tasks.

        Parameters
        ----------
        cancel:
            When ``True`` (default), cancel all in-flight tasks immediately
            before waiting.  Set to ``False`` for a drain-only wait.
        timeout:
            How long to wait for tasks after cancellation (or without it when
            ``cancel=False``).  Tasks still running after this deadline are
            marked ABANDONED.
        graceful:
            Convenience flag for graceful-drain mode: waits for all in-flight
            tasks to complete naturally before falling back to cancel.  When
            ``True``, ``cancel`` is ignored for the initial wait phase and the
            ``graceful_timeout`` deadline is used.  After the deadline (if any),
            remaining tasks are cancelled with a short ``timeout`` wait.
        graceful_timeout:
            Deadline (seconds) for the graceful drain phase.  ``None`` means
            wait indefinitely (use with care in production; set a finite value).
        """
        try:
            await self._stop_tasks(
                cancel=cancel,
                timeout=timeout,
                graceful=graceful,
                graceful_timeout=graceful_timeout,
            )
        finally:
            # A turn's end can outlive its task (the end-of-turn listener is
            # still settling a reply): storage must not close under it.
            try:
                await asyncio.wait_for(self.wait_turn_ends(), timeout=timeout)
            except TimeoutError:
                log.warning(
                    "task_runtime.turn_ends_unfinished_at_shutdown",
                    in_flight=self._turn_ends_in_flight,
                    timeout=timeout,
                )

    async def _stop_tasks(
        self,
        *,
        cancel: bool,
        timeout: float,
        graceful: bool,
        graceful_timeout: float | None,
    ) -> None:
        tasks = [
            task.asyncio_task
            for task in self._tasks.values()
            if task.asyncio_task is not None and not task.asyncio_task.done()
        ]
        if not tasks:
            return
        # Before anything can cancel them: a graceful drain that times out
        # cancels the remaining turns itself (``wait_for`` on the gather).
        # Turns that finish during the drain are not affected; a user cancel
        # meanwhile still counts as a cancel.
        self._stamp_shutdown_interrupt()

        if graceful:
            # Phase 1: wait for all tasks to finish naturally.
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=graceful_timeout,
                )
                return
            except TimeoutError:
                log.warning(
                    "task_runtime.graceful_shutdown_timeout",
                    graceful_timeout=graceful_timeout,
                    remaining=sum(1 for t in tasks if not t.done()),
                )
            # Phase 2: cancel whatever is still running after the drain timeout.
            tasks = [t for t in tasks if not t.done()]

        if cancel:
            for task in tasks:
                task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in pending:
                task.cancel()
            if pending:
                await self._mark_unfinished_abandoned()
            for task in done:
                try:
                    task.result()
                except (asyncio.CancelledError, Exception):
                    pass

    async def apply_overflow_policy(
        self,
        session_key: str,
        *,
        policy: PendingOverflowPolicy | str | None = None,
    ) -> None:
        """Public entry point for per-channel overflow enforcement.

        Channel adapters call this before issuing the per-session
        ``start_turn_via_runtime`` so they can override the runtime default
        (e.g. ``DROP_OLDEST`` for noisy realtime channels). When ``policy``
        is ``None`` the runtime's own default is used.
        """
        if self._max_pending_per_session is None:
            return
        resolved: PendingOverflowPolicy | None = None
        if policy is not None:
            try:
                resolved = PendingOverflowPolicy(policy)
            except ValueError as exc:
                valid = ", ".join(member.value for member in PendingOverflowPolicy)
                raise ValueError(f"overflow_policy must be one of {{{valid}}}") from exc
        await self._apply_overflow_policy(
            canonicalize_session_key(session_key),
            policy=resolved,
        )

    async def _apply_overflow_policy(
        self,
        session_key: str,
        *,
        policy: PendingOverflowPolicy | None = None,
    ) -> None:
        """Enforce ``max_pending_per_session`` per the resolved policy.

        ``policy`` overrides the runtime default for this single call so a
        channel adapter may pick its own behaviour (e.g. ``DROP_OLDEST`` for
        noisy realtime channels).

        Holds ``_state_lock`` only while inspecting/snapshotting pending state
        and (for ``drop_oldest``) selecting the eviction candidate. The
        cancellation work itself runs outside the lock so ``_mark_terminal``
        can re-acquire ``_state_lock`` safely.
        """
        assert self._max_pending_per_session is not None
        if policy is None:
            policy = self._pending_overflow_policy
        async with self._state_lock:
            pending = list(self._pending_by_session.get(session_key, []))
            pending_count = len(pending)
            victim: _RuntimeTask | None = None
            if pending_count >= self._max_pending_per_session:
                if policy == PendingOverflowPolicy.DROP_OLDEST:
                    victim = next(
                        (task for task in pending if task.status == AgentTaskStatus.QUEUED),
                        None,
                    )
                if policy != PendingOverflowPolicy.DROP_OLDEST or victim is None:
                    _emit_metric(
                        "queue_full_errors_total",
                        value=1,
                        session_key=session_key,
                        policy=str(policy),
                    )
                    raise TaskQueueFullError(
                        session_key=session_key,
                        max_pending=self._max_pending_per_session,
                    )
                # Mark before releasing the lock so a concurrent enqueue
                # cannot pick the same victim and double-cancel.
                victim.cancel_requested = True
                victim.overflow_dropped = True
        if victim is not None:
            _emit_metric(
                "queue_full_errors_total",
                value=1,
                session_key=session_key,
                policy=str(PendingOverflowPolicy.DROP_OLDEST),
                action="dropped_oldest",
            )
            # Cancel the asyncio task driving _execute(). The asyncio.Lock
            # acquire path may swallow the cancel via a race when the lock
            # holder releases at the same instant, so we always finalise
            # the record ourselves: _mark_terminal is idempotent (guarded
            # by terminal_emitted) so a redundant call from the _execute
            # cancel branch is a no-op.
            asyncio_task = victim.asyncio_task
            if asyncio_task is not None and not asyncio_task.done():
                asyncio_task.cancel()
            await self._mark_terminal(
                victim,
                AgentTaskStatus.CANCELLED,
                terminal_reason="dropped_by_overflow",
            )

    async def _try_collect(
        self,
        *,
        envelope: RouteEnvelope,
        message: str,
        run_kind: str,
        no_memory_capture: bool,
    ) -> TaskHandle | None:
        async with self._state_lock:
            pending = self._pending_by_session.get(envelope.session_key, [])
            candidate = next(
                (
                    task
                    for task in reversed(pending)
                    if task.queue_mode == "collect" and task.status == AgentTaskStatus.QUEUED
                ),
                None,
            )
            if candidate is None:
                return None
            if not same_standing(candidate.envelope, envelope):
                return None
            if (
                no_memory_capture
                or candidate.run_kind != run_kind
                or candidate.envelope.input_provenance != envelope.input_provenance
            ):
                candidate.no_memory_capture = True
            candidate.message = f"{candidate.message}\n{message}"
            # ``semantic_message`` keeps the first message only, and the second may
            # take the first back: a merged turn is nobody's single request.
            candidate.input_watch.superseded = True
            details = {
                "source_name": candidate.envelope.source_name,
                "input_provenance": candidate.envelope.input_provenance,
                "metadata": stored_metadata(candidate.envelope.metadata),
                "collected": True,
                "message_count": candidate.message.count("\n") + 1,
                "no_memory_capture": candidate.no_memory_capture,
            }
        await self._storage.update_agent_task(candidate.task_id, details=details)
        return TaskHandle(
            task_id=candidate.task_id,
            session_key=envelope.session_key,
            status=AgentTaskStatus.QUEUED,
        )

    def _finalize_unstarted(self, asyncio_task: asyncio.Task[None], *, task: _RuntimeTask) -> None:
        """Record the end of a task cancelled before its coroutine ever ran.

        ``_execute`` owns every terminal, but a task cancelled in the same tick
        it was enqueued never runs it, so nothing marked it terminal and every
        waiter -- ``sessions.abort`` among them -- hung on ``done``.
        """
        if task.terminal_emitted or not asyncio_task.cancelled():
            return
        status = AgentTaskStatus.CANCELLED
        terminal_reason = (
            "dropped_by_overflow" if task.overflow_dropped else "cancelled_before_start"
        )
        if (
            task.cancel_source == SHUTDOWN_CANCEL_SOURCE
            and not task.overflow_dropped
            and peer_envelope.from_provenance(task.envelope.input_provenance) is not None
        ):
            # Nobody cancelled it: the gateway stopped before it ran. A
            # message between sessions is recorded like a turn the shutdown
            # cut short, so the next boot queues it again (``peer_requeue``).
            status = AgentTaskStatus.ABANDONED
            terminal_reason = SHUTDOWN_INTERRUPTED_REASON
        try:
            finalizer = asyncio.ensure_future(
                self._mark_terminal(task, status, terminal_reason=terminal_reason)
            )
        except RuntimeError:
            return
        self._finalizers.add(finalizer)
        finalizer.add_done_callback(self._finalizers.discard)

    def _lock_is_evictable(self, lock: asyncio.Lock) -> bool:
        return not lock.locked() and id(lock) not in self._pinned_locks

    def _pin_lock(
        self, registry: BoundedRegistry[str, asyncio.Lock], session_key: str
    ) -> asyncio.Lock:
        """Fetch *session_key*'s lock from *registry* and pin it against eviction.

        Pinned by ``id`` with a count rather than by key: several queued turns
        for one session fetch the lock before any of them runs, and the entry
        must survive until the last one has finished. No await separates the
        fetch from the pin, so the registry cannot churn in between.
        """
        lock = registry.setdefault(session_key, asyncio.Lock())
        key = id(lock)
        self._pinned_locks[key] = self._pinned_locks.get(key, 0) + 1
        return lock

    def _unpin_lock(self, lock: asyncio.Lock) -> None:
        key = id(lock)
        remaining = self._pinned_locks.get(key, 0) - 1
        if remaining > 0:
            self._pinned_locks[key] = remaining
        else:
            self._pinned_locks.pop(key, None)

    async def _execute(self, task: _RuntimeTask) -> None:
        bind_turn_stop_signal(task.stop_signal)
        # A turn queued from inside a tool call (sessions_send, a subagent spawn, a wake) is
        # created in that call's context, which would hand it the *sender's* tool context:
        # tool dispatch prefers the one bound here over the turn's own. Start clean, so the
        # turn runs with its own authority and origin and never the sender's.
        current_tool_context.set(None)
        session_key = task.envelope.session_key
        write_lock = self._pin_lock(self._session_locks, session_key)
        execution_lock = self._pin_lock(self._session_execution_locks, session_key)
        try:
            await self._execute_pinned(task, write_lock, execution_lock)
        finally:
            self._unpin_lock(execution_lock)
            self._unpin_lock(write_lock)

    async def _execute_pinned(
        self,
        task: _RuntimeTask,
        write_lock: asyncio.Lock,
        execution_lock: asyncio.Lock,
    ) -> None:
        try:
            await self._enter_execution(task, execution_lock)
            try:
                if task.cancel_requested:
                    reason = "overflow_drop" if task.overflow_dropped else "user_cancel"
                    terminal_reason = (
                        "dropped_by_overflow" if task.overflow_dropped else "cancelled_before_start"
                    )
                    if task.cancel_reason == WITHDRAWN_TERMINAL_REASON:
                        terminal_reason = WITHDRAWN_TERMINAL_REASON
                    _emit_metric(
                        "turn_cancellations_total",
                        value=1,
                        reason=reason,
                        session_key=task.envelope.session_key,
                    )
                    await self._mark_terminal(
                        task,
                        AgentTaskStatus.CANCELLED,
                        terminal_reason=terminal_reason,
                    )
                    return
                # ``task.acquired_slot`` is the flag ``_release_slot`` itself
                # consults, so the release paths below track it rather than a
                # local mirror. The mirror was set only after
                # ``_acquire_fair_slot`` returned, but the slot is claimed part
                # way through it -- the counters go up under the condition
                # lock and ``_mark_running`` then writes to storage and emits
                # outside it. A failure or a cancellation in that tail left the
                # slot claimed with the mirror still False, so no release ran
                # and ``_global_in_flight`` never came back down.
                heartbeat_task: asyncio.Task[None] | None = None
                try:
                    await self._acquire_slot_in_turn(task, execution_lock)
                    async with write_lock:
                        pass
                    await self._write_deferred_input(task)
                    heartbeat_task = self._start_running_heartbeat(task)
                    run = TaskRun(
                        task_id=task.task_id,
                        envelope=task.envelope,
                        message=task.message,
                        attachments=task.attachments,
                        queue_mode=task.queue_mode,
                        run_kind=task.run_kind,
                        no_memory_capture=task.no_memory_capture,
                        ingress_pipeline_steps=task.ingress_pipeline_steps,
                        semantic_message=task.semantic_message,
                        persisted_user_message_id=task.persisted_user_message_id,
                        fresh_user_session=task.fresh_user_session,
                        model_override=task.model_override,
                        client_tools=task.client_tools,
                        harness_binding=task.harness_binding,
                        stream_event_sink=task.stream_event_sink,
                        stream_observer=functools.partial(self._observe_stream, task),
                        terminal_publications=self._terminal_publications,
                        input_watch=task.input_watch,
                    )
                    try:
                        await self._run_turn_handler_with_write_lock_bypass(
                            run,
                            write_lock=write_lock,
                            steering=_TaskSteeringSource(self, task),
                        )
                    finally:
                        task.turn_settled = True
                    if heartbeat_task is not None:
                        await self._stop_running_heartbeat(heartbeat_task)
                        heartbeat_task = None
                    if task.acquired_slot:
                        await self._release_slot(task)
                    if (
                        task.cancel_requested
                        and task.stop_signal.aborted
                        and not task.stop_signal.reply_delivered
                    ):
                        # The turn honoured the cooperative abort and ended on
                        # its own; it is still a cancelled run.
                        raise asyncio.CancelledError
                    await self._mark_terminal(
                        task,
                        AgentTaskStatus.SUCCEEDED,
                        terminal_reason="completed",
                    )
                finally:
                    if heartbeat_task is not None:
                        await self._stop_running_heartbeat(heartbeat_task)
                    if task.acquired_slot:
                        await self._release_slot(task)
            finally:
                self._leave_execution(task, execution_lock)
        except asyncio.CancelledError:
            if task.steered_into is not None and task.terminal_emitted:
                # A running turn took this message; its task already ended.
                return
            if task.cancel_source == SHUTDOWN_CANCEL_SOURCE and not task.overflow_dropped:
                # The gateway stopped under the turn: interrupted, not
                # cancelled by anyone, so restart recovery can pick it up.
                _emit_metric(
                    "turn_cancellations_total",
                    value=1,
                    reason="shutdown",
                    session_key=task.envelope.session_key,
                )
                await self._mark_terminal(
                    task,
                    AgentTaskStatus.ABANDONED,
                    terminal_reason=SHUTDOWN_INTERRUPTED_REASON,
                )
                return
            if (
                task.stop_signal.reply_delivered
                and task.turn_settled
                and not task.overflow_dropped
                and task.cancel_reason != WITHDRAWN_TERMINAL_REASON
            ):
                # The stop landed after the whole reply was in the transcript
                # (memory capture, the totals rollup): the user got the answer,
                # so the run completed.
                log.info(
                    "task_runtime.stop_after_reply_delivered",
                    task_id=task.task_id,
                    session_key=task.envelope.session_key,
                )
                await self._mark_terminal(
                    task,
                    AgentTaskStatus.SUCCEEDED,
                    terminal_reason="completed",
                )
                return
            reason = "overflow_drop" if task.overflow_dropped else "interrupt"
            terminal_reason = "dropped_by_overflow" if task.overflow_dropped else "cancelled"
            if task.cancel_reason == WITHDRAWN_TERMINAL_REASON:
                terminal_reason = WITHDRAWN_TERMINAL_REASON
            _emit_metric(
                "turn_cancellations_total",
                value=1,
                reason=reason,
                session_key=task.envelope.session_key,
            )
            # A stop that outlasted the reply write: the reply the client
            # streamed is not in the transcript and its late write is refused.
            # Still a cancelled run, but one that says what was not kept.
            reply_lost = terminal_reason == "cancelled" and task.stop_signal.reply_lost
            await self._mark_terminal(
                task,
                AgentTaskStatus.CANCELLED,
                terminal_reason=terminal_reason,
                error_class=REPLY_NOT_SAVED if reply_lost else None,
                error_message=REPLY_NOT_SAVED_MESSAGE if reply_lost else None,
            )
        except _TurnHardDeadlineExceeded as exc:
            _emit_metric(
                "turn_cancellations_total",
                value=1,
                reason="hard_deadline",
                session_key=task.envelope.session_key,
            )
            await self._mark_terminal(
                task,
                AgentTaskStatus.TIMEOUT,
                terminal_reason="hard_deadline_exceeded",
                error_class=type(exc).__name__,
                error_message=str(exc),
            )
        except TimeoutError as exc:
            _emit_metric(
                "turn_cancellations_total",
                value=1,
                reason="timeout",
                session_key=task.envelope.session_key,
            )
            await self._mark_terminal(
                task,
                AgentTaskStatus.TIMEOUT,
                terminal_reason="timeout",
                error_class=type(exc).__name__,
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - runtime ledger records the class.
            terminal_reason = str(getattr(exc, "terminal_reason", None) or "error")
            error_class = str(getattr(exc, "code", None) or type(exc).__name__)
            if terminal_reason == "timeout":
                status = AgentTaskStatus.TIMEOUT
            elif terminal_reason == "cancelled":
                # An operator or agent cancel surfaced through the turn stream
                # (ACP harness turns): not a failure, do not invite a retry.
                status = AgentTaskStatus.CANCELLED
            elif REQUEST_VETOED_REASON in (terminal_reason, error_class):
                # A request hook (a spend gate, a policy check) refused the
                # turn: a decision, with the hook's reason as its message.
                status = AgentTaskStatus.BLOCKED
                terminal_reason = REQUEST_VETOED_REASON
            else:
                status = AgentTaskStatus.FAILED
            await self._mark_terminal(
                task,
                status,
                terminal_reason=terminal_reason,
                error_class=error_class,
                error_message=str(exc),
            )

    async def _run_turn_handler_with_write_lock_bypass(
        self,
        run: TaskRun,
        *,
        write_lock: asyncio.Lock,
        steering: _TaskSteeringSource | None = None,
    ) -> None:
        """Run the handler while TurnRunner transcript writes use short locks.

        *steering* is bound for the handler (``agentos.engine.steering``) so
        the turn's agent can take messages sent to it while it runs.
        """
        from agentos.engine.runtime import (
            _SESSION_LOCK_BYPASS_ONLY,
            _SESSION_LOCK_OWNER,
        )

        current_task = asyncio.current_task()
        prev_map = _SESSION_LOCK_OWNER.get(None)
        new_map: dict[int, Any] = dict(prev_map or {})
        if current_task is not None:
            new_map[id(write_lock)] = current_task
        owner_token = _SESSION_LOCK_OWNER.set(new_map)
        prev_bypass = _SESSION_LOCK_BYPASS_ONLY.get(None)
        new_bypass = set(prev_bypass or set())
        new_bypass.add(id(write_lock))
        bypass_token = _SESSION_LOCK_BYPASS_ONLY.set(new_bypass)
        try:
            with bind_steering(steering):
                await self._call_turn_handler(run)
        finally:
            _SESSION_LOCK_BYPASS_ONLY.reset(bypass_token)
            _SESSION_LOCK_OWNER.reset(owner_token)

    async def _call_turn_handler(self, run: TaskRun) -> None:
        if self._turn_hard_deadline_s is not None:
            deadline_start = time.monotonic()
            try:
                await asyncio.wait_for(
                    self._turn_handler(run),
                    timeout=self._turn_hard_deadline_s,
                )
            except TimeoutError as exc:
                # Only reclassify when the hard-deadline budget was actually
                # exhausted. A TimeoutError from inside the handler should
                # keep its original cause.
                elapsed = time.monotonic() - deadline_start
                if elapsed + 0.01 >= self._turn_hard_deadline_s:
                    raise _TurnHardDeadlineExceeded(
                        deadline_s=self._turn_hard_deadline_s,
                    ) from exc
                raise
        else:
            await self._turn_handler(run)

    def _ensure_fair_cond(self) -> asyncio.Condition:
        if self._fair_cond is None:
            self._fair_cond = asyncio.Condition()
        return self._fair_cond

    async def _acquire_slot_in_turn(self, task: _RuntimeTask, lock: asyncio.Lock) -> None:
        """Take a slot for *task*, which holds its session's turn.

        Until it has one the task has not started. A preempting message that
        arrives meanwhile goes first (:meth:`preempt`): the wait is cut, the
        slot given back if it was just claimed, the session's turn handed
        over, and the task waits for it again at the head of the line, then
        for a slot again. Returns with a slot, started.
        """
        session_key = task.envelope.session_key
        while True:
            task.step_aside_requested = False
            waiting: asyncio.Future[None] = asyncio.ensure_future(self._acquire_fair_slot(task))
            task.slot_wait = waiting
            try:
                await waiting
                return
            except asyncio.CancelledError:
                if not waiting.done():
                    # This task itself was cancelled: take the wait down with it.
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)
                stepping_aside = (
                    task.step_aside_requested
                    and waiting.cancelled()
                    and not task.started
                    and not task.cancel_requested
                )
                if not stepping_aside:
                    raise
            finally:
                task.slot_wait = None
            if task.acquired_slot:
                # Claimed in the instant it was asked to step aside.
                await self._release_slot(task)
            if self._turn_holders.get(session_key) is task:
                self._turn_holders.pop(session_key, None)
            await self._enter_execution(task, lock, holding=True)
            if task.cancel_requested:
                # Cancelled while it stood aside: ``cancel`` found nothing
                # running to interrupt. End it as a task that never started.
                raise asyncio.CancelledError

    async def _acquire_fair_slot(self, task: _RuntimeTask) -> None:
        """Acquire one concurrency slot with per-agent_id round-robin enrollment.

        A child run (subagent / ACP) may take a slot from the nested pool,
        which only child runs use (see ``_acquire_fair_slot_locked``). A
        shared slot is granted when:

        1. A slot is available: ``_global_in_flight < _max_concurrency``.
        2. A child run also leaves ``subagent_reserved_slots`` shared slots
           free for other work, so a user's own turn never waits behind
           children for those.

        The per-agent RR deque is rotated on each acquire so that the *next*
        task to grab a free slot comes from the next session in enrollment
        order.  Crucially, the deque is NOT used as a blocking gate — it only
        controls which session goes first when multiple sessions are competing
        for the same slot.  This means sessions of the same agent with
        different session_keys can all run concurrently when idle slots exist,
        preventing head-session blocking.

        When only one slot is left (``_global_in_flight == _max_concurrency - 1``),
        the session at the front of the agent's RR deque is preferred: other
        sessions of the same agent yield so the deque head gets the last slot.
        This preserves starvation-free round-robin ordering without blocking
        concurrent execution when multiple slots are free.

        When a slot is released ``_fair_cond.notify_all()`` wakes all waiters
        so they re-check the predicate.
        """
        cond = self._ensure_fair_cond()
        agent_id = task.envelope.agent_id
        session_key = task.envelope.session_key
        parent = _parent_session_of(task)
        parent_limit = await self._children_limit_for(parent) if parent is not None else None
        if parent is not None:
            async with cond:
                self._parent_queue.setdefault(parent, deque()).append(task.task_id)
        try:
            await self._acquire_fair_slot_locked(
                task, cond, agent_id, session_key, parent, parent_limit
            )
        finally:
            if parent is not None:
                # Leave the queue synchronously: taking the lock first could be
                # interrupted by a second cancel, leaving a dead head that
                # blocks this parent's later children for good.
                self._leave_parent_queue(parent, task.task_id)
                async with cond:
                    cond.notify_all()

        # Update storage and emit running metric outside the condition lock.
        await self._mark_running(task)
        _emit_metric(
            "in_flight_turns_total",
            value=1,
            session_key=task.envelope.session_key,
        )

    def _leave_parent_queue(self, parent: str, task_id: str) -> None:
        queue = self._parent_queue.get(parent)
        if queue is None:
            return
        try:
            queue.remove(task_id)
        except ValueError:
            pass
        if not queue:
            self._parent_queue.pop(parent, None)

    async def _children_limit_for(self, parent_session_key: str) -> int | None:
        limit = self._max_concurrent_children
        if self._children_limit_resolver is not None:
            try:
                resolved = await self._children_limit_resolver(parent_session_key)
            except Exception:  # noqa: BLE001 - fall back to the runtime default
                resolved = None
            if resolved is not None:
                limit = resolved
        return limit if limit is None or limit >= 1 else None

    async def _acquire_fair_slot_locked(
        self,
        task: _RuntimeTask,
        cond: asyncio.Condition,
        agent_id: str,
        session_key: str,
        parent: str | None,
        parent_limit: int | None,
    ) -> None:
        """Claim a nested or a shared slot for *task*.

        Child runs have two places to run: the nested pool
        (``max_nested_concurrency`` slots, children only) and the shared pool
        minus the reserve (``max_concurrency - subagent_reserved_slots``). A
        child whose parent's run is alive (the parent may be waiting on it
        inline) tries the nested pool first, so a parent holding a shared slot
        cannot starve it; any other child tries the shared pool first, leaving
        nested slots to such children. Every other turn uses the shared pool
        only, and children never take its reserved slots.

        A child keeps the slot it got until it ends, so the counters only move
        on admission and release: ``_global_in_flight <= max_concurrency`` and
        ``_nested_in_flight <= max_nested_concurrency``, hence no more than
        ``max_concurrency + max_nested_concurrency`` turns ever hold a slot at
        once, whatever the per-parent limit and however deep the nesting. A
        turn parked in an inline wait (``wait_inline``) holds none until it
        takes one back in the same pool; slots kept for such turns
        (``_resume_reserved_*``) count as taken here. The one exception: a
        parked turn whose wait is cancelled from inside the turn (a tool
        timeout) takes its slot back at once, if need be past the cap, until
        it ends.
        """
        is_child = task.run_kind in _CHILD_RUN_KINDS
        try:
            async with cond:
                await self._claim_slot_locked(
                    task, cond, agent_id, session_key, parent, parent_limit, is_child
                )
        finally:
            self._drop_contender(session_key, task.task_id)

    async def _claim_slot_locked(
        self,
        task: _RuntimeTask,
        cond: asyncio.Condition,
        agent_id: str,
        session_key: str,
        parent: str | None,
        parent_limit: int | None,
        is_child: bool,
    ) -> None:
        while True:
            # Counted as contending for the last shared slot only while it is
            # stopped by the tie-break alone (re-added by ``_shared_slot_free``).
            self._drop_contender(session_key, task.task_id)
            nested_first = False
            if parent is not None:
                # Per-parent lane: FIFO among this parent's waiting
                # children, at most ``parent_limit`` running at once.
                queue = self._parent_queue.get(parent)
                if queue and queue[0] != task.task_id:
                    await self._wait_for_slot_change(cond, recheck=True)
                    continue
                if (
                    parent_limit is not None
                    and self._parent_in_flight.get(parent, 0) >= parent_limit
                ):
                    await self._wait_for_slot_change(cond, recheck=True)
                    continue
                nested_first = self._parent_run_alive(parent)
                if nested_first and self._nested_slot_free():
                    self._claim_nested_slot(task, agent_id, session_key, parent)
                    return
            if self._shared_slot_free(task, agent_id, session_key):
                # Predicates satisfied — rotate deque and claim the slot.
                rr = self._agent_session_rr.get(agent_id)
                if rr and rr[0] == session_key:
                    rr.rotate(-1)
                self._global_in_flight += 1
                if is_child:
                    self._subagent_in_flight += 1
                if parent is not None:
                    self._parent_in_flight[parent] = self._parent_in_flight.get(parent, 0) + 1
                self._agent_in_flight[agent_id] = self._agent_in_flight.get(agent_id, 0) + 1
                task.acquired_slot = True
                return
            if parent is not None and not nested_first and self._nested_slot_free():
                # The shared pool (less its reserve) is full: a child whose
                # parent's turn has ended runs in a free nested slot
                # rather than waiting for a shared one.
                self._claim_nested_slot(task, agent_id, session_key, parent)
                return
            await self._wait_for_slot_change(cond, recheck=parent is not None)

    def _shared_slot_free(self, task: _RuntimeTask, agent_id: str, session_key: str) -> bool:
        # A slot a parked turn coming back has reserved is taken (``wait_inline``).
        in_use = self._global_in_flight + self._resume_reserved_shared
        # Predicate 1: global slot available.
        if in_use >= self._max_concurrency:
            return False
        # Predicate 2: a child run in the shared pool leaves the reserved
        # slots to other work, so a fan-out cannot take them.
        if (
            task.run_kind in _CHILD_RUN_KINDS
            and self._max_concurrency - in_use <= self._subagent_reserved_slots
        ):
            return False
        # Tie-break: when exactly one slot remains and several sessions of
        # this agent want it, the one first in the agent's round-robin order
        # takes it; the others yield so RR ordering is preserved. Only
        # sessions that are contending count: one at the head that is
        # running, or waiting on something else (its parent lane, the
        # reserve), must not hold the slot back from the rest.
        idle_slots = self._max_concurrency - in_use
        rr = self._agent_session_rr.get(agent_id)
        if idle_slots != 1 or not rr or len(rr) < 2:
            return True
        self._slot_contenders.setdefault(session_key, set()).add(task.task_id)
        first = next((key for key in rr if self._slot_contenders.get(key)), session_key)
        return first == session_key

    def _drop_contender(self, session_key: str, task_id: str) -> None:
        waiting = self._slot_contenders.get(session_key)
        if waiting is None:
            return
        waiting.discard(task_id)
        if not waiting:
            del self._slot_contenders[session_key]

    def _claim_nested_slot(
        self, task: _RuntimeTask, agent_id: str, session_key: str, parent: str
    ) -> None:
        # Rotate like a shared admission: a running session left at the head
        # would hold back the last shared slot from its agent's other sessions.
        rr = self._agent_session_rr.get(agent_id)
        if rr and rr[0] == session_key:
            rr.rotate(-1)
        self._nested_in_flight += 1
        self._subagent_in_flight += 1
        task.nested_slot = True
        self._parent_in_flight[parent] = self._parent_in_flight.get(parent, 0) + 1
        task.acquired_slot = True

    def _parent_run_alive(self, parent: str) -> bool:
        """True while *parent* has an admitted run whose turn has not ended.

        A run parked in an inline wait (``wait_inline``) counts: it gave its
        slot back, but its turn is alive and may be waiting on this child.
        """

        running = self._running_by_session.get(parent)
        return running is not None and running.acquired_slot and not running.turn_settled

    def _nested_slot_free(self) -> bool:
        # A slot a parked child coming back has reserved is taken.
        in_use = self._nested_in_flight + self._resume_reserved_nested
        return in_use < self._max_nested_concurrency and (
            self._global_in_flight + self._resume_reserved_shared + in_use
            < self._max_concurrency + self._max_nested_concurrency
        )

    @staticmethod
    async def _wait_for_slot_change(cond: asyncio.Condition, *, recheck: bool) -> None:
        """Wait for a slot release; with *recheck*, wake at least every second.

        A child also becomes admissible when its parent *starts* running (the
        nested pool), and nothing notifies the condition for that.
        """
        if not recheck:
            await cond.wait()
            return
        try:
            await asyncio.wait_for(cond.wait(), timeout=1.0)
        except TimeoutError:
            pass

    async def _release_slot(self, task: _RuntimeTask) -> None:
        async with self._state_lock:
            if task.acquired_slot:
                if task.run_kind in _CHILD_RUN_KINDS:
                    self._subagent_in_flight = max(0, self._subagent_in_flight - 1)
                parent = _parent_session_of(task)
                if parent is not None:
                    remaining = max(0, self._parent_in_flight.get(parent, 0) - 1)
                    if remaining == 0:
                        self._parent_in_flight.pop(parent, None)
                    else:
                        self._parent_in_flight[parent] = remaining
                if task.parked:
                    # A run stopped while parked in an inline wait: its slot
                    # went back when it parked.
                    self._drop_resume_reservation(task)
                    task.parked = False
                    self._parked_turns = max(0, self._parked_turns - 1)
                elif task.nested_slot:
                    self._nested_in_flight = max(0, self._nested_in_flight - 1)
                else:
                    self._global_in_flight = max(0, self._global_in_flight - 1)
                if not task.nested_slot:
                    self._drop_agent_in_flight(task.envelope.agent_id)
                task.nested_slot = False
                task.acquired_slot = False
            # Turns parked waiting on this one come back next: the slot it
            # frees (when in their pool) goes to them before any queued turn.
            for waiter_id in self._inline_waiters.pop(task.task_id, ()):
                waiter = self._tasks.get(waiter_id)
                if waiter is not None and waiter.parked:
                    self._reserve_resume_slot(waiter)
        # Wake every task waiting for a slot.
        if self._fair_cond is not None:
            async with self._fair_cond:
                self._fair_cond.notify_all()

    def _drop_agent_in_flight(self, agent_id: str) -> None:
        new_count = max(0, self._agent_in_flight.get(agent_id, 0) - 1)
        if new_count == 0:
            self._agent_in_flight.pop(agent_id, None)
        else:
            self._agent_in_flight[agent_id] = new_count

    def _get_session_lock_for_turn(self, session_key: str) -> asyncio.Lock:
        """Return the OUTER per-session lock for *session_key*.

        Exposed as a ``session_lock_provider`` callable for ``TurnRunner`` so
        that both classes share the same ``asyncio.Lock`` per session. With a
        shared provider this is the only per-session lock; TurnRunner no
        longer owns an internal ``_session_locks`` dict.

        ``setdefault`` is atomic — ``BoundedRegistry`` holds its own lock for
        the read-and-insert, so there is no TOCTOU race on insertion.
        """
        return self._session_locks.setdefault(session_key, asyncio.Lock())

    def _start_running_heartbeat(self, task: _RuntimeTask) -> asyncio.Task[None] | None:
        interval = self._running_heartbeat_interval_s
        if interval is None:
            return None
        return asyncio.create_task(
            self._heartbeat_running_task(task, interval),
            name=f"agentos-task-heartbeat:{task.task_id}",
        )

    async def _stop_running_heartbeat(self, heartbeat_task: asyncio.Task[None]) -> None:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            return

    async def _heartbeat_running_task(
        self,
        task: _RuntimeTask,
        interval: float,
    ) -> None:
        while True:
            await asyncio.sleep(interval)
            async with self._state_lock:
                still_running = (
                    not task.terminal_emitted
                    and task.status == AgentTaskStatus.RUNNING
                    and self._running_by_session.get(task.envelope.session_key) is task
                )
            if not still_running:
                return
            try:
                await self._storage.update_agent_task(
                    task.task_id,
                    updated_at=_epoch_time_ms(),
                )
            except Exception as exc:  # noqa: BLE001 - heartbeat is best-effort
                log.warning(
                    "task_runtime.running_heartbeat_failed",
                    task_id=task.task_id,
                    session_key=task.envelope.session_key,
                    error=str(exc),
                )

    async def _mark_running(self, task: _RuntimeTask) -> None:
        started_at = _epoch_time_ms()
        async with self._state_lock:
            task.status = AgentTaskStatus.RUNNING
            task.started = True
            task.started_at_ms = started_at
            self._remove_pending(task)
            self._running_by_session[task.envelope.session_key] = task
        await self._storage.update_agent_task(
            task.task_id,
            status=AgentTaskStatus.RUNNING,
            started_at=started_at,
        )
        self._notify_changed("running")
        await self._emit(
            task.envelope.session_key,
            "task.running",
            {"task_id": task.task_id, "session_key": task.envelope.session_key},
        )
        await self._notify_task_lifecycle(
            TaskLifecycleEvent(
                phase="running",
                session_key=task.envelope.session_key,
                task_id=task.task_id,
                task_status=AgentTaskStatus.RUNNING,
                run_kind=task.run_kind,
            )
        )

    async def _mark_terminal(
        self,
        task: _RuntimeTask,
        status: AgentTaskStatus,
        *,
        terminal_reason: str,
        error_class: str | None = None,
        error_message: str | None = None,
    ) -> None:
        # Counted before the task leaves the table, so a turn is at every
        # moment either on the table or counted here (``wait_turn_ends``).
        self._turn_ends_in_flight += 1
        self._turn_ends_done.clear()
        try:
            await self._end_turn(
                task,
                status,
                terminal_reason=terminal_reason,
                error_class=error_class,
                error_message=error_message,
            )
        finally:
            self._turn_ends_in_flight -= 1
            if self._turn_ends_in_flight == 0:
                self._turn_ends_done.set()

    async def _end_turn(
        self,
        task: _RuntimeTask,
        status: AgentTaskStatus,
        *,
        terminal_reason: str,
        error_class: str | None = None,
        error_message: str | None = None,
    ) -> None:
        async with self._state_lock:
            if task.terminal_emitted:
                return
            task.terminal_emitted = True
            task.status = status
            self._remove_pending(task)
            self._clear_preempt_pending(task)
            if self._running_by_session.get(task.envelope.session_key) is task:
                self._running_by_session.pop(task.envelope.session_key, None)
            self._tasks.pop(task.task_id, None)
            self._note_owner_turn_end(task)
            if status == AgentTaskStatus.SUCCEEDED:
                self._note_answered_chat(task)
            self._reporting[task.task_id] = task.reported
            # Keep the short write lock stable for this session. Popping it can
            # split callers across old/new lock objects while callbacks or
            # late lifecycle events still reference the old one. The dict grows
            # at most by unique session_keys, which is acceptable.
            session_key = task.envelope.session_key
            # Drop cached routing and RR state only when both pending and
            # running work are gone, so later sends cannot reuse stale routing.
            has_followup = bool(
                self._pending_by_session.get(session_key)
                or self._running_by_session.get(session_key) is not None
            )
            if not has_followup:
                self._last_envelope_by_session.pop(session_key, None)
                agent_id = task.envelope.agent_id
                active = self._agent_active_sessions.get(agent_id)
                if active is not None:
                    active.discard(session_key)
                    rr = self._agent_session_rr.get(agent_id)
                    if rr is not None:
                        try:
                            rr.remove(session_key)
                        except ValueError:
                            pass
                    # Clean up empty agent structures.
                    if not active:
                        self._agent_active_sessions.pop(agent_id, None)
                        self._agent_session_rr.pop(agent_id, None)
        if names_snapshots(task.attachments):
            # A spawn's image bytes wait on disk for its turn, which deletes
            # them as it reads them; a turn that ended without reading them
            # (cancelled while queued, refused) leaves them here.
            with contextlib.suppress(OSError):
                await asyncio.to_thread(discard_snapshots, task.attachments)
        terminal_payload = {
            "status": status,
            "terminal_reason": terminal_reason,
            "error_class": error_class,
            "error_message": error_message,
        }
        try:
            if (
                (status == AgentTaskStatus.TIMEOUT and terminal_reason != "hard_deadline_exceeded")
                or terminal_reason == "timeout"
                or is_context_payload_too_large(terminal_payload)
                or (
                    terminal_reason == "output_truncated"
                    or error_class == "provider_output_truncated"
                )
            ):
                error_class, error_message = sanitize_agent_error(
                    terminal_payload,
                    fallback_error_class=error_class,
                    fallback_error_message=error_message or "Agent error",
                )
                terminal_payload["error_class"] = error_class
                terminal_payload["error_message"] = error_message
            await self._storage.update_agent_task(
                task.task_id,
                status=status,
                finished_at=_epoch_time_ms(),
                terminal_reason=terminal_reason,
                error_class=error_class,
                error_message=error_message,
                **await self._terminal_details_update(
                    task,
                    status=status,
                    terminal_reason=terminal_reason,
                    error_class=error_class,
                    error_message=error_message,
                ),
            )
        except Exception as exc:
            # task.terminal_emitted is already claimed above, so a redundant
            # call from another path (e.g. a DROP_OLDEST eviction racing this
            # task's own cancellation) is now permanently a no-op -- if the
            # write above never lands, nothing else will ever retry it and
            # the record is stuck at its pre-terminal status forever, with
            # task.done never set so every waiter hangs (#3353). Fall back to
            # a minimal write with fewer moving parts (no sanitisation, no
            # details-merge DB read) that is far less likely to fail the same
            # way, so the record still reaches a terminal status in the
            # common (transient-failure) case.
            if await self._row_was_removed(task, exc):
                log.info(
                    "task_runtime.mark_terminal_row_removed",
                    task_id=task.task_id,
                    status=status.value,
                )
            else:
                log.warning(
                    "task_runtime.mark_terminal_write_failed",
                    task_id=task.task_id,
                    status=status.value,
                    exc_info=True,
                )
                try:
                    await self._storage.update_agent_task(
                        task.task_id,
                        status=status,
                        finished_at=_epoch_time_ms(),
                        terminal_reason=terminal_reason,
                        error_class=error_class,
                        error_message=error_message,
                    )
                except Exception:
                    log.warning(
                        "task_runtime.mark_terminal_fallback_write_failed",
                        task_id=task.task_id,
                        status=status.value,
                        exc_info=True,
                    )
        task.open_tools.clear()
        task.current_tool = task.tool_started_ms = None
        self._notify_changed("finished")
        payload: dict[str, Any] = {
            "task_id": task.task_id,
            "session_key": task.envelope.session_key,
            "terminal_reason": terminal_reason,
        }
        if status != AgentTaskStatus.SUCCEEDED:
            try:
                payload["terminal_message"] = build_terminal_reply(terminal_payload)
            except Exception:
                log.warning(
                    "task_runtime.mark_terminal_reply_build_failed",
                    task_id=task.task_id,
                    status=status.value,
                    exc_info=True,
                )
                payload["terminal_message"] = error_message or "Agent error"
        await self._publish_owed_terminal_frame(
            task,
            status,
            terminal_reason=terminal_reason,
            terminal_message=payload.get("terminal_message"),
            error_class=error_class,
        )
        try:
            await self._emit(task.envelope.session_key, f"task.{status.value}", payload)
        except Exception:
            log.warning(
                "task_runtime.mark_terminal_emit_failed",
                task_id=task.task_id,
                status=status.value,
                exc_info=True,
            )
        await self._notify_task_lifecycle(
            TaskLifecycleEvent(
                phase="terminal",
                session_key=task.envelope.session_key,
                task_id=task.task_id,
                task_status=status,
                run_kind=task.run_kind,
                terminal_reason=terminal_reason,
                error_class=error_class,
                error_message=error_message,
                has_followup=has_followup,
            )
        )
        task.done.set()
        try:
            await self._notify_subagent_terminal(
                task,
                status,
                terminal_reason=terminal_reason,
                error_class=error_class,
                error_message=error_message,
            )
        finally:
            task.reported.set()
        await self._notify_turn_end(task, status, reason=error_message or terminal_reason)

    async def _publish_owed_terminal_frame(
        self,
        task: _RuntimeTask,
        status: AgentTaskStatus,
        *,
        terminal_reason: str,
        terminal_message: str | None,
        error_class: str | None,
    ) -> None:
        """Emit the run's terminal stream frame unless one was already emitted.

        The turn stream emits ``done`` / ``error`` on a normal end; a cancel, a
        crash or a hard deadline ends the run without one, and the stream frame
        is what every client closes its live view on. Runs out here, after the
        terminal status is persisted, so a client reacting to the frame reads
        the final state. A task that never started had no stream to close.
        """
        owed, parked, _held_by = self._terminal_publications.take(task.task_id)
        if not owed or not task.started:
            return
        event_name, frame = runtime_terminal_frame(
            status.value,
            task_id=task.task_id,
            terminal_reason=terminal_reason,
            terminal_message=terminal_message,
            error_class=error_class,
            parked=parked,
        )
        try:
            await self._emit(task.envelope.session_key, event_name, frame)
        except Exception:
            log.warning(
                "task_runtime.terminal_frame_emit_failed",
                task_id=task.task_id,
                status=status.value,
                exc_info=True,
            )

    def _stamp_shutdown_interrupt(self) -> None:
        """Tag every unfinished task as stopped by the gateway shutting down."""
        for task in self._tasks.values():
            if task.status in TERMINAL_STATUSES or task.cancel_requested:
                continue
            task.cancel_source = SHUTDOWN_CANCEL_SOURCE
            task.cancel_reason = SHUTDOWN_INTERRUPTED_REASON
            task.stop_signal.shutdown = True

    async def _mark_unfinished_abandoned(self) -> None:
        async with self._state_lock:
            unfinished = [
                task for task in self._tasks.values() if task.status not in TERMINAL_STATUSES
            ]
        for task in unfinished:
            await self._mark_terminal(
                task,
                AgentTaskStatus.ABANDONED,
                terminal_reason="shutdown_timeout",
            )

    def _remove_pending(self, task: _RuntimeTask) -> None:
        pending = self._pending_by_session.get(task.envelope.session_key)
        if not pending:
            return
        try:
            pending.remove(task)
        except ValueError:
            return
        if not pending:
            self._pending_by_session.pop(task.envelope.session_key, None)
        # Re-emit queue depth after removing a task so the gauge is not stuck at peak
        _total_queue_depth = sum(len(v) for v in self._pending_by_session.values())
        _emit_metric(
            "agentos_queue_depth",
            value=_total_queue_depth,
            session_key=task.envelope.session_key,
        )

    async def _emit(self, session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        if self._event_emitter is None:
            return
        await self._event_emitter(session_key, event_name, payload)

    async def _notify_task_lifecycle(self, event: TaskLifecycleEvent) -> None:
        if self._lifecycle_listener is None:
            return
        try:
            await self._lifecycle_listener(event)
        except Exception:
            log.warning(
                "task_runtime.lifecycle_listener_failed",
                session_key=event.session_key,
                task_id=event.task_id,
                phase=event.phase,
                task_status=event.task_status,
                exc_info=True,
            )

    async def _session_id_of(self, session_key: str) -> str | None:
        """The current conversation id of *session_key* (``None`` when unknown)."""
        get_session = getattr(self._storage, "get_session", None)
        if not callable(get_session):
            return None
        try:
            row = await get_session(session_key)
        except Exception:  # noqa: BLE001 - unknown: the report is written as before
            return None
        session_id = getattr(row, "session_id", None)
        return session_id if isinstance(session_id, str) and session_id else None

    async def _notify_subagent_terminal(
        self,
        task: _RuntimeTask,
        status: AgentTaskStatus,
        *,
        terminal_reason: str,
        error_class: str | None = None,
        error_message: str | None = None,
    ) -> None:
        if self._terminal_listener is None or task.run_kind not in _CHILD_RUN_KINDS:
            return
        parent_session_key = task.envelope.metadata.get("parent_session_key")
        if not isinstance(parent_session_key, str) or not parent_session_key:
            return
        event = SubagentCompletionEvent(
            parent_session_key=parent_session_key,
            child_session_key=task.envelope.session_key,
            task_id=task.task_id,
            status=status,
            terminal_reason=terminal_reason,
            agent_id=task.envelope.agent_id,
            parent_task_id=task.envelope.metadata.get("parent_task_id"),
            error_class=error_class,
            error_message=error_message,
            cancel_source=task.cancel_source if status == AgentTaskStatus.CANCELLED else None,
            stopped_by_session=(
                task.stopped_by_session if status == AgentTaskStatus.CANCELLED else None
            ),
            parent_collects=task.envelope.metadata.get(PARENT_COLLECTS_METADATA_KEY) is True,
            parent_session_id=await self._session_id_of(parent_session_key),
            attempt_id=_attempt_id_of(task),
        )
        try:
            await self._terminal_listener(event)
        except Exception:
            # The announce failed part way (the boot reconcile catches a
            # group whose wake was never written); say so, do not hide it.
            log.warning(
                "task_runtime.subagent_terminal_listener_failed",
                task_id=task.task_id,
                child_session_key=task.envelope.session_key,
                parent_session_key=parent_session_key,
                exc_info=True,
            )

    async def _row_was_removed(self, task: _RuntimeTask, exc: Exception) -> bool:
        """Whether *exc* only says that the row of *task* went with its session."""
        if not isinstance(exc, KeyError):
            return False
        try:
            return await self._storage.get_agent_task(task.task_id) is None
        except Exception:
            return False

    async def _terminal_details_update(
        self,
        task: _RuntimeTask,
        *,
        status: AgentTaskStatus,
        terminal_reason: str,
        error_class: str | None,
        error_message: str | None,
    ) -> dict[str, Any]:
        outcome = _subagent_group_outcome_from_provenance(task.envelope.input_provenance)
        existing = await self._storage.get_agent_task(task.task_id)
        current_details = getattr(existing, "details", None)
        details = dict(current_details) if isinstance(current_details, dict) else {}
        if DEFERRED_USER_TEXT_KEY in details:
            if task.persisted_user_message_id:
                details.pop(DEFERRED_USER_TEXT_KEY, None)
                details["persisted_user_message_id"] = task.persisted_user_message_id
            elif status != AgentTaskStatus.ABANDONED:
                # Withdrawn or dropped before it was written: nothing to keep.
                details.pop(DEFERRED_USER_TEXT_KEY, None)
        if task.steered_into is not None and terminal_reason == STEERED_TERMINAL_REASON:
            details["steered_into"] = task.steered_into
        cancellation: dict[str, str] | None = None
        if status == AgentTaskStatus.CANCELLED:
            cancellation = {
                "source": task.cancel_source
                or ("overflow_drop" if task.overflow_dropped else "unknown"),
                "reason": task.cancel_reason
                or ("overflow_drop" if task.overflow_dropped else terminal_reason),
            }
            if task.stopped_by_session:
                cancellation["by_session"] = task.stopped_by_session
            details["cancellation"] = cancellation
        if status == AgentTaskStatus.SUCCEEDED:
            details["turn_outcome"] = completed_outcome().to_dict()
        else:
            turn_outcome = outcome_from_error(
                code=terminal_reason if terminal_reason != "error" else error_class,
                message=error_message,
                error_class=error_class,
            ).to_dict()
            if cancellation is not None:
                turn_outcome["cancellation_source"] = cancellation["source"]
            details["turn_outcome"] = turn_outcome
        if outcome is not None:
            details["subagent_group_outcome"] = outcome
            disclosure_required = task.envelope.input_provenance.get(
                "runtime_partial_failure_disclosure_required"
            )
            if disclosure_required is True:
                details["runtime_partial_failure_disclosure_required"] = True
        return {"details": details}


def _subagent_group_outcome_from_provenance(
    input_provenance: dict[str, Any],
) -> dict[str, Any] | None:
    if not isinstance(input_provenance, dict):
        return None
    outcome = input_provenance.get("subagent_group_outcome")
    if not isinstance(outcome, dict):
        return None
    return dict(outcome)


def _epoch_time_ms() -> int:
    return int(time.time() * 1000)
