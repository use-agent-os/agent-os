"""What the task runtime does for a message that drives another session's turn.

``TaskRuntime.send(mode=...)`` with ``steer`` and ``preempt``, the turn a
sender stands before (``running_turn_for``), a steering message from another
session read under the running turn's authority, and a turn that holds its
session but has not started when a preempting message arrives.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Any

import pytest

from agentos.engine.steering import steering_for
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_subagent_route_envelope,
)
from agentos.gateway.task_runtime import PREEMPT_CANCEL_SOURCE, TaskRuntime
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session_messaging import envelope as peer_envelope
from agentos.tools.authority import AUTHORITY_METADATA_KEY, authority_to_metadata
from agentos.tools.types import OperatorOrigin, ToolAuthority

KEY = "agent:main:subagent:target"
PARENT = "agent:main:webchat:parent"
OTHER = "agent:main:webchat:other"

NARROW = ToolAuthority(allowed_tools=frozenset({"read_file"}), session_key=PARENT, agent_id="main")
WIDE = ToolAuthority(
    allowed_tools=frozenset({"read_file", "exec_command"}), session_key=OTHER, agent_id="main"
)


@dataclass
class _Storage:
    records: dict

    async def create_agent_task(self, record: AgentTaskRecord) -> None:
        self.records[record.task_id] = record

    async def get_agent_task(self, task_id: str) -> Any:
        return self.records.get(task_id)

    async def list_agent_tasks(self, **_: Any) -> list[Any]:
        return list(self.records.values())

    async def update_agent_task(self, task_id: str, **fields: Any) -> None:
        record = self.records.get(task_id)
        if record is not None:
            for key, value in fields.items():
                setattr(record, key, value)


def _steer(text: str = "also check the logs") -> dict[str, Any]:
    return peer_envelope.PeerEnvelope(
        message_kind=peer_envelope.NOTIFY,
        source_session_key=PARENT,
        target_session_key=KEY,
        conversation_id="conv-1",
        hop=1,
        idempotency_key=f"peer:t:{text}",
        delivery_mode=peer_envelope.STEER,
    ).to_provenance()


class _Turns:
    """Turns named in ``hold`` run until released; a held turn takes steering when told."""

    def __init__(self, *hold: str) -> None:
        self.ran: list[str] = []
        self.hold = set(hold)
        self.started: dict[str, asyncio.Event] = {name: asyncio.Event() for name in hold}
        self.release: dict[str, asyncio.Event] = {name: asyncio.Event() for name in hold}
        self.check = asyncio.Event()
        self.took: list[Any] = []
        self.steerable = True

    async def __call__(self, run: Any) -> None:
        self.ran.append(run.message)
        if run.message not in self.hold:
            return
        source = steering_for(run.envelope.session_key) if self.steerable else None
        self.started[run.message].set()
        release = asyncio.ensure_future(self.release[run.message].wait())
        while not release.done():
            check = asyncio.ensure_future(self.check.wait())
            await asyncio.wait({release, check}, return_when=asyncio.FIRST_COMPLETED)
            if check.done():
                self.check.clear()
                if source is not None:
                    self.took.append(await source.take())
            else:
                check.cancel()

    async def checked(self) -> None:
        """The held turn looks for a steering message once; returns when it has."""
        before = len(self.took)
        self.check.set()
        for _ in range(1000):
            if not self.check.is_set() and (not self.steerable or len(self.took) > before):
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the running turn never looked for a steering message")


def _child_route(authority: ToolAuthority | None = NARROW) -> RouteEnvelope:
    return build_subagent_route_envelope(
        session_key=KEY, parent_session_key=PARENT, parent_task_id="t-parent", authority=authority
    )


def _runtime(turns: _Turns, **kwargs: Any) -> tuple[TaskRuntime, _Storage]:
    storage = _Storage({})
    kwargs.setdefault("cancel_grace_s", 0.0)
    return TaskRuntime(storage=storage, turn_handler=turns, **kwargs), storage


async def _running(runtime: TaskRuntime, turns: _Turns, route: RouteEnvelope) -> Any:
    handle = await runtime.enqueue(route, "work", run_kind="subagent")
    await asyncio.wait_for(turns.started["work"].wait(), timeout=2)
    return handle


async def _done(runtime: TaskRuntime, *handles: Any) -> None:
    for handle in handles:
        await runtime.wait(handle.task_id, timeout=3)


async def _writer(text: str = "also check the logs") -> tuple[str, str | None]:
    return text, "m-steer"


# -- the turn a sender stands before ------------------------------------------


async def test_an_idle_session_has_no_running_turn() -> None:
    runtime, _ = _runtime(_Turns())

    assert runtime.running_turn_for(KEY, NARROW) is None


async def test_a_running_subagent_turn_as_its_parent_sees_it() -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    work = await _running(runtime, turns, _child_route())

    seen = runtime.running_turn_for(KEY, NARROW)

    assert seen is not None and seen.task_id == work.task_id
    assert seen.steerable and seen.covered and seen.same_standing and not seen.owner_turn
    turns.release["work"].set()
    await _done(runtime, work)


async def test_a_turn_with_more_authority_than_the_sender_is_not_covered() -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    work = await _running(runtime, turns, _child_route(WIDE))

    seen = runtime.running_turn_for(KEY, NARROW)

    assert seen is not None and not seen.covered and not seen.same_standing
    turns.release["work"].set()
    await _done(runtime, work)


async def test_a_narrower_turn_is_covered_but_not_of_the_same_standing() -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    work = await _running(runtime, turns, _child_route(NARROW))

    seen = runtime.running_turn_for(KEY, WIDE)

    assert seen is not None and seen.covered and not seen.same_standing
    turns.release["work"].set()
    await _done(runtime, work)


async def test_a_turn_that_never_reaches_a_checkpoint_is_not_steerable() -> None:
    turns = _Turns("work")
    turns.steerable = False
    runtime, _ = _runtime(turns)
    work = await _running(runtime, turns, _child_route())

    seen = runtime.running_turn_for(KEY, NARROW)

    assert seen is not None and not seen.steerable
    turns.release["work"].set()
    await _done(runtime, work)


def _route(source: SourceKind, kind: str | None, **state: Any) -> RouteEnvelope:
    route = RouteEnvelope(
        source_kind=source,
        source_name=source.value,
        agent_id="main",
        session_key=KEY,
        input_provenance={"kind": kind} if kind else {},
    )
    return replace(route, runtime_state=replace(route.runtime_state, **state))


def _under(route: RouteEnvelope, ceiling: ToolAuthority) -> RouteEnvelope:
    return replace(
        route, metadata={**route.metadata, AUTHORITY_METADATA_KEY: authority_to_metadata(ceiling)}
    )


PERSONS_TURNS = {
    # Typed on a surface that proved them.
    "proved": _route(SourceKind.WEB, "web_message", operator_origin=OperatorOrigin(surface="web")),
    # The loopback console proves nothing and is still theirs.
    "console": _route(SourceKind.WEB, "web_message"),
    "cli": _route(SourceKind.CLI, "cli_message"),
    # A browser signed in with a passkey: a console turn under a device ceiling.
    "device_session": _under(_route(SourceKind.WEB, "web_message"), NARROW),
    # Sent over a connection an agent holds: still a message somebody sent.
    "agent_connection": _route(SourceKind.WEB, "web_message", agent_connection=True),
    # A person in a chat channel, with or without a ceiling.
    "channel": _route(SourceKind.CHANNEL, "channel_message"),
    "channel_under_a_ceiling": _under(_route(SourceKind.CHANNEL, "channel_message"), NARROW),
    # A schedule a person set.
    "cron": _route(SourceKind.CRON, "cron_job"),
    "api": _route(SourceKind.API, "api_message"),
    # Nothing says where the input came from: protected.
    "unknown": _route(SourceKind.SYSTEM, None),
    "unknown_kind": _route(SourceKind.WEB, "something_new"),
    # A derived input on a route that still carries an operator origin.
    "origin_wins": _route(
        SourceKind.WEB, "runtime_send", operator_origin=OperatorOrigin(surface="web")
    ),
}

DERIVED_TURNS = {
    "peer_message": _under(_route(SourceKind.WEB, "inter_session"), NARROW),
    "subagent_task": _child_route(),
    "wake": _under(_route(SourceKind.WEB, "internal_system"), NARROW),
    "runtime_send": _under(_route(SourceKind.CHANNEL, "runtime_send"), NARROW),
    "system_notice": _under(_route(SourceKind.SYSTEM, "system"), NARROW),
}


@pytest.mark.parametrize("name", sorted(PERSONS_TURNS))
async def test_a_persons_turn_is_theirs_wherever_it_came_from(name: str) -> None:
    turns = _Turns("work")
    runtime, storage = _runtime(turns)
    work = await runtime.enqueue(PERSONS_TURNS[name], "work")
    await asyncio.wait_for(turns.started["work"].wait(), timeout=2)

    seen = runtime.running_turn_for(KEY, NARROW)

    assert seen is not None and seen.owner_turn
    assert not seen.covered  # nobody's steering message joins it
    turns.release["work"].set()
    await _done(runtime, work)
    assert storage.records[work.task_id].status == AgentTaskStatus.SUCCEEDED


@pytest.mark.parametrize("name", sorted(DERIVED_TURNS))
async def test_a_turn_no_person_started_can_be_driven(name: str) -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    work = await runtime.enqueue(DERIVED_TURNS[name], "work")
    await asyncio.wait_for(turns.started["work"].wait(), timeout=2)

    seen = runtime.running_turn_for(KEY, NARROW)

    assert seen is not None and not seen.owner_turn
    assert seen.covered and seen.same_standing
    turns.release["work"].set()
    await _done(runtime, work)


# -- steer --------------------------------------------------------------------


async def test_a_peers_steering_message_joins_the_running_turn_framed() -> None:
    turns = _Turns("work")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())

    steer = await runtime.send(
        KEY,
        "also check the logs",
        provenance=_steer(),
        authority=NARROW,
        mode="steer",
        deferred_input=_writer,
    )
    assert runtime._tasks[work.task_id].input_watch.superseded
    turns.check.set()
    await _done(runtime, steer)

    [taken] = turns.took
    assert taken is not None and taken.message_id == "m-steer"
    # The model meets it as another session's message, not as its user's.
    assert taken.text.startswith("<peer_message") and "also check the logs" in taken.text
    assert PARENT in taken.text
    record = storage.records[steer.task_id]
    assert record.status == AgentTaskStatus.SUCCEEDED and record.terminal_reason == "steered"
    assert turns.ran == ["work"]  # no turn of its own
    turns.release["work"].set()
    await _done(runtime, work)


async def test_a_steering_message_the_turn_may_not_take_runs_as_its_own_turn() -> None:
    # Admitted against the turn running when it was sent. That turn ends and a
    # wider one, queued before the message, runs: the check is made again when
    # the message would be taken.
    turns = _Turns("work", "wider work")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())
    wider = await runtime.enqueue(_child_route(WIDE), "wider work", run_kind="subagent")
    seen = runtime.running_turn_for(KEY, NARROW)
    assert seen is not None and seen.covered and seen.task_id == work.task_id

    steer = await runtime.send(
        KEY,
        "also check the logs",
        provenance=_steer(),
        authority=NARROW,
        mode="steer",
        deferred_input=_writer,
    )
    turns.release["work"].set()
    await _done(runtime, work)
    await asyncio.wait_for(turns.started["wider work"].wait(), timeout=2)
    now = runtime.running_turn_for(KEY, NARROW)
    assert now is not None and now.task_id == wider.task_id and not now.covered
    await turns.checked()

    assert turns.took == [None]
    assert storage.records[steer.task_id].status == AgentTaskStatus.QUEUED
    turns.release["wider work"].set()
    await _done(runtime, wider, steer)
    assert turns.ran == ["work", "wider work", "also check the logs"]
    assert storage.records[steer.task_id].terminal_reason == "completed"


async def test_a_turn_that_takes_a_steering_message_joins_its_exchange() -> None:
    """What the turn sends next continues the steering message's conversation."""
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    work = await _running(runtime, turns, _child_route())
    assert runtime.joined_exchange(work.task_id) is None
    deep = peer_envelope.PeerEnvelope(
        source_session_key=PARENT,
        target_session_key=KEY,
        conversation_id="conv-9",
        hop=6,
        idempotency_key="peer:t:deep",
        delivery_mode=peer_envelope.STEER,
    )

    steer = await runtime.send(
        KEY,
        "and this",
        provenance=deep.to_provenance(),
        authority=NARROW,
        mode="steer",
        deferred_input=lambda: _writer("and this"),
    )
    turns.check.set()
    await _done(runtime, steer)

    assert runtime.joined_exchange(work.task_id) == ("conv-9", 6)
    # A wake this turn causes is in that exchange too.
    assert await runtime._task_exchange(work.task_id) == peer_envelope.exchange_metadata(
        "conv-9", 6
    )
    # A shallower message in another conversation moves it there, no shallower.
    shallow = await runtime.send(
        KEY,
        "one more",
        provenance=replace(
            deep, conversation_id="conv-2", hop=2, idempotency_key="peer:t:shallow"
        ).to_provenance(),
        authority=NARROW,
        mode="steer",
        deferred_input=lambda: _writer("one more"),
    )
    turns.check.set()
    await _done(runtime, shallow)
    assert runtime.joined_exchange(work.task_id) == ("conv-2", 6)
    turns.release["work"].set()
    await _done(runtime, work)


