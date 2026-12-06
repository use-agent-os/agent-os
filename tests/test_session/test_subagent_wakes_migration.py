"""``V027``: wakes left in ``subagent_wakes`` become ``turn_deliveries`` rows.

* Every row comes over as it stands, whatever its state.
* A wake that was owed is sent once; one already sent or dropped is not sent
  again; a group still waiting for its children wakes its parent once.
* Applying the migration again changes nothing, not even a wake that moved on
  in between.
* The old table is left alone, and rolling back writes the wakes back to it.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from agentos.gateway.subagent_wakes import (
    SubagentWakeOutbox,
    SubagentWakeWorker,
    group_key,
)
from agentos.persistence.migrator import apply_pending
from agentos.session.storage import SessionStorage
from tests.test_gateway.wake_rows import wake_row

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
PARENT = "agent:main:webchat:direct:wake-parent"
OTHER = "agent:main:webchat:direct:someone-else"
HELD = "parent_recovering"
# Fixed epoch ms: the outbox reads this clock, never the system's.
T0 = 1_700_000_000_000
PROVENANCE = {"kind": "internal_system", "source_tool": "subagent_announce"}
PAYLOADS = [{"session_key": "agent:main:subagent:a", "result": "found it"}]

#: (task, parent, state, reason, attempts, next_attempt_at, last_error)
LEGACY: tuple[tuple[str, str, str, str | None, int, int, str | None], ...] = (
    ("waiting", PARENT, "awaiting", None, 0, T0, None),
    ("written", PARENT, "pending", None, 0, T0, None),
    ("retrying", OTHER, "pending", None, 2, T0 + 5_000, "RuntimeError: draining"),
    ("sent", PARENT, "delivered", None, 1, T0, None),
    ("held", PARENT, "dropped", HELD, 0, T0, None),
    ("aborted", PARENT, "dropped", "parent_aborted", 0, T0, None),
)


def _migration() -> Any:
    path = MIGRATIONS / "V027__subagent_wakes_to_turn_deliveries.py"
    spec = importlib.util.spec_from_file_location("v027_subagent_wakes", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(module)
    return module


def _message(task: str, state: str) -> str:
    return f"results of {task}" if state in ("pending", "delivered") else ""


async def _legacy_db(path: Path) -> None:
    """A database as the code before the move left it: wakes in their own table."""

    storage = SessionStorage(str(path))
    await storage.connect()
    await storage.close()
    conn = sqlite3.connect(path)
    for index, (task, parent, state, reason, attempts, due_at, error) in enumerate(LEGACY):
        written = state in ("pending", "delivered")
        conn.execute(
            "INSERT INTO subagent_wakes (group_key, parent_session_key, parent_task_id, state,"
            " message, provenance, payloads, attempts, next_attempt_at, reason, last_error,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                group_key(parent, task),
                parent,
                task,
                state,
                _message(task, state),
                '{"kind": "internal_system", "source_tool": "subagent_announce"}'
                if written
                else "{}",
                '[{"session_key": "agent:main:subagent:a", "result": "found it"}]'
                if written
                else "[]",
                attempts,
                due_at,
                reason,
                error,
                T0 - 10_000 + index,
                T0 - 5_000 + index,
            ),
        )
    conn.commit()
    conn.close()


def _apply(path: Path, *, rollback: bool = False) -> None:
    apply_step, rollback_step = _migration().steps[0]
    conn = sqlite3.connect(path)
    (rollback_step if rollback else apply_step)(conn)
    conn.commit()
    conn.close()


def _legacy_rows(path: Path) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT * FROM subagent_wakes ORDER BY group_key").fetchall()
    conn.close()
    return rows


def _delivery_count(path: Path) -> int:
    conn = sqlite3.connect(path)
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM turn_deliveries WHERE kind = 'subagent_wake'"
    ).fetchone()
    conn.close()
    return int(count)


@pytest.fixture
async def legacy(tmp_path: Path) -> Path:
    path = tmp_path / "sessions.sqlite"
    await _legacy_db(path)
    return path


class _Woken:
    """Stands in for the announce flow's sender: the parent's wake turns."""

    def __init__(self) -> None:
        self.turns: list[tuple[str, str | None, str]] = []

    async def __call__(self, row: dict[str, Any], report: Any) -> None:
        self.turns.append((row["parent_session_key"], row["parent_task_id"], row["message"]))
        await report(None)


async def _open(path: Path) -> SessionStorage:
    storage = SessionStorage(str(path))
    await storage.connect()
    return storage


async def test_every_row_comes_over_as_it_stands(legacy: Path) -> None:
    _apply(legacy)

    storage = await _open(legacy)
    try:
        for index, (task, parent, state, reason, attempts, due_at, error) in enumerate(LEGACY):
            row = await wake_row(storage, group_key(parent, task))
            assert row is not None, task
            written = state in ("pending", "delivered")
            assert row == {
                "group_key": group_key(parent, task),
                "parent_session_key": parent,
                "parent_task_id": task,
                "state": state,
                "message": _message(task, state),
                "provenance": PROVENANCE if written else {},
                "payloads": PAYLOADS if written else [],
                "attempts": attempts,
                "next_attempt_at": due_at,
                "reason": reason,
                "last_error": error,
                "created_at": T0 - 10_000 + index,
                "updated_at": T0 - 5_000 + index,
                "delivery_id": f"subagent_wake:{group_key(parent, task)}",
                # The age limit of a wake already written still counts from then.
                "staged_at": T0 - 10_000 + index if written else None,
            }, task
    finally:
        await storage.close()


async def test_each_parent_is_woken_once_for_what_it_was_owed(legacy: Path) -> None:
    _apply(legacy)

    storage = await _open(legacy)
    try:
        now = [T0 + 10_000]
        outbox = SubagentWakeOutbox(storage, clock=lambda: now[0])
        woken = _Woken()
        worker = SubagentWakeWorker(outbox, woken)

        assert await worker.run_once() == 2
        now[0] += 60_000
        assert await worker.run_once() == 0

        # The two wakes that were written and not yet sent, each once.
        assert sorted(woken.turns) == [
            (OTHER, "retrying", "results of retrying"),
            (PARENT, "written", "results of written"),
        ]
        for task, parent in (("written", PARENT), ("retrying", OTHER)):
            row = await outbox.row(parent_session_key=parent, parent_task_id=task)
            assert row is not None and row["state"] == "delivered"

        async def claim(task: str) -> bool:
            return await outbox.claim(
                parent_session_key=PARENT,
                parent_task_id=task,
                message=f"results of {task}",
                provenance=PROVENANCE,
                payloads=PAYLOADS,
            )

        # A group that already woke its parent, or must not, stays that way...
        for task in ("sent", "aborted", "held", "written"):
            assert await claim(task) is False, task
        # ... the one still waiting for its children wakes it, once ...
        assert await claim("waiting") is True
        assert await claim("waiting") is False
        # ... and the one only held back can still be let go.
        await outbox.reopen(parent_session_key=PARENT, parent_task_id="held", reason=HELD)
        assert await claim("held") is True
    finally:
        await storage.close()


async def test_applying_it_again_changes_nothing(legacy: Path) -> None:
    _apply(legacy)
    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 10_000)
        woken = _Woken()
        assert await SubagentWakeWorker(outbox, woken).run_once() == 2
    finally:
        await storage.close()

    _apply(legacy)

    assert _delivery_count(legacy) == len(LEGACY)
    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 20_000)
        # What was sent in between is not owed again.
        assert await SubagentWakeWorker(outbox, woken).run_once() == 0
        assert len(woken.turns) == 2
        row = await outbox.row(parent_session_key=PARENT, parent_task_id="written")
        assert row is not None and row["state"] == "delivered"
    finally:
        await storage.close()


async def test_the_old_table_is_left_as_it_was(legacy: Path) -> None:
    before = _legacy_rows(legacy)

    _apply(legacy)
    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 10_000)
        await SubagentWakeWorker(outbox, _Woken()).run_once()
    finally:
        await storage.close()

    assert _legacy_rows(legacy) == before


async def test_rolling_back_writes_the_wakes_back_as_they_stand(legacy: Path) -> None:
    _apply(legacy)
    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 10_000)
        await SubagentWakeWorker(outbox, _Woken()).run_once()
        await outbox.await_group(parent_session_key=PARENT, parent_task_id="since")
    finally:
        await storage.close()

    _apply(legacy, rollback=True)

    assert _delivery_count(legacy) == 0
    conn = sqlite3.connect(legacy)
    states = dict(conn.execute("SELECT parent_task_id, state FROM subagent_wakes").fetchall())
    (message, payloads) = conn.execute(
        "SELECT message, payloads FROM subagent_wakes WHERE parent_task_id = 'written'"
    ).fetchone()
    conn.close()
    assert states == {
        "waiting": "awaiting",
        "written": "delivered",
        "retrying": "delivered",
        "sent": "delivered",
        "held": "dropped",
        "aborted": "dropped",
        "since": "awaiting",
    }
    assert message == "results of written"
    assert payloads == '[{"session_key": "agent:main:subagent:a", "result": "found it"}]'


async def test_a_row_with_unreadable_json_still_comes_over(legacy: Path) -> None:
    conn = sqlite3.connect(legacy)
    conn.execute(
        "UPDATE subagent_wakes SET provenance = 'not json', payloads = '{}' "
        "WHERE parent_task_id = 'written'"
    )
    conn.commit()
    conn.close()

    _apply(legacy)

    storage = await _open(legacy)
    try:
        row = await wake_row(storage, group_key(PARENT, "written"))
        assert row is not None
        assert (row["state"], row["message"]) == ("pending", "results of written")
        assert (row["provenance"], row["payloads"]) == ({}, [])
    finally:
        await storage.close()


async def test_a_database_without_the_tables_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "empty.sqlite"
    sqlite3.connect(path).close()

    _apply(path)
    _apply(path, rollback=True)

    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall() == []
    conn.close()


async def test_the_gateways_migrator_moves_the_wakes_once(legacy: Path) -> None:
    """The path a gateway start takes: every pending migration, then never again."""

    applied = apply_pending(str(legacy), MIGRATIONS)
    assert "V027__subagent_wakes_to_turn_deliveries" in applied
    assert _delivery_count(legacy) == len(LEGACY)

    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 10_000)
        woken = _Woken()
        assert await SubagentWakeWorker(outbox, woken).run_once() == 2
    finally:
        await storage.close()

    assert apply_pending(str(legacy), MIGRATIONS) == []
    storage = await _open(legacy)
    try:
        outbox = SubagentWakeOutbox(storage, clock=lambda: T0 + 20_000)
        assert await SubagentWakeWorker(outbox, woken).run_once() == 0
        assert len(woken.turns) == 2
    finally:
        await storage.close()
