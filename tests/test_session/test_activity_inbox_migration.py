"""V028 (``activity_reads``, ``session_diff_notes``) on a database from before it.

Migrations already merged are never edited: V028 adds two tables, and the
storage creates them on connect too, so a gateway database in the schema
before V028 (rows and all, V026's ``peer_conversations`` and V027's wakes in
``turn_deliveries`` included) upgrades either way without losing a row. That
database is built as a gateway built it: main's migrations V001..V027 through
the migrator, then the storage's connect less the two tables.
"""

from __future__ import annotations

import importlib.util
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import patch

from agentos.persistence.migrator import apply_pending
from agentos.session.storage import SessionStorage

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
NEW_TABLES = {"activity_reads", "session_diff_notes"}
WAKE_VALUES = (
    "subagent_wake:group-1",
    "subagent_wake",
    "agent:main:subagent:child",
    "agent:main:webchat:owner",
    "pending",
    "{}",
    1,
    2,
)
WAKE_ROW = "(" + ", ".join(repr(v) for v in WAKE_VALUES) + ")"
WAKE_SELECT = (
    "SELECT delivery_id, kind, source_session_key, dest_session_key, state, payload, "
    "created_at, updated_at FROM turn_deliveries"
)
V028 = "V028__activity_inbox_and_diff_notes"


def _load_v028():
    spec = importlib.util.spec_from_file_location(
        "v028_activity_inbox_and_diff_notes",
        MIGRATIONS / "V028__activity_inbox_and_diff_notes.py",
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


async def _database_before_v028(path: Path) -> None:
    """Main's schema (V001..V027, then the storage's tables less the two new ones),
    with a session, a remembered console, an exchange between sessions (V026)
    and a spawn group's wake in the outbox (V027)."""
    before = path.parent / "migrations_before_v028"
    before.mkdir()
    for migration in sorted(MIGRATIONS.glob("V0*.py")):
        if migration.name < "V028":
            shutil.copy(migration, before / migration.name)
    applied = apply_pending(str(path), before)
    assert applied[-1] == "V027__subagent_wakes_to_turn_deliveries" and len(applied) == 27
    store = SessionStorage(str(path))
    await store.connect()
    await store.close()
    conn = sqlite3.connect(path)
    try:
        for table in NEW_TABLES:
            conn.execute(f"DROP TABLE {table}")
        conn.execute(
            "INSERT INTO sessions (session_key, session_id, created_at, updated_at, status) "
            "VALUES ('agent:main:webchat:owner', 's1', 1, 2, 'running')"
        )
        conn.execute("INSERT INTO operator_proofs VALUES ('p1', 'digest', 'laptop', 1, 2, 3)")
        conn.execute("INSERT INTO peer_conversations VALUES ('c1', 3, 1, 2)")
        conn.execute(
            "INSERT INTO turn_deliveries (delivery_id, kind, source_session_key, "
            "dest_session_key, state, payload, created_at, updated_at) "
            f"VALUES {WAKE_ROW}"
        )
        conn.commit()
    finally:
        conn.close()
    assert not NEW_TABLES & _tables(path)


def test_v028_follows_v027_and_adds_its_tables_once() -> None:
    migration = _load_v028()
    assert migration.__depends__ == {"V027__subagent_wakes_to_turn_deliveries"}
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.apply_step(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert NEW_TABLES <= names
        migration.rollback_step(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not NEW_TABLES & names
    finally:
        conn.close()


async def test_v028_upgrades_a_database_with_rows(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    await _database_before_v028(path)
    assert apply_pending(str(path), MIGRATIONS) == [
        V028,
        "V029__retire_projects",
        "V030__transcript_idempotency_key",
        "V031__github_work",
        "V032__github_changes",
    ]
    assert NEW_TABLES <= _tables(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT * FROM peer_conversations").fetchall() == [("c1", 3, 1, 2)]
        assert conn.execute(WAKE_SELECT).fetchall() == [WAKE_VALUES]
    finally:
        conn.close()

    store = SessionStorage(str(path))
    await store.connect()
    try:
        assert (await store.get_session("agent:main:webchat:owner")) is not None
        assert [p["id"] for p in await store.list_operator_proofs()] == ["p1"]
        await store.set_diff_notes("agent:main:webchat:owner", "[]", 5)
        assert await store.get_diff_notes("agent:main:webchat:owner") == ("[]", 5)
        assert await store.mark_activity_read(["child:x:1"], read_at=9) == 1
        assert await store.list_activity_reads(["child:x:1", "cron:y"]) == {"child:x:1"}
    finally:
        await store.close()


async def test_connect_creates_the_tables_on_a_database_before_v028(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    await _database_before_v028(path)
    store = SessionStorage(str(path))
    await store.connect()
    try:
        assert (await store.get_session("agent:main:webchat:owner")) is not None
        assert await store.get_diff_notes("agent:main:webchat:owner") is None
        # Marks older than the retention are dropped on the next write.
        await store.mark_activity_read(["child:old:1"], read_at=1)
        await store.mark_activity_read(["child:new:2"], read_at=100, forget_before=50)
        assert await store.list_activity_reads(["child:old:1", "child:new:2"]) == {"child:new:2"}
    finally:
        await store.close()
    assert NEW_TABLES <= _tables(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT * FROM peer_conversations").fetchall() == [("c1", 3, 1, 2)]
        assert conn.execute(WAKE_SELECT).fetchall() == [WAKE_VALUES]
    finally:
        conn.close()