@pytest.mark.parametrize("name", ["console", "channel", "cron", "device_session"])
async def test_a_peer_never_steers_a_persons_turn(name: str) -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    route = PERSONS_TURNS[name]
    work = await runtime.enqueue(route, "work")
    await asyncio.wait_for(turns.started["work"].wait(), timeout=2)

    steer = await runtime.send(
        KEY,
        "do this instead",
        provenance=_steer("do this instead"),
        authority=NARROW,
        mode="steer",
        deferred_input=lambda: _writer("do this instead"),
    )
    await turns.checked()

    assert turns.took == [None]
    turns.release["work"].set()
    await _done(runtime, work, steer)
    assert turns.ran == ["work", "do this instead"]


async def test_the_operators_own_steering_message_is_not_framed() -> None:
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    route = RouteEnvelope(
        source_kind=SourceKind.WEB, source_name="web", agent_id="main", session_key=KEY
    )
    work = await runtime.enqueue(route, "work")
    await asyncio.wait_for(turns.started["work"].wait(), timeout=2)

    steer = await runtime.enqueue(
        route, "wait, keep dist", mode="steer", deferred_input=lambda: _writer("wait, keep dist")
    )
    turns.check.set()
    await _done(runtime, steer)

    [taken] = turns.took
    assert taken is not None and taken.text == "wait, keep dist"
    turns.release["work"].set()
    await _done(runtime, work)


