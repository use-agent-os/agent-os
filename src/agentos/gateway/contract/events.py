"""The names of the events the gateway sends.

Two kinds of name:

* :data:`FIXED_EVENTS`, sent as written;
* :data:`FAMILIES`, built at runtime as a prefix plus a member, each family's
  members read from the code that decides them (the agent event kinds, the
  task statuses, the task-group phases), so a new member needs no edit here.

:func:`event_names` is every name, sorted: ``hello-ok.features.events``
advertises it and ``scripts/protocol_schema.py`` exports it. A new event name
goes in :data:`FIXED_EVENTS`; ``tests/test_gateway/test_event_registry.py``
fails on a name an emitter sends that is not here.

:func:`check_event` runs on every event a connection sends, and
:func:`fan_out_allowed` at the entry of every fan-out (before it looks for a
recipient or records anything for replay), as ``AGENTOS_RPC_CONTRACT`` says
(see :mod:`agentos.gateway.contract.enforce`):

* ``off``: nothing beyond reading the mode;
* ``observe``: an unregistered name is logged (``gateway.event_unregistered``,
  the name only, never the payload), once per name, and the event is sent;
* ``strict``: an unregistered name raises :class:`UnregisteredEventError`
  and the event is not sent. A sender may swallow the error (a broadcast
  goes on to the next connection), so the name is also logged at error level
  and kept for :func:`take_rejected`: the test suite runs in this mode and
  fails the test that sent it.

``strict`` is meant for the test suite. A gateway run with it drops the event
(a direct ``send_event`` raises to its caller) and keeps at most
:data:`MAX_REJECTED` refused names; run production ``off`` or ``observe``.
"""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

import structlog

from agentos.gateway.contract.enforce import ContractMode, contract_mode

log = structlog.get_logger(__name__)

FIXED_EVENTS: frozenset[str] = frozenset(
    {
        # The handshake and the connection's own frames.
        "connect.challenge",
        "tick",
        "health",
        "shutdown",
        # Sessions.
        "sessions.changed",
        "sessions.diff_notes.changed",
        "session.epoch_changed",
        "session.event.cron_result",
        "session.event.goal",
        "session.event.peer_message",
        "session.event.subagent_completion",
        "activity.changed",
        # Queued and running work (reason words only; read ``tasks.active``).
        "tasks.changed",
        # GitHub work (reason words only; read ``work.status`` and ``work.tickets``).
        "work.changed",
        # Operator queues and settings.
        "approval.requested",
        "approval.resolved",
        "setup.proposal.created",
        "setup.proposal.decided",
        "setup.proposal.auto_applied",
        "config.changed",
        "chat.unlock.changed",
        # A messaging channel's state changed (read ``channels.status``).
        "channel.status",
        # Scheduled runs, flows.
        "cron.run.start",
        "cron.run.finished",
        "flows.changed",
        "flows.run",
        "flows.node",
        # Trading.
        "trading.changed",
        "trading.approval.requested",
        "trading.order.finished",
        "trading.dca.changed",
        "trading.dca.run",
        "trading.trigger.changed",
        "trading.trigger.fired",
        "trading.bracket.changed",
        "trading.integrity.alert",
        # To one node's own connection: a command to run (``gateway.node_invoke``).
        "node.invoke.request",
        # Channel-kind connections only (``agentos.channels.websocket``).
        "channel.message",
        "channel.edit",
        "channel.delete",
    }
)


@dataclass(frozen=True)
class EventFamily:
    """Names ``prefix + member``; ``source`` says where the members come from."""

    prefix: str
    source: str
    members: Callable[[], tuple[str, ...]]

    def names(self) -> tuple[str, ...]:
        return tuple(self.prefix + member for member in self.members())


def _agent_event_kinds() -> tuple[str, ...]:
    from agentos.engine.types import AgentEvent

    kinds = []
    for cls in typing.get_args(AgentEvent):
        (kind,) = (f.default for f in dataclasses.fields(cls) if f.name == "kind")
        kinds.append(str(kind))
    return tuple(kinds)


def _task_statuses() -> tuple[str, ...]:
    from agentos.session.models import AgentTaskStatus

    return tuple(status.value for status in AgentTaskStatus)


def _task_group_phases() -> tuple[str, ...]:
    from agentos.gateway.background_completion import TaskGroupPhase

    return tuple(str(phase) for phase in typing.get_args(TaskGroupPhase))


FAMILIES: tuple[EventFamily, ...] = (
    EventFamily("session.event.", "agentos.engine.types.AgentEvent kinds", _agent_event_kinds),
    EventFamily("task.", "agentos.session.models.AgentTaskStatus", _task_statuses),
    EventFamily(
        "session.event.task_group.",
        "agentos.gateway.background_completion.TaskGroupPhase",
        _task_group_phases,
    ),
)


@cache
def _registered() -> frozenset[str]:
    names = set(FIXED_EVENTS)
    for family in FAMILIES:
        names.update(family.names())
    return frozenset(names)


def event_names() -> list[str]:
    """Every event name the gateway may send, sorted."""

    return sorted(_registered())


def is_registered(event: str) -> bool:
    return event in _registered()


class UnregisteredEventError(RuntimeError):
    """An event name that is not in the registry, sent under ``strict``."""


#: Names ``observe`` has logged, so each is logged once per process.
_reported: set[str] = set()
#: Refused names kept between two :func:`take_rejected` calls; the rest are
#: only logged, so a strict process nobody drains stays bounded.
MAX_REJECTED = 100
#: Names ``strict`` refused since the last :func:`take_rejected`.
_rejected: list[str] = []


def take_rejected() -> list[str]:
    """The names ``strict`` refused since the last call, and forget them."""

    rejected = list(_rejected)
    _rejected.clear()
    return rejected


def check_event(event: str) -> None:
    """Check one outgoing event name as ``AGENTOS_RPC_CONTRACT`` says.

    Raises only under ``strict``, also when the registry itself cannot be
    built (the error names the cause); under ``observe`` it never raises.
    """

    mode = contract_mode()
    if mode is ContractMode.OFF:
        return
    if mode is ContractMode.STRICT:
        try:
            registered = is_registered(event)
        except Exception as exc:
            if len(_rejected) < MAX_REJECTED:
                _rejected.append(event)
            log.error("gateway.event_registry_failed", event_name=event, exc_info=True)
            raise UnregisteredEventError(
                f"the gateway event registry cannot be built ({type(exc).__name__}: {exc}), "
                f"so {event!r} cannot be checked: see FAMILIES in "
                "agentos/gateway/contract/events.py"
            ) from exc
        if not registered:
            if len(_rejected) < MAX_REJECTED:
                _rejected.append(event)
            log.error("gateway.event_unregistered", event_name=event)
            raise UnregisteredEventError(
                f"{event!r} is not a registered gateway event: add it to FIXED_EVENTS "
                "in agentos/gateway/contract/events.py (or to the source of its family)"
            )
        return
    try:
        if is_registered(event) or event in _reported:
            return
        _reported.add(event)
        log.warning("gateway.event_unregistered", event_name=event)
    except Exception:  # noqa: BLE001 - observing must never break delivery
        return


def fan_out_allowed(event: str) -> bool:
    """Check a name once at the entry of a fan-out, which may reach no one.

    Called before a fan-out looks for recipients or records the event for
    replay, so a name is checked whether or not anyone is connected, and a
    refused one is never replayed. False only under ``strict`` for an
    unregistered name (refused and kept by :func:`check_event`); a fan-out
    never raised, and still does not.
    """

    try:
        check_event(event)
    except UnregisteredEventError:
        return False
    return True
