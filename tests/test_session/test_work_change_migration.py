"""V032, the table of changes: upgrade with rows, rollback, and the DDL of the running code."""

from __future__ import annotations

import importlib.util
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from agentos.persistence.migrator import apply_pending
from agentos.session.storage import SessionStorage
from agentos.session.work_change_tables import WORK_CHANGE_DDL
from agentos.session.work_tables import WORK_DDL

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
V032 = "V032__github_changes"
TICKET = (
    "INSERT INTO work_tickets (ticket_id, source, thread_key, repo, number, stage, "
    "origin_event_id, agent_id, created_at_ms, updated_at_ms) "
    "VALUES ('t1', 'github', 'acme/site#7', 'acme/site', 7, 'answered', 'e1', 'helper', 1, 2)"
)
CHANGE = (
    "INSERT INTO work_changes (ticket_id, attempt, state, created_at_ms, updated_at_ms) "
    "VALUES (?, ?, ?, 1, 1)"
)


def _load():
    spec = importlib.util.spec_from_file_location("v032_github_changes", MIGRATIONS / f"{V032}.py")
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def _schema(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE tbl_name LIKE 'work_%' AND sql IS NOT NULL"
    )
    return {name: " ".join(sql.split()) for name, sql in rows}


def test_the_migration_and_the_storage_create_the_same_table() -> None:
    migration = _load()
    assert migration.__depends__ == {"V031__github_work"}
    assert migration.STATEMENTS == WORK_CHANGE_DDL


def test_applying_twice_and_rolling_back_leaves_the_tickets_alone() -> None:
    migration = _load()
    conn = sqlite3.connect(":memory:")
    try:
        for statement in WORK_DDL:
            conn.execute(statement)
        conn.execute(TICKET)
        before = _schema(conn)
        migration.apply_step(conn)
        migration.apply_step(conn)
        assert set(_schema(conn)) - set(before) == {"work_changes", "idx_work_changes_live"}
        conn.execute(CHANGE, ("t1", 1, "ready"))
        migration.rollback_step(conn)
        assert _schema(conn) == before
        assert conn.execute("SELECT ticket_id FROM work_tickets").fetchall() == [("t1",)]
    finally:
        conn.close()


async def test_a_database_from_v031_upgrades_with_its_rows(tmp_path: Path) -> None:
    path, before = tmp_path / "sessions.db", tmp_path / "before"
    before.mkdir()
    for migration in MIGRATIONS.glob("V0*.py"):
        if migration.name < "V032":
            shutil.copy(migration, before / migration.name)
    assert apply_pending(str(path), before)[-1] == "V031__github_work"
    conn = sqlite3.connect(path)
    try:
        assert "work_changes" not in _schema(conn)
        conn.execute(TICKET)
        conn.commit()
    finally:
        conn.close()

    assert apply_pending(str(path), MIGRATIONS) == [V032]
    conn = sqlite3.connect(path)
    try:
        migrated = _schema(conn)
        assert "work_changes" in migrated
        conn.execute(CHANGE, ("t1", 1, "ready"))
        conn.commit()
    finally:
        conn.close()
    # Connecting finds everything there and changes nothing.
    store = SessionStorage(str(path))
    await store.connect()
    await store.close()
    conn = sqlite3.connect(path)
    try:
        assert _schema(conn) == migrated
        rows = conn.execute("SELECT t.stage, c.state FROM work_tickets t JOIN work_changes c")
        assert rows.fetchall() == [("answered", "ready")]
    finally:
        conn.close()


async def test_a_new_database_allows_one_live_change_per_ticket(tmp_path: Path) -> None:
    store = SessionStorage(str(tmp_path / "fresh.db"))
    await store.connect()
    try:
        for attempt, state in enumerate(("failed", "superseded", "discarded", "published"), 1):
            await store.conn.execute(CHANGE, ("t1", attempt, state))
        await store.conn.execute(CHANGE, ("t1", 5, "ready"))
        await store.conn.execute(CHANGE, ("t2", 1, "writing"))
        for state in ("writing", "ready", "approved"):
            with pytest.raises(sqlite3.IntegrityError):
                await store.conn.execute(CHANGE, ("t1", 6, state))
        with pytest.raises(sqlite3.IntegrityError):
            await store.conn.execute(CHANGE, ("t1", 5, "failed"))
    finally:
        await store.conn.rollback()
        await store.close()