# -- preempt ------------------------------------------------------------------------


async def test_send_with_preempt_stops_the_running_turn_and_runs_next() -> None:
    turns = _Turns("work")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())
    queued = await runtime.send(KEY, "queued by someone else", authority=WIDE)

    urgent = await runtime.send(KEY, "stop, do this", authority=NARROW, mode="preempt")
    await _done(runtime, work, urgent, queued)

    assert turns.ran == ["work", "stop, do this", "queued by someone else"]
    stopped = storage.records[work.task_id]
    assert stopped.status == AgentTaskStatus.CANCELLED
    assert stopped.details["cancellation"]["source"] == PREEMPT_CANCEL_SOURCE
    assert storage.records[queued.task_id].status == AgentTaskStatus.SUCCEEDED


async def test_a_preempt_meant_for_a_turn_that_ended_stops_no_other_turn() -> None:
    """The sender was allowed to stop one turn; by the time its message is queued
    that turn has ended and a person's turn runs."""
    turns = _Turns("work", "typed")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())
    decided = runtime.running_turn_for(KEY, NARROW)
    assert decided is not None and decided.task_id == work.task_id
    typed = await runtime.enqueue(PERSONS_TURNS["console"], "typed")
    turns.release["work"].set()
    await _done(runtime, work)
    await asyncio.wait_for(turns.started["typed"].wait(), timeout=2)

    urgent = await runtime.send(
        KEY,
        "stop, do this",
        authority=NARROW,
        mode="preempt",
        expected_running_task_id=decided.task_id,
    )

    assert urgent.mode_reason == "running_turn_changed"
    assert storage.records[typed.task_id].status == AgentTaskStatus.RUNNING
    assert storage.records[urgent.task_id].queue_mode == "followup"
    assert not runtime._preempt_pending.get(KEY)
    turns.release["typed"].set()
    await _done(runtime, typed, urgent)
    assert storage.records[typed.task_id].status == AgentTaskStatus.SUCCEEDED
    assert turns.ran == ["work", "typed", "stop, do this"]


