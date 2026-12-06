"""The wake rows of spawn groups in session storage: how long they live.

They are ``turn_deliveries`` rows of kind ``subagent_wake``, written through
``SubagentWakeOutbox``. They go with the parent session they are owed to, and
finished ones are pruned after a while.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from agentos.gateway.subagent_wakes import SubagentWakeOutbox, group_key
from agentos.session.models import SessionNode
from agentos.session.storage import SessionStorage
from tests.test_gateway.wake_rows import wake_row, wake_rows

# Fixed epoch ms so the tests never read the system clock.
_T0 = 1_700_000_000_000
PARENT = "agent:main:webchat:direct:wake-parent"
OTHER = "agent:main:webchat:direct:someone-else"


class _Clock:
    def __init__(self) -> None:
        self.now = _T0

    def __call__(self) -> int:
        return self.now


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
def outbox(storage: SessionStorage, clock: _Clock) -> SubagentWakeOutbox:
    return SubagentWakeOutbox(storage, clock=clock)


async def _wake(
    outbox: SubagentWakeOutbox, parent: str, task: str, *, state: str = "pending"
) -> None:
    """A group's wake of *parent*, left in *state*."""
    if state == "awaiting":
        await outbox.await_group(parent_session_key=parent, parent_task_id=task)
        return
    if state == "dropped":
        await outbox.drop(parent_session_key=parent, parent_task_id=task, reason="parent_aborted")
        return
    await outbox.claim(
        parent_session_key=parent,
        parent_task_id=task,
        message="wake up",
        provenance={"kind": "internal_system"},
        payloads=[{"result": "r"}],
    )
    if state == "delivered":
        await outbox.delivered(parent, task)


async def test_delete_session_removes_its_pending_wakes(
    storage: SessionStorage, outbox: SubagentWakeOutbox
) -> None:
    await storage.upsert_session(
        SessionNode(session_key=PARENT, session_id="s-1", created_at=_T0, updated_at=_T0)
    )
    await _wake(outbox, PARENT, "g-parent")
    await _wake(outbox, OTHER, "g-other")

    await storage.delete_session(PARENT)

    assert await wake_row(storage, group_key(PARENT, "g-parent")) is None
    assert [row["group_key"] for row in await wake_rows(storage, "pending")] == [
        group_key(OTHER, "g-other")
    ]


async def test_delete_session_without_a_row_still_removes_its_wakes(
    storage: SessionStorage, outbox: SubagentWakeOutbox
) -> None:
    await _wake(outbox, PARENT, "g-parent")

    await storage.delete_session(PARENT)

    assert await wake_row(storage, group_key(PARENT, "g-parent")) is None


async def test_prune_stale_sessions_removes_their_wakes(
    storage: SessionStorage, outbox: SubagentWakeOutbox
) -> None:
    await storage.upsert_session(
        SessionNode(session_key=PARENT, session_id="s-1", created_at=_T0, updated_at=_T0)
    )
    await _wake(outbox, PARENT, "g-parent", state="delivered")

    assert await storage.prune_stale_sessions(_T0 + 1) == 1
    assert await wake_row(storage, group_key(PARENT, "g-parent")) is None


async def test_an_awaiting_row_is_replaced_by_the_wake_once(
    storage: SessionStorage, outbox: SubagentWakeOutbox, clock: _Clock
) -> None:
    await _wake(outbox, PARENT, "g", state="awaiting")
    row = await wake_row(storage, group_key(PARENT, "g"))
    assert row is not None and (row["state"], row["message"]) == ("awaiting", "")

    clock.now = _T0 + 5
    created = await outbox.claim(
        parent_session_key=PARENT,
        parent_task_id="g",
        message="all children done",
        provenance={},
        payloads=[],
    )
    row = await wake_row(storage, group_key(PARENT, "g"))
    assert created is True and row is not None and row["state"] == "pending"
    assert row["message"] == "all children done" and row["updated_at"] == _T0 + 5

    clock.now = _T0 + 6
    again = await outbox.claim(
        parent_session_key=PARENT, parent_task_id="g", message="second", provenance={}, payloads=[]
    )
    row = await wake_row(storage, group_key(PARENT, "g"))
    assert again is False and row is not None and row["message"] == "all children done"


async def test_list_by_state_and_prune(
    storage: SessionStorage, outbox: SubagentWakeOutbox, clock: _Clock
) -> None:
    await _wake(outbox, PARENT, "a1", state="awaiting")
    await _wake(outbox, PARENT, "d1", state="delivered")
    await _wake(outbox, PARENT, "x1", state="dropped")
    await _wake(outbox, PARENT, "p1")
    clock.now = _T0 + 100
    await _wake(outbox, PARENT, "d2", state="delivered")

    assert [row["group_key"] for row in await outbox.awaiting()] == [group_key(PARENT, "a1")]
    clock.now = _T0 + 50
    assert await outbox.prune(retention_s=0) == 3
    left = {
        task
        for task in ("a1", "d1", "x1", "p1", "d2")
        if await wake_row(storage, group_key(PARENT, task))
    }
    assert left == {"p1", "d2"}


async def test_list_filters_by_parent_and_reason(outbox: SubagentWakeOutbox) -> None:
    for task, parent, reason in (
        ("held", PARENT, "parent_recovering"),
        ("aborted", PARENT, "parent_aborted"),
        ("other", OTHER, "parent_recovering"),
    ):
        await outbox.drop(parent_session_key=parent, parent_task_id=task, reason=reason)

    rows = await outbox.dropped(parent_session_key=PARENT, reason="parent_recovering")
    assert [row["group_key"] for row in rows] == [group_key(PARENT, "held")]
    assert len(await outbox.dropped(parent_session_key=PARENT, reason="parent_aborted")) == 1
    assert len(await outbox.dropped(parent_session_key=None, reason="parent_recovering")) == 2
