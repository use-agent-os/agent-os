"""V031, the GitHub work tables: upgrade, rollback, and the same DDL as the running code."""

from __future__ import annotations

import importlib.util
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import patch

from agentos.persistence.migrator import apply_pending
from agentos.session import work_tables
from agentos.session.storage import SessionStorage
from agentos.session.work_change_tables import WORK_CHANGE_DDL

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
V031 = "V031__github_work"
TABLES = {"work_sources", "work_events", "work_tickets", "work_replies"}


def _load():
    spec = importlib.util.spec_from_file_location("v031_github_work", MIGRATIONS / f"{V031}.py")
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


def test_the_migration_and_the_storage_create_the_same_tables() -> None:
    migration = _load()
    assert migration.__depends__ == {"V030__transcript_idempotency_key"}
    assert [" ".join(s.split()) for s in migration.STATEMENTS] == [
        " ".join(s.split()) for s in work_tables.WORK_DDL
    ]


def test_applying_twice_and_rolling_back() -> None:
    migration = _load()
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.apply_step(conn)
        assert TABLES <= set(_schema(conn))
        migration.rollback_step(conn)
        assert _schema(conn) == {}
    finally:
        conn.close()


async def test_a_database_from_before_v031_upgrades_with_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    before = tmp_path / "before"
    before.mkdir()
    for migration in sorted(MIGRATIONS.glob("V0*.py")):
        if migration.name < "V031":
            shutil.copy(migration, before / migration.name)
    assert apply_pending(str(path), before)[-1] == "V030__transcript_idempotency_key"
    store = SessionStorage(str(path))
    await store.connect()
    await store.close()
    conn = sqlite3.connect(path)
    try:
        for table in TABLES:
            conn.execute(f"DROP TABLE {table}")
        conn.execute(
            "INSERT INTO sessions (session_key, session_id, created_at, updated_at, status) "
            "VALUES ('agent:main:main', 's1', 1, 2, 'running')"
        )
        conn.commit()
    finally:
        conn.close()

    assert apply_pending(str(path), MIGRATIONS) == [V031, "V032__github_changes"]
    conn = sqlite3.connect(path)
    try:
        migrated = _schema(conn)
        assert TABLES <= set(migrated)
    finally:
        conn.close()
    store = SessionStorage(str(path))
    await store.connect()
    try:
        assert await store.get_session("agent:main:main") is not None
    finally:
        await store.close()
    conn = sqlite3.connect(path)
    try:
        assert _schema(conn) == migrated
    finally:
        conn.close()


async def test_a_new_database_gets_the_tables_on_connect(tmp_path: Path) -> None:
    path = tmp_path / "fresh.db"
    store = SessionStorage(str(path))
    await store.connect()
    await store.close()
    conn = sqlite3.connect(path)
    try:
        ddl = (*work_tables.WORK_DDL, *WORK_CHANGE_DDL)
        assert {" ".join(s.split()) for s in ddl} == {
            sql.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
            .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
            .replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1)
            for sql in _schema(conn).values()
        }
    finally:
        conn.close()