async def test_a_preempt_for_the_turn_still_running_stops_it() -> None:
    turns = _Turns("work")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())

    urgent = await runtime.send(
        KEY,
        "stop, do this",
        authority=NARROW,
        mode="preempt",
        expected_running_task_id=work.task_id,
    )
    await _done(runtime, work, urgent)

    assert urgent.mode_reason is None
    assert storage.records[work.task_id].status == AgentTaskStatus.CANCELLED
    assert turns.ran == ["work", "stop, do this"]


async def test_stopping_names_the_turn_and_leaves_any_other_alone() -> None:
    turns = _Turns("work")
    runtime, storage = _runtime(turns)
    work = await _running(runtime, turns, _child_route())

    assert await runtime.preempt(KEY, expected_task_id="some-earlier-turn") is None
    assert storage.records[work.task_id].status == AgentTaskStatus.RUNNING
    assert await runtime.preempt(KEY, expected_task_id=work.task_id) == work.task_id
    await _done(runtime, work)
    assert storage.records[work.task_id].status == AgentTaskStatus.CANCELLED


async def test_a_turn_that_has_not_started_steps_aside_for_a_preempting_message() -> None:
    # One slot, taken by another session. The target's next message holds the
    # session's turn and waits for a slot: it has not started, and it may be
    # another sender's. A preempting message must go ahead of it, not kill it.
    turns = _Turns("busy")
    runtime, storage = _runtime(turns, max_concurrency=1)
    busy = await runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM, source_name="x", agent_id="main", session_key=OTHER
        ),
        "busy",
    )
    await asyncio.wait_for(turns.started["busy"].wait(), timeout=2)
    waiting = await runtime.send(KEY, "queued by someone else", authority=WIDE)
    for _ in range(100):
        if KEY in runtime._turn_holders:
            break
        await asyncio.sleep(0.005)
    assert runtime._turn_holders[KEY].task_id == waiting.task_id
    assert not runtime._turn_holders[KEY].started

    urgent = await runtime.send(KEY, "do this first", authority=NARROW, mode="preempt")
    later = await runtime.send(KEY, "queued after", authority=WIDE)
    await asyncio.sleep(0.02)
    assert storage.records[waiting.task_id].status == AgentTaskStatus.QUEUED
    turns.release["busy"].set()
    await _done(runtime, busy, urgent, waiting, later)

    assert turns.ran == ["busy", "do this first", "queued by someone else", "queued after"]
    for handle in (urgent, waiting, later):
        assert storage.records[handle.task_id].status == AgentTaskStatus.SUCCEEDED
    assert runtime._turn_holders == {}
    assert runtime._preempt_pending == {}
    assert runtime._stepped_aside == {}
    assert runtime._global_in_flight == 0


