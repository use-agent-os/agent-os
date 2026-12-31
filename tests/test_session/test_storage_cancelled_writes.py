"""A cancelled write leaves the shared connection outside a transaction (#4638).

The database runs its statements on another thread, which no cancellation
reaches: a writer cancelled under its first statement used to find the
connection idle, skip the rollback, and leave the transaction that statement
opened a moment later to the next writer. Here every call a write makes to the
database is a cancel point: the call is held back until the cancellation has
reached the writer, so nothing depends on which thread is faster.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.compat import aiosqlite
from agentos.gateway.work_store import WorkStore
from agentos.session.models import SessionNode, SessionSummary, TranscriptEntry
from agentos.session.storage import SessionStorage

_T0 = 1_700_000_000_000
_KEY = "agent:main:webchat:direct:first"
_NEXT_KEY = "agent:main:webchat:direct:next"
#: Far more than a cancellation needs to travel through a writer's frames.
_LOOP_PASSES = 20


class _Gate:
    """Holds back the calls numbered *holds* until the loop side lets each go on."""

    def __init__(self) -> None:
        self.armed = False
        self.holds: tuple[int, ...] = ()
        self.on_hold: Callable[[threading.Event], None] = lambda release: release.set()
        self.calls: list[str] = []

    def arm(self, holds: tuple[int, ...], on_hold: Callable[[threading.Event], None]) -> None:
        self.calls = []
        self.holds, self.on_hold, self.armed = holds, on_hold, True

    def __call__(self, name: str) -> None:
        if not self.armed:
            return
        self.calls.append(name)
        if len(self.calls) in self.holds:
            release = threading.Event()
            self.on_hold(release)
            assert release.wait(30), "the event loop never released the database thread"


async def _open(path: Path, backend: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _Gate]:
    gate = _Gate()

    class GatedConnection(sqlite3.Connection):
        def execute(self, *args: Any) -> sqlite3.Cursor:
            gate("execute")
            return super().execute(*args)

        def commit(self) -> None:
            gate("commit")
            super().commit()

        def rollback(self) -> None:
            gate("rollback")
            super().rollback()

    connect: Any = aiosqlite.connect if backend == "aiosqlite" else aiosqlite._connect_sqlite3
    with monkeypatch.context() as patch:
        patch.setattr(aiosqlite, "connect", lambda db: connect(db, factory=GatedConnection))
        return await SessionStorage.open(str(path)), gate


def _node(key: str) -> SessionNode:
    return SessionNode(session_key=key, session_id=f"id-of-{key}", created_at=_T0, updated_at=_T0)


def _entry(message_id: str) -> TranscriptEntry:
    return TranscriptEntry(
        session_id=f"id-of-{_KEY}",
        session_key=_KEY,
        message_id=message_id,
        role="user",
        content=f"text of {message_id}",
        created_at=_T0,
    )


async def _transaction(storage: SessionStorage) -> None:
    async with storage.transaction() as conn:
        await conn.execute("UPDATE sessions SET model = 'one'")
        await conn.execute("DELETE FROM transcript_entries")


_WRITES: dict[str, Callable[[SessionStorage], Awaitable[Any]]] = {
    "one_statement": lambda s: s.update_session_fields(_KEY, {"model": "changed"}),
    "insert": lambda s: s.upsert_session(_node("agent:main:webchat:direct:new")),
    "append": lambda s: s.append_transcript_entry(_entry("new"), replaces_message_id="old"),
    "read_after_commit": lambda s: s.increment_epoch(_KEY),
    "two_statements": lambda s: s.delete_transcript(f"id-of-{_KEY}"),
    "explicit_begin": lambda s: s.delete_session(_KEY),
    "compaction": lambda s: s.rewrite_compacted_session(
        node=_node(_KEY),
        summary=SessionSummary(session_id="", session_key="", summary_text="short"),
        entries=[_entry("kept")],
        archived_entries=[_entry("old")],
    ),
    "transaction": _transaction,
    "work_store": lambda s: WorkStore(s).set_source("source", now_ms=2, last_error="x"),
}


def _committed(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """What another connection sees of every table: committed rows only."""
    other = sqlite3.connect(path)
    try:
        names = other.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'transcript_fts%' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {name: other.execute(f"SELECT * FROM {name}").fetchall() for (name,) in names}
    finally:
        other.close()


async def _cancel_at(
    storage: SessionStorage,
    gate: _Gate,
    write: Callable[[SessionStorage], Awaitable[Any]],
    holds: tuple[int, ...],
) -> tuple[asyncio.Task[Any], int]:
    """Run *write*, cancelling it while each call in *holds* is with the database."""
    loop = asyncio.get_running_loop()
    task: asyncio.Task[Any] = asyncio.ensure_future(write(storage))  # type: ignore[arg-type]
    cancels = 0

    async def cancel_then_release(release: threading.Event) -> None:
        nonlocal cancels
        cancels += 1
        task.cancel()
        for _ in range(_LOOP_PASSES):
            await asyncio.sleep(0)
        release.set()

    def on_hold(release: threading.Event) -> None:
        asyncio.run_coroutine_threadsafe(cancel_then_release(release), loop)

    gate.arm(holds, on_hold)
    await asyncio.wait({task})
    gate.armed = False
    # Whatever the writer left with the database thread has run after this.
    async with storage.conn.execute("SELECT 1") as cursor:
        await cursor.fetchall()
    return task, cancels


async def _assert_only_the_next_write_lands(storage: SessionStorage, path: Path) -> None:
    before = _committed(path)
    # Bounded: a lock left behind must fail the test, not hang it.
    await asyncio.wait_for(storage.upsert_session(_node(_NEXT_KEY)), 30)
    after = _committed(path)
    added = [row for row in after["sessions"] if row not in before["sessions"]]
    assert len(added) == 1 and _NEXT_KEY in added[0]
    after["sessions"].remove(added[0])
    assert after == before


@pytest.mark.parametrize("backend", ["aiosqlite", "sqlite3"])
@pytest.mark.parametrize("name", _WRITES)
@pytest.mark.parametrize("again", [False, True], ids=["one_cancel", "second_cancel_in_rollback"])
async def test_a_write_cancelled_at_any_call_leaves_no_transaction(
    name: str, backend: str, again: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    point = 0
    while True:
        point += 1
        path = tmp_path / f"{point}.db"
        storage, gate = await _open(path, backend, monkeypatch)
        try:
            await storage.upsert_session(_node(_KEY))
            await storage.append_transcript_entry(_entry("old"))
            initial = _committed(path)

            # The call right after the one cancelled is its rollback.
            holds = (point, point + 1) if again else (point,)
            task, cancels = await _cancel_at(storage, gate, _WRITES[name], holds)
            if cancels == 0:
                assert task.exception() is None
                assert _committed(path) != initial, "the write under test writes nothing"
                break

            where = f"cancelled at call {point}: {gate.calls}"
            assert task.cancelled(), where
            assert not storage.conn.in_transaction, where
            assert not storage._write_lock.locked(), where
            if again:
                assert gate.calls[point] == "rollback" and cancels == 2, where
            if "commit" not in gate.calls:
                assert _committed(path) == initial, where
            await _assert_only_the_next_write_lands(storage, path)
        finally:
            await storage.close()
    assert point > 2, "every write has at least a statement and a commit to be cancelled at"


async def test_a_cancel_during_the_rollback_of_a_failed_write_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write failed by itself; the cancellation came while it was undone."""
    path = tmp_path / "s.db"
    storage, gate = await _open(path, "aiosqlite", monkeypatch)

    async def failing(store: SessionStorage) -> None:
        async with store.transaction() as conn:
            await conn.execute("DELETE FROM sessions")
            raise ValueError("no")

    try:
        await storage.upsert_session(_node(_KEY))
        # BEGIN, DELETE, rollback.
        task, cancels = await _cancel_at(storage, gate, failing, (3,))
        assert cancels == 1 and gate.calls[2] == "rollback"
        assert task.cancelled()
        assert not storage.conn.in_transaction
        await _assert_only_the_next_write_lands(storage, path)
    finally:
        await storage.close()


