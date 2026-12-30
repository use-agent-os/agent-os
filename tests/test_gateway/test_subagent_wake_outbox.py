"""Parent wakes go through a durable outbox (``subagent-lifecycle`` spec).

A wake is recorded before it is sent, becomes ``delivered`` only once the task
runtime accepted it, is retried with backoff when it was not, survives a
restart, and is never delivered twice for the same spawn group.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway import subagent_announce
from agentos.gateway.subagent_announce import _send_parent_wake, _tracker
from agentos.gateway.subagent_wakes import (
    BACKOFF_S,
    CLAIM_LEASE_S,
    MAX_PENDING_AGE_S,
    SubagentWakeOutbox,
    SubagentWakeWorker,
    group_key,
    set_wake_outbox,
)
from agentos.session.storage import SessionStorage
from tests.test_gateway.wake_rows import wake_row

PARENT = "agent:main:webchat:outbox-parent"
TASK = "task-outbox-parent"
PAYLOADS = [
    {
        "type": "subagent_completion",
        "child_session_key": "agent:main:subagent:c1",
        "task_id": "task-c1",
        "status": "succeeded",
        "terminal_reason": "done",
        "parent_task_id": TASK,
        "result": "child result",
    }
]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


class _Runtime:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.sent: list[tuple[str, str]] = []

    async def send(self, session_key: str, message: str, **kwargs: Any) -> Any:
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("task runtime is draining")
        self.sent.append((session_key, message))
        return SimpleNamespace(task_id=f"wake-{len(self.sent)}")


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture(autouse=True)
def _clean() -> Any:
    _tracker.evict(PARENT)
    subagent_announce.set_background_completion_manager(None)
    yield
    set_wake_outbox(None)
    _tracker.evict(PARENT)
    subagent_announce.set_background_completion_manager(None)


def _install(storage: SessionStorage, clock: _Clock) -> SubagentWakeOutbox:
    outbox = SubagentWakeOutbox(storage, clock=clock)
    set_wake_outbox(outbox)
    return outbox


async def _row(storage: SessionStorage) -> dict[str, Any]:
    row = await wake_row(storage, group_key(PARENT, TASK))
    assert row is not None
    return row


# ----------------------------------------------------------------- the rows


async def test_a_wake_is_recorded_once_and_comes_due_after_its_lease(
    storage: SessionStorage,
) -> None:
    clock = _Clock()
    outbox = SubagentWakeOutbox(storage, clock=clock)

    async def claim(message: str, provenance: dict[str, Any], payloads: list[Any]) -> bool:
        return await outbox.claim(
            parent_session_key=PARENT,
            parent_task_id=TASK,
            message=message,
            provenance=provenance,
            payloads=payloads,
        )

    created = await claim("m", {"k": 1}, PAYLOADS)
    again = await claim("other", {}, [])

    assert created is True and again is False
    row = await _row(storage)
    assert row["state"] == "pending" and row["message"] == "m"
    assert row["provenance"] == {"k": 1} and row["payloads"] == PAYLOADS
    # Its first sender holds it for the lease; the worker takes it after.
    outbox.release(PARENT, TASK)
    assert await outbox.due() == []
    clock.advance(CLAIM_LEASE_S)
    assert [r["group_key"] for r in await outbox.due()] == [group_key(PARENT, TASK)]
    await outbox.delivered(PARENT, TASK)
    clock.advance(3600)
    assert await outbox.due() == []


# ----------------------------------------------------------------- delivery


async def test_wake_is_delivered_and_recorded(storage: SessionStorage) -> None:
    _install(storage, _Clock())
    runtime = _Runtime()

    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)

    assert len(runtime.sent) == 1
    assert (await _row(storage))["state"] == "delivered"


async def test_a_delivered_group_is_not_woken_again_after_a_restart(
    storage: SessionStorage,
) -> None:
    _install(storage, _Clock())
    runtime = _Runtime()
    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)

    _tracker.evict(PARENT)  # a new process: nothing remembered in memory
    _install(storage, _Clock())
    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)

    assert len(runtime.sent) == 1


async def test_a_transient_failure_is_retried_by_the_worker(storage: SessionStorage) -> None:
    clock = _Clock()
    outbox = _install(storage, clock)
    runtime = _Runtime(failures=1)

    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)

    row = await _row(storage)
    assert runtime.sent == []
    assert row["state"] == "pending" and row["attempts"] == 1
    assert "draining" in row["last_error"]

    async def deliver(pending: dict[str, Any], report: Any) -> None:
        await subagent_announce.deliver_pending_wake(pending, report, task_runtime=runtime)

    worker = SubagentWakeWorker(outbox, deliver)
    assert await worker.run_once() == 0  # not due yet: backoff
    clock.advance(BACKOFF_S[0])
    assert await worker.run_once() == 1

    assert len(runtime.sent) == 1
    assert (await _row(storage))["state"] == "delivered"


async def test_backoff_grows_and_an_old_wake_is_dropped(storage: SessionStorage) -> None:
    clock = _Clock()
    outbox = _install(storage, clock)
    await outbox.claim(
        parent_session_key=PARENT, parent_task_id=TASK, message="m", provenance={}, payloads=[]
    )

    delays = []
    for _ in range(5):
        before = clock.now
        await outbox.failed(PARENT, TASK, "boom")
        delays.append(((await _row(storage))["next_attempt_at"] - before) / 1000)
        clock.advance(1)
    assert delays == [BACKOFF_S[0], BACKOFF_S[1], BACKOFF_S[2], BACKOFF_S[3], BACKOFF_S[3]]

    clock.advance(MAX_PENDING_AGE_S)
    await outbox.failed(PARENT, TASK, "still down")
    row = await _row(storage)
    assert row["state"] == "dropped" and row["reason"] == "delivery_timeout"


async def test_a_wake_cut_off_by_a_restart_is_sent_by_the_next_process(
    storage: SessionStorage,
) -> None:
    clock = _Clock()
    first = _install(storage, clock)
    # The first process recorded the wake and died before sending it.
    await first.claim(
        parent_session_key=PARENT,
        parent_task_id=TASK,
        message="wake up",
        provenance={"kind": "internal_system"},
        payloads=PAYLOADS,
    )

    second = _install(storage, clock)  # new process: empty in-flight set
    runtime = _Runtime()

    async def deliver(pending: dict[str, Any], report: Any) -> None:
        await subagent_announce.deliver_pending_wake(pending, report, task_runtime=runtime)

    worker = SubagentWakeWorker(second, deliver)
    assert await worker.run_once() == 0  # the first sender's lease is still running
    clock.advance(CLAIM_LEASE_S)
    assert await worker.run_once() == 1
    assert runtime.sent == [(PARENT, "wake up")]


async def test_the_worker_does_not_resend_a_wake_this_process_is_sending(
    storage: SessionStorage,
) -> None:
    clock = _Clock()
    outbox = _install(storage, clock)
    await outbox.claim(
        parent_session_key=PARENT, parent_task_id=TASK, message="m", provenance={}, payloads=[]
    )
    clock.advance(CLAIM_LEASE_S + 60)
    calls: list[str] = []

    async def deliver(pending: dict[str, Any], report: Any) -> None:
        calls.append(pending["group_key"])

    assert await SubagentWakeWorker(outbox, deliver).run_once() == 0
    assert calls == []


async def test_completion_manager_path_records_the_runtime_outcome(
    storage: SessionStorage,
) -> None:
    _install(storage, _Clock())

    class _Manager:
        def __init__(self, error: BaseException | None) -> None:
            self.error = error
            self.calls = 0

        async def send_parent_wake(self, *, on_enqueue_result: Any = None, **kwargs: Any) -> None:
            self.calls += 1
            await on_enqueue_result(self.error)

    failing = _Manager(RuntimeError("enqueue refused"))
    await _send_parent_wake(
        PARENT, TASK, PAYLOADS, task_runtime=_Runtime(), completion_manager=failing
    )
    row = await _row(storage)
    assert row["state"] == "pending" and "enqueue refused" in row["last_error"]

    ok = _Manager(None)
    subagent_announce.set_background_completion_manager(ok)
    outbox = subagent_announce.get_wake_outbox()
    assert outbox is not None
    await subagent_announce.deliver_pending_wake(
        row, outbox.reporter(PARENT, TASK), task_runtime=_Runtime()
    )
    assert ok.calls == 1
    assert (await _row(storage))["state"] == "delivered"


async def test_an_aborted_parent_group_is_dropped_and_never_woken(
    storage: SessionStorage,
) -> None:
    outbox = _install(storage, _Clock())
    await outbox.drop(parent_session_key=PARENT, parent_task_id=TASK, reason="parent_aborted")
    runtime = _Runtime()

    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)

    assert runtime.sent == []
    row = await _row(storage)
    assert row["state"] == "dropped" and row["reason"] == "parent_aborted"


async def test_without_an_outbox_the_previous_behaviour_is_kept() -> None:
    set_wake_outbox(None)
    runtime = _Runtime(failures=1)

    with pytest.raises(RuntimeError):
        await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)


# ------------------------------------------------------- review regressions


async def test_sending_never_waits_for_the_parent_task_to_release(
    storage: SessionStorage,
) -> None:
    # The completion manager enqueues the wake only once the parent's task has
    # released. The sender can be that very task (a parent closing its spawn
    # group from sessions_yield): waiting for the outcome deadlocked it.
    clock = _Clock()
    outbox = _install(storage, clock)

    class _DeferringManager:
        def __init__(self) -> None:
            self.reports: list[Any] = []

        async def send_parent_wake(self, *, on_enqueue_result: Any = None, **_: Any) -> None:
            self.reports.append(on_enqueue_result)  # called once the parent released

    manager = _DeferringManager()
    await asyncio.wait_for(
        _send_parent_wake(
            PARENT, TASK, PAYLOADS, task_runtime=_Runtime(), completion_manager=manager
        ),
        timeout=1,
    )

    assert (await _row(storage))["state"] == "pending"
    clock.advance(CLAIM_LEASE_S + 60)
    calls: list[str] = []

    async def deliver(pending: dict[str, Any], report: Any) -> None:
        calls.append(pending["group_key"])

    assert await SubagentWakeWorker(outbox, deliver).run_once() == 0  # still ours
    assert calls == []

    await manager.reports[0](None)  # the parent released; the runtime took it
    assert (await _row(storage))["state"] == "delivered"


async def test_a_parent_closing_its_own_group_is_not_deadlocked(
    storage: SessionStorage,
) -> None:
    # The real runtime and completion manager: the parent's own turn sends the
    # wake for its group; the wake is enqueued after that turn ends.
    from agentos.gateway.background_completion import BackgroundCompletionManager
    from agentos.gateway.routing import RouteEnvelope, SourceKind
    from agentos.gateway.task_runtime import TaskRuntime

    _install(storage, _Clock())
    manager = BackgroundCompletionManager(session_manager=SimpleNamespace())
    runs: list[str] = []
    returned: list[bool] = []

    class _Records:
        def __init__(self) -> None:
            self.rows: dict[str, Any] = {}

        async def create_agent_task(self, record: Any) -> None:
            self.rows[record.task_id] = record

        async def get_agent_task(self, task_id: str) -> Any:
            return self.rows.get(task_id)

        async def list_agent_tasks(self, **_: Any) -> list[Any]:
            return list(self.rows.values())

        async def update_agent_task(self, task_id: str, **fields: Any) -> None:
            record = self.rows.get(task_id)
            if record is not None:
                for key, value in fields.items():
                    setattr(record, key, value)

    runtime: TaskRuntime

    async def handler(run: Any) -> None:
        runs.append(run.message)
        if len(runs) == 1:
            await asyncio.wait_for(
                _send_parent_wake(
                    PARENT,
                    run.task_id,
                    PAYLOADS,
                    task_runtime=runtime,
                    completion_manager=manager,
                ),
                timeout=2,
            )
            returned.append(True)

    runtime = TaskRuntime(storage=_Records(), turn_handler=handler)
    handle = await runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM,
            source_name="test",
            agent_id="main",
            session_key=PARENT,
        ),
        "spawn, then yield",
        run_kind="default",
    )
    await runtime.wait(handle.task_id, timeout=5)

    assert returned == [True]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3
    while len(runs) < 2:
        assert loop.time() < deadline, "the wake was never enqueued"
        await asyncio.sleep(0.01)
    row = await wake_row(storage, group_key(PARENT, handle.task_id))
    assert row is not None and row["state"] == "delivered"
    await manager.close(timeout=1)


async def test_wakes_without_a_parent_task_are_not_collapsed(storage: SessionStorage) -> None:
    # Without a parent task there is no spawn group to key a row by; every
    # such wake is sent, as before the outbox.
    _install(storage, _Clock())
    runtime = _Runtime()

    for _ in range(3):
        await _send_parent_wake(PARENT, None, PAYLOADS, task_runtime=runtime)

    assert len(runtime.sent) == 3
    assert await wake_row(storage, group_key(PARENT, None)) is None


async def test_a_row_dropped_during_delivery_stays_dropped(storage: SessionStorage) -> None:
    outbox = _install(storage, _Clock())
    await outbox.claim(
        parent_session_key=PARENT, parent_task_id=TASK, message="m", provenance={}, payloads=[]
    )
    await outbox.drop(parent_session_key=PARENT, parent_task_id=TASK, reason="parent_aborted")

    await outbox.delivered(PARENT, TASK)

    row = await _row(storage)
    assert row["state"] == "dropped" and row["reason"] == "parent_aborted"


async def test_a_cancelled_sender_leaves_the_wake_to_the_worker(storage: SessionStorage) -> None:
    clock = _Clock()
    outbox = _install(storage, clock)

    class _Cancelling(_Runtime):
        async def send(self, session_key: str, message: str, **kwargs: Any) -> Any:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=_Cancelling())

    runtime = _Runtime()

    async def deliver(pending: dict[str, Any], report: Any) -> None:
        await subagent_announce.deliver_pending_wake(pending, report, task_runtime=runtime)

    clock.advance(CLAIM_LEASE_S)
    assert await SubagentWakeWorker(outbox, deliver).run_once() == 1
    assert len(runtime.sent) == 1
    assert (await _row(storage))["state"] == "delivered"


async def test_only_a_wake_held_for_recovery_is_reopened(storage: SessionStorage) -> None:
    outbox = _install(storage, _Clock())
    runtime = _Runtime()
    await outbox.drop(parent_session_key=PARENT, parent_task_id=TASK, reason="parent_aborted")
    await outbox.reopen(parent_session_key=PARENT, parent_task_id=TASK, reason="parent_recovering")
    assert (await _row(storage))["state"] == "dropped"
    await _send_parent_wake(PARENT, TASK, PAYLOADS, task_runtime=runtime)
    assert runtime.sent == []  # an aborted parent is still never woken

    other = "task-held"
    await outbox.drop(parent_session_key=PARENT, parent_task_id=other, reason="parent_recovering")
    held = await outbox.dropped(parent_session_key=PARENT, reason="parent_recovering")
    assert [row["parent_task_id"] for row in held] == [other]
    await outbox.reopen(parent_session_key=PARENT, parent_task_id=other, reason="parent_recovering")
    row = await wake_row(storage, group_key(PARENT, other))
    assert row is not None and (row["state"], row["reason"]) == ("awaiting", None)
    # Back to awaiting, the group wakes its parent once.
    payloads = [{**PAYLOADS[0], "parent_task_id": other}]
    await _send_parent_wake(PARENT, other, payloads, task_runtime=runtime)
    await _send_parent_wake(PARENT, other, payloads, task_runtime=runtime)
    assert len(runtime.sent) == 1


@pytest.mark.parametrize("resumed", [False, True])
async def test_a_recovery_settling_while_a_hold_is_written(
    storage: SessionStorage, resumed: bool
) -> None:
    # The recovery ends between the announce deciding to hold the wake and
    # the hold reaching the outbox. Settled without a resumed turn, the wake
    # must not stay dropped; after a resumed turn, it must, for good.
    outbox = _install(storage, _Clock())
    write_drop = outbox.drop

    async def drop_then_settle(**kwargs: Any) -> None:
        await write_drop(**kwargs)
        await subagent_announce.settle_wakes_held_for_recovery(
            PARENT, resumed=resumed, held_since_ms=0, session_manager=None, task_runtime=_Runtime()
        )

    outbox.drop = drop_then_settle  # type: ignore[method-assign]
    held = await subagent_announce._drop_wake_for_recovering_parent(PARENT, TASK)

    row = await _row(storage)
    if resumed:
        assert held is True
        assert (row["state"], row["reason"]) == ("dropped", "parent_resumed")
        # A later recovery of the parent that resumes nothing leaves it be.
        woken = await subagent_announce.settle_wakes_held_for_recovery(
            PARENT, resumed=False, held_since_ms=0, session_manager=None, task_runtime=_Runtime()
        )
        assert woken == 0 and (await _row(storage))["state"] == "dropped"
    else:
        # Not held: the caller wakes the parent as for any closed group.
        assert held is False and row["state"] == "awaiting"
    assert not _tracker.is_held(PARENT, TASK)


async def test_a_resumed_turn_makes_its_held_wakes_final(storage: SessionStorage) -> None:
    outbox = _install(storage, _Clock())
    assert await subagent_announce._drop_wake_for_recovering_parent(PARENT, TASK) is True
    assert _tracker.is_held(PARENT, TASK)

    await subagent_announce.settle_wakes_held_for_recovery(
        PARENT, resumed=True, held_since_ms=0, session_manager=None, task_runtime=_Runtime()
    )

    assert not _tracker.is_held(PARENT, TASK)
    row = await _row(storage)
    assert (row["state"], row["reason"]) == ("dropped", "parent_resumed")
    await outbox.reopen(parent_session_key=PARENT, parent_task_id=TASK, reason="parent_recovering")
    assert (await _row(storage))["state"] == "dropped"


async def test_settling_drops_a_hold_older_than_the_age_limit_and_settles_a_newer_one(
    storage: SessionStorage,
) -> None:
    # A recovery ending without a resumed turn (expired at boot included)
    # settles each hold by its own age, as the orphaned-hold sweep does: the
    # old one is given the final expired reason and never reopened -- also
    # though this process still holds it in memory -- and the newer one is
    # reopened as usual.
    clock = _Clock()
    _install(storage, clock)
    assert await subagent_announce._drop_wake_for_recovering_parent(PARENT, TASK) is True
    clock.advance(48 * 3600)
    newer = "task-held-later"
    assert await subagent_announce._drop_wake_for_recovering_parent(PARENT, newer) is True
    assert _tracker.is_held(PARENT, TASK) and _tracker.is_held(PARENT, newer)

    woken = await subagent_announce.settle_wakes_held_for_recovery(
        PARENT,
        resumed=False,
        held_since_ms=clock.now - 24 * 60 * 60 * 1000,
        session_manager=None,
        task_runtime=_Runtime(),
    )

    # No session manager, so no group payloads: the newer wake is reopened
    # (awaiting its announce) rather than sent here.
    assert woken == 0
    assert not _tracker.is_held(PARENT, TASK) and not _tracker.is_held(PARENT, newer)
    row = await _row(storage)
    assert (row["state"], row["reason"]) == ("dropped", "parent_recovery_expired")
    newer_row = await wake_row(storage, group_key(PARENT, newer))
    assert newer_row is not None and (newer_row["state"], newer_row["reason"]) == (
        "awaiting",
        None,
    )