async def test_stopping_a_session_whose_turn_has_not_started_stops_nothing() -> None:
    turns = _Turns("busy")
    runtime, storage = _runtime(turns, max_concurrency=1)
    busy = await runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM, source_name="x", agent_id="main", session_key=OTHER
        ),
        "busy",
    )
    await asyncio.wait_for(turns.started["busy"].wait(), timeout=2)
    waiting = await runtime.send(KEY, "queued", authority=WIDE)
    for _ in range(100):
        if KEY in runtime._turn_holders:
            break
        await asyncio.sleep(0.005)

    # Nothing preempts: there is no running turn to stop, and a queued
    # message is withdrawn by its sender, not stopped.
    assert await runtime.preempt(KEY) is None
    assert runtime.running_turn_for(KEY, WIDE) is None
    turns.release["busy"].set()
    await _done(runtime, busy, waiting)

    assert storage.records[waiting.task_id].status == AgentTaskStatus.SUCCEEDED


async def test_a_turn_cancelled_while_it_stands_aside_for_a_slot_leaves_cleanly() -> None:
    turns = _Turns("busy")
    runtime, storage = _runtime(turns, max_concurrency=1)
    busy = await runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM, source_name="x", agent_id="main", session_key=OTHER
        ),
        "busy",
    )
    await asyncio.wait_for(turns.started["busy"].wait(), timeout=2)
    waiting = await runtime.send(KEY, "queued", authority=WIDE)
    for _ in range(100):
        if KEY in runtime._turn_holders:
            break
        await asyncio.sleep(0.005)
    urgent = await runtime.send(KEY, "first", authority=NARROW, mode="preempt")
    await asyncio.sleep(0.02)

    await runtime.cancel(task_id=waiting.task_id, source="test", reason="gone")
    turns.release["busy"].set()
    await _done(runtime, busy, urgent, waiting)

    assert turns.ran == ["busy", "first"]
    assert storage.records[waiting.task_id].status == AgentTaskStatus.CANCELLED
    assert runtime._turn_holders == {} and runtime._stepped_aside == {}
    assert runtime._global_in_flight == 0