async def test_a_failed_rollback_does_not_hide_the_error_of_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    storage, _ = await _open(tmp_path / "s.db", "aiosqlite", monkeypatch)

    async def rollback() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(storage.conn, "rollback", rollback)
            with pytest.raises(ValueError, match="no"):
                async with storage.transaction():
                    raise ValueError("no")
        assert not storage._write_lock.locked()
        assert "disk I/O error" in caplog.text
        await storage.conn.rollback()
    finally:
        await storage.close()


def test_every_method_that_writes_goes_through_the_shared_mechanism() -> None:
    """A new write helper without ``_serialized_write`` would bring the gap back."""
    # Run inside another write, or by connect() before anyone shares the storage.
    inner = {"_append_transcript_entry", "_archive_transcript_entries", "_commit_turn_write"}
    at_connect = {"_initialize_schema", "_retire_projects", "finish_reported_running_children"}
    writes = re.compile(r"\.commit\(|\bINSERT INTO|\bUPDATE \w+ SET|\bDELETE FROM|BEGIN IMMEDIATE")
    unguarded = {
        name
        for name, method in vars(SessionStorage).items()
        if inspect.isfunction(method)
        and not hasattr(method, "__wrapped__")
        and writes.search(inspect.getsource(method))
        and not name.startswith("_migrate_")
    }
    assert unguarded == inner | at_connect
