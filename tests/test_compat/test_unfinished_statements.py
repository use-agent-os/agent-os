"""A statement nobody finished must not block the connection's next commit.

``PRAGMA journal_mode=WAL`` answers with a row, and SQLite counts it as a
write. Left unread it is a write still running, and the next ``COMMIT`` on the
connection fails with "cannot commit transaction - SQL statements in
progress". It ends when its cursor is closed or freed.

On the ``sqlite3`` fallback every statement runs on a pool thread, and that
thread holds the cursor it returned until it next runs. A CI runner short of
CPU left one such thread waiting through a whole schema setup, and the
setup's first commit was refused. These tests stand in for that thread by
keeping every cursor the fallback hands out alive, so nothing here depends on
when a cursor happens to be freed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from agentos.compat import aiosqlite
from agentos.memory.store import LongTermMemoryStore
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.types import CronJob
from agentos.session.storage import SessionStorage


@pytest.fixture
def held_cursors(monkeypatch: pytest.MonkeyPatch) -> list[sqlite3.Cursor]:
    """The fallback backend, with every cursor it makes kept alive by someone else."""
    held: list[sqlite3.Cursor] = []
    original = aiosqlite._AsyncConnection._execute

    async def execute_and_hold(
        self: aiosqlite._AsyncConnection, sql: str, params: Iterable[Any] = ()
    ) -> aiosqlite._AsyncCursor:
        cursor = await original(self, sql, params)
        held.append(cursor._cursor)
        return cursor

    monkeypatch.setattr(aiosqlite, "_FORCE_SQLITE3_FALLBACK", True)
    monkeypatch.setattr(aiosqlite._AsyncConnection, "_execute", execute_and_hold)
    return held


async def test_an_unread_journal_mode_blocks_the_next_commit(
    held_cursors: list[sqlite3.Cursor],
) -> None:
    """The hazard itself, so the tests below are known to stand on something."""
    conn = await aiosqlite.connect(":memory:")
    try:
        await conn.execute("CREATE TABLE t (a)")
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(aiosqlite.OperationalError, match="SQL statements in progress"):
            await conn.commit()
    finally:
        held_cursors.clear()
        await conn.close()


async def test_run_to_end_leaves_nothing_running(held_cursors: list[sqlite3.Cursor]) -> None:
    conn = await aiosqlite.connect(":memory:")
    try:
        await conn.execute("CREATE TABLE t (a)")
        rows = await aiosqlite.run_to_end(conn, "PRAGMA journal_mode=WAL")
        assert [tuple(row) for row in rows] == [("memory",)]
        await conn.execute("INSERT INTO t VALUES (?)", (1,))
        await conn.commit()
        assert [tuple(r) for r in await aiosqlite.run_to_end(conn, "SELECT a FROM t")] == [(1,)]
    finally:
        await conn.close()


async def test_run_to_end_on_the_native_backend(tmp_path: Path) -> None:
    conn = await aiosqlite.connect(str(tmp_path / "native.db"))
    try:
        rows = await aiosqlite.run_to_end(conn, "PRAGMA journal_mode=WAL")
        assert [tuple(row) for row in rows] == [("wal",)]
    finally:
        await conn.close()


async def test_session_storage_connects(held_cursors: list[sqlite3.Cursor]) -> None:
    """The CI failure: the commit in ``mark_abandoned_agent_tasks``, the setup's first."""
    store = SessionStorage(":memory:")
    await store.connect()
    try:
        assert held_cursors, "the fallback backend was not the one in use"
        assert await store.mark_abandoned_agent_tasks() == 0
    finally:
        await store.close()


async def test_job_store_opens_and_saves(
    held_cursors: list[sqlite3.Cursor], tmp_path: Path
) -> None:
    store = JobStore(str(tmp_path / "jobs.db"))
    await store.open()
    try:
        assert held_cursors
        await store.save(
            CronJob(
                id="job-1",
                name="Job",
                cron_expr="*/5 * * * *",
                schedule_raw="*/5 * * * *",
                handler_key="agent_run",
            )
        )
        assert await store.get("job-1") is not None
    finally:
        await store.close()


async def test_memory_store_initializes(held_cursors: list[sqlite3.Cursor], tmp_path: Path) -> None:
    store = LongTermMemoryStore(tmp_path / "memory.db")
    await store.initialize()
    try:
        assert held_cursors
    finally:
        await store.close()


@pytest.mark.parametrize("fallback", [False, True])
async def test_both_backends_dump_the_database(
    monkeypatch: pytest.MonkeyPatch, fallback: bool
) -> None:
    """A test reads storage through ``iterdump``; the fallback had none (seen on Windows CI)."""
    monkeypatch.setattr(aiosqlite, "_FORCE_SQLITE3_FALLBACK", fallback)
    conn = await aiosqlite.connect(":memory:")
    try:
        assert isinstance(conn, aiosqlite._AsyncConnection) is fallback
        await conn.execute("CREATE TABLE t (a)")
        await conn.execute("INSERT INTO t VALUES ('kept')")
        await conn.commit()
        dump = "\n".join([line async for line in conn.iterdump()])
        assert "CREATE TABLE t" in dump and "kept" in dump
    finally:
        await conn.close()