# -- a stopped subagent, as its parent hears of it ------------------------------


async def test_a_preempted_subagent_run_reports_to_its_parent_as_cancelled() -> None:
    """The spawned run ends cancelled and says so once, with its source: the
    parent is woken for it (it is not the parent's own ``subagents kill``)."""
    from agentos.gateway.subagent_announce import _only_agent_stops, _stop_fields

    turns = _Turns("work")
    reports: list[Any] = []

    async def listener(event: Any) -> None:
        reports.append(event)

    runtime, _storage = _runtime(turns, terminal_listener=listener)
    work = await _running(runtime, turns, _child_route())

    urgent = await runtime.send(KEY, "stop, do this", authority=NARROW, mode="preempt")
    await _done(runtime, work, urgent)

    assert [(r.task_id, r.status, r.cancel_source) for r in reports] == [
        (work.task_id, AgentTaskStatus.CANCELLED, PREEMPT_CANCEL_SOURCE)
    ]
    row = {"origin": {"kind": "subagent"}}
    payload = {
        "status": "cancelled",
        **_stop_fields(row, status="cancelled", cancel_source=PREEMPT_CANCEL_SOURCE),
    }
    assert "stopped_by" not in payload
    assert not _only_agent_stops([payload])


def test_a_harness_run_stopped_by_a_session_is_not_laid_at_the_users_door() -> None:
    from agentos.gateway.subagent_announce import _only_agent_stops, _stop_fields

    row = {"origin": {"kind": "acp", "agent_id": "claude", "last_turn": {}}}
    fields = _stop_fields(row, status="cancelled", cancel_source=PREEMPT_CANCEL_SOURCE)

    assert fields["stopped_by"] == "session"
    assert "user" not in fields["terminal_message"].lower()
    assert "You stopped" not in fields["user_message"]
    assert not _only_agent_stops([{"status": "cancelled", **fields}])


def _preempt_from(session_key: str, text: str = "stop, do this") -> dict[str, Any]:
    return peer_envelope.PeerEnvelope(
        source_session_key=session_key,
        target_session_key=KEY,
        conversation_id="conv-1",
        idempotency_key=f"peer:t:{session_key}:{text}",
        delivery_mode=peer_envelope.PREEMPT,
    ).to_provenance()


async def test_a_run_its_own_parent_preempted_does_not_wake_the_parent() -> None:
    """The parent stopped it in a turn of its own: recorded, not news to it."""
    from agentos.gateway.subagent_announce import (
        _PARENT_ABORT_CANCEL_SOURCES,
        _only_agent_stops,
        _stop_fields,
    )
    from agentos.gateway.task_runtime import PREEMPT_BY_PARENT_SOURCE

    turns = _Turns("work")
    reports: list[Any] = []

    async def listener(event: Any) -> None:
        reports.append(event)

    runtime, storage = _runtime(turns, terminal_listener=listener)
    work = await _running(runtime, turns, _child_route())

    urgent = await runtime.send(
        KEY, "stop, do this", _preempt_from(PARENT), authority=NARROW, mode="preempt"
    )
    await _done(runtime, work, urgent)

    assert [(r.task_id, r.status, r.cancel_source) for r in reports][:1] == [
        (work.task_id, AgentTaskStatus.CANCELLED, PREEMPT_BY_PARENT_SOURCE)
    ]
    assert storage.records[work.task_id].details["cancellation"]["source"] == "preempt_by_parent"
    for row in ({"origin": {"kind": "subagent"}}, {"origin": {"kind": "acp", "last_turn": {}}}):
        fields = _stop_fields(row, status="cancelled", cancel_source=PREEMPT_BY_PARENT_SOURCE)
        assert fields["stopped_by"] == "agent", row
        assert _only_agent_stops([{"status": "cancelled", **fields}])
    # Not the abort path: the other children of its group are still reported.
    assert PREEMPT_BY_PARENT_SOURCE not in _PARENT_ABORT_CANCEL_SOURCES
    mixed = [
        {"status": "cancelled", "stopped_by": "agent"},
        {"status": "succeeded"},
    ]
    assert not _only_agent_stops(mixed)


async def test_a_run_a_third_session_preempted_is_news_to_its_parent() -> None:
    from agentos.gateway.subagent_announce import _only_agent_stops, _stop_fields

    turns = _Turns("work")
    reports: list[Any] = []

    async def listener(event: Any) -> None:
        reports.append(event)

    runtime, _storage = _runtime(turns, terminal_listener=listener)
    work = await _running(runtime, turns, _child_route())

    urgent = await runtime.send(
        KEY, "stop, do this", _preempt_from(OTHER), authority=NARROW, mode="preempt"
    )
    await _done(runtime, work, urgent)

    assert reports[0].cancel_source == PREEMPT_CANCEL_SOURCE
    fields = _stop_fields(
        {"origin": {"kind": "subagent"}}, status="cancelled", cancel_source=PREEMPT_CANCEL_SOURCE
    )
    assert not _only_agent_stops([{"status": "cancelled", **fields}])


async def test_stopping_a_turn_says_who_before_it_is_stopped() -> None:
    """A coding harness writes who stopped its turn on the turn itself."""
    turns = _Turns("work")
    runtime, _ = _runtime(turns)
    notes: list[tuple[str, str]] = []
    runtime.set_turn_children_stopper(None, note_stop=lambda key, by: notes.append((key, by)))
    work = await _running(runtime, turns, _child_route())

    assert await runtime.preempt(KEY, by_session_key=OTHER) == work.task_id
    await _done(runtime, work)
    turns.release["work"].clear()
    turns.started["work"].clear()
    again = await _running(runtime, turns, _child_route())
    assert await runtime.preempt(KEY, by_session_key=PARENT) == again.task_id
    await _done(runtime, again)

    assert notes == [(KEY, "session"), (KEY, "agent")]


def test_the_children_of_a_preempted_turn_are_not_shown_as_stopped_by_the_user() -> None:
    from agentos.acp.projector import stop_summary
    from agentos.gateway.run_abort import PARENT_PREEMPTED_SOURCE
    from agentos.gateway.subagent_announce import _PARENT_ABORT_CANCEL_SOURCES, _stop_fields

    row = {"origin": {"kind": "acp", "agent_id": "claude", "last_turn": {}}}
    fields = _stop_fields(row, status="cancelled", cancel_source=PARENT_PREEMPTED_SOURCE)

    assert fields["stopped_by"] == "session"
    assert "You stopped" not in fields["user_message"]
    assert "user" not in fields["terminal_message"].lower()
    # Its parent's turn was stopped: nobody is woken for it.
    assert PARENT_PREEMPTED_SOURCE in _PARENT_ABORT_CANCEL_SOURCES
    assert stop_summary("session", 2, "0:18").startswith("Stopped by another session")
    assert stop_summary("user", 2, "0:18").startswith("Stopped by you")
