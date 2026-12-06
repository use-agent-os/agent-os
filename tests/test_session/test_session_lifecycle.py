"""``sessions.lifecycle``: whether a session still takes messages.

Apart from ``status`` (how its latest run ended): a new session is open, a
killed one is closed, an archived one is put away. The column is added to an
older database with the killed subagents closed, and is written only by its
own setter, so a stale row written back does not reopen a session.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

from agentos.compat import aiosqlite
from agentos.session.manager import SessionManager
from agentos.session.models import SessionLifecycle, SessionNode, SessionStatus
from agentos.session.storage import SessionStorage

ROOT = "agent:main:webchat:aaaa"
CHILD = "agent:main:subagent:bbbb"

_OLD_SESSIONS = """
CREATE TABLE sessions (
    session_key TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    spawned_by TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    agent_id TEXT NOT NULL DEFAULT 'main',
    origin TEXT,
    epoch INTEGER NOT NULL DEFAULT 0
)
"""
#: (session_key, spawned_by, status, origin) -> the lifecycle it is given.
_OLD_ROWS = {
    ("agent:main:webchat:idle", None, "done", None): "open",
    ("agent:main:webchat:stopped", None, "killed", None): "open",
    ("agent:main:webchat:blank-parent", "", "killed", None): "open",
    ("agent:main:subagent:reported", ROOT, "done", None): "open",
    ("agent:main:subagent:failed", ROOT, "failed", None): "open",
    ("agent:main:subagent:killed", ROOT, "killed", None): "closed",
    # A coding-harness session: a killed turn is resumed by the next message.
    ("agent:claude:acp:stopped", ROOT, "killed", '{"kind": "acp"}'): "open",
    ("agent:claude:acp:idle", ROOT, "done", '{"kind": "acp", "mode": "oneshot", "idle": true}'): (
        "open"
    ),
    # A finished one-shot from before ``closed_reason``: idle, not closed.
    ("agent:claude:acp:legacy-finished", ROOT, "done", '{"mode": "oneshot", "closed": true}'): (
        "open"
    ),
    ("agent:claude:acp:legacy-killed", ROOT, "killed", '{"mode": "oneshot", "closed": true}'): (
        "closed"
    ),
    (
        "agent:claude:acp:closed",
        ROOT,
        "done",
        '{"mode": "oneshot", "closed": true, "closed_reason": "acp_tool_close"}',
    ): "closed",
    ("agent:claude:acp:closed-session", ROOT, "done", '{"mode": "session", "closed": true}'): (
        "closed"
    ),
    ("agent:claude:acp:bad-origin", ROOT, "killed", "{not json"): "open",
}


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def manager(storage: SessionStorage) -> SessionManager:
    return SessionManager(storage, inject_time_prefix=False)


def _insert_old_rows(conn: sqlite3.Connection) -> None:
    conn.execute(_OLD_SESSIONS)
    for index, (key, spawned_by, status, origin) in enumerate(_OLD_ROWS):
        conn.execute(
            "INSERT INTO sessions (session_key, session_id, spawned_by, status, origin) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, f"sid-{index}", spawned_by, status, origin),
        )
    conn.commit()


async def test_a_new_session_is_open(storage: SessionStorage) -> None:
    await storage.upsert_session(SessionNode(session_key=ROOT, session_id="sid"))

    node = await storage.get_session(ROOT)
    assert node is not None
    assert node.lifecycle == SessionLifecycle.OPEN


async def test_the_setter_writes_only_the_lifecycle(storage: SessionStorage) -> None:
    await storage.upsert_session(
        SessionNode(session_key=ROOT, session_id="sid", status="done", updated_at=42, ended_at=40)
    )

    assert await storage.set_session_lifecycle(ROOT, SessionLifecycle.ARCHIVED) is True
    assert await storage.set_session_lifecycle("agent:main:webchat:nope", "closed") is False

    node = await storage.get_session(ROOT)
    assert node is not None
    assert node.lifecycle == "archived"
    assert (node.status, node.updated_at, node.ended_at) == ("done", 42, 40)


async def test_a_stale_row_written_back_does_not_reopen_a_session(
    storage: SessionStorage,
) -> None:
    await storage.upsert_session(SessionNode(session_key=ROOT, session_id="sid"))
    stale = await storage.get_session(ROOT)
    assert stale is not None and stale.lifecycle == "open"
    await storage.set_session_lifecycle(ROOT, SessionLifecycle.CLOSED)

    stale.total_tokens = 7
    await storage.upsert_session(stale)

    node = await storage.get_session(ROOT)
    assert node is not None
    assert node.total_tokens == 7
    assert node.lifecycle == "closed"


async def test_an_older_database_gets_the_column_with_killed_subagents_closed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "sessions.db"
    conn = sqlite3.connect(path)
    _insert_old_rows(conn)
    conn.close()

    store = SessionStorage(str(path))
    await store.connect()
    try:
        async with store.conn.execute("SELECT session_key, lifecycle FROM sessions") as cur:
            got = {str(row[0]): str(row[1]) for row in await cur.fetchall()}
        assert got == {key: lifecycle for (key, *_rest), lifecycle in _OLD_ROWS.items()}
        # Connecting again leaves a session closed since then alone.
        await store.set_session_lifecycle("agent:main:subagent:reported", "closed")
    finally:
        await store.close()
    again = SessionStorage(str(path))
    await again.connect()
    try:
        reported = await again.get_session("agent:main:subagent:reported")
        stopped = await again.get_session("agent:main:webchat:stopped")
        assert reported is not None and reported.lifecycle == "closed"
        assert stopped is not None and stopped.lifecycle == "open"
    finally:
        await again.close()


async def test_a_table_without_status_gets_the_column_without_a_backfill() -> None:
    conn = await aiosqlite.connect(":memory:")
    await conn.execute(
        "CREATE TABLE sessions (session_key TEXT PRIMARY KEY, session_id TEXT NOT NULL)"
    )
    await conn.execute("INSERT INTO sessions VALUES ('agent:main:main', 'sid')")
    await conn.commit()
    store = SessionStorage(":memory:")
    store._conn = conn
    try:
        await store._migrate_session_lifecycle_column()
        async with conn.execute("SELECT lifecycle FROM sessions") as cur:
            assert [row[0] for row in await cur.fetchall()] == ["open"]
    finally:
        await conn.close()


def _migration():
    path = Path(__file__).resolve().parents[2] / "migrations" / "V024__session_lifecycle.py"
    spec = importlib.util.spec_from_file_location("v024_session_lifecycle", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(module)
    return module


def test_the_migration_matches_what_connect_does() -> None:
    migration = _migration()
    conn = sqlite3.connect(":memory:")
    _insert_old_rows(conn)

    migration.apply_step(conn)
    migration.apply_step(conn)  # idempotent

    got = dict(conn.execute("SELECT session_key, lifecycle FROM sessions").fetchall())
    assert got == {key: lifecycle for (key, *_rest), lifecycle in _OLD_ROWS.items()}
    assert migration.__depends__ == {"V023__turn_deliveries"}


def test_the_migration_skips_a_database_without_sessions() -> None:
    conn = sqlite3.connect(":memory:")
    _migration().apply_step(conn)
    assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []


async def test_killing_a_session_closes_it(manager: SessionManager) -> None:
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT)
    assert await manager.is_open(CHILD) is True

    killed = await manager.kill_session(CHILD)

    assert killed.lifecycle == SessionLifecycle.CLOSED
    node = await manager.get_session(CHILD)
    assert node is not None
    assert (node.status, node.lifecycle) == (SessionStatus.KILLED, "closed")
    assert await manager.is_open(CHILD) is False
    assert await manager.is_open(ROOT) is True


async def test_a_finished_session_stays_open(manager: SessionManager) -> None:
    await manager.create(ROOT)
    for status in (SessionStatus.DONE, SessionStatus.FAILED, SessionStatus.KILLED):
        await manager.finish(ROOT, status=status)
        assert await manager.is_open(ROOT) is True, status


async def test_archiving_can_be_undone(manager: SessionManager) -> None:
    await manager.create(ROOT)

    await manager.archive(ROOT)
    assert await manager.is_open(ROOT) is False
    await manager.set_lifecycle(ROOT, SessionLifecycle.OPEN)
    assert await manager.is_open(ROOT) is True


async def test_lifecycle_of_a_missing_session(manager: SessionManager) -> None:
    assert await manager.is_open("agent:main:webchat:nope") is False
    with pytest.raises(KeyError):
        await manager.archive("agent:main:webchat:nope")
    await manager.create(ROOT)
    with pytest.raises(ValueError):
        await manager.set_lifecycle(ROOT, "paused")


async def test_the_session_list_carries_the_lifecycle(manager: SessionManager) -> None:
    await manager.create(ROOT)
    await manager.archive(ROOT)

    (row,) = await manager.list_sessions()
    assert row["lifecycle"] == "archived"


# -- telling clients ------------------------------------------------------------


async def test_every_change_of_lifecycle_is_told_once(manager: SessionManager) -> None:
    told: list[tuple[str, str]] = []

    async def listener(session_key: str, lifecycle: str) -> None:
        told.append((session_key, lifecycle))

    manager.attach_lifecycle_listener(listener)
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT, parent_session_key=ROOT)

    await manager.archive(ROOT)
    await manager.archive(ROOT)  # no change, no news
    await manager.set_lifecycle(ROOT, SessionLifecycle.OPEN)
    await manager.kill_session(CHILD)
    await manager.close_session(CHILD)  # already closed

    assert told == [(ROOT, "archived"), (ROOT, "open"), (CHILD, "closed")]


async def test_a_cascade_tells_each_session_it_closes_once(manager: SessionManager) -> None:
    """Killing a parent closes what is under it: one notice per session closed,
    none for one that was closed already."""
    told: list[tuple[str, str]] = []

    async def listener(session_key: str, lifecycle: str) -> None:
        told.append((session_key, lifecycle))

    grandchild = CHILD + ":deeper"
    already = CHILD + ":closed-before"
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT, parent_session_key=ROOT)
    await manager.create(grandchild, spawned_by=CHILD, parent_session_key=CHILD)
    await manager.create(already, spawned_by=ROOT, parent_session_key=ROOT)
    await manager.close_session(already)
    manager.attach_lifecycle_listener(listener)

    await manager.kill_session(ROOT)

    assert sorted(told) == sorted([(ROOT, "closed"), (CHILD, "closed"), (grandchild, "closed")])


async def test_closing_a_finished_session_is_told(manager: SessionManager) -> None:
    told: list[tuple[str, str]] = []

    async def listener(session_key: str, lifecycle: str) -> None:
        told.append((session_key, lifecycle))

    manager.attach_lifecycle_listener(listener)
    await manager.create(CHILD, spawned_by=ROOT, parent_session_key=ROOT)
    await manager.finish(CHILD)
    assert told == []

    await manager.close_session(CHILD)

    assert told == [(CHILD, "closed")]


async def test_a_listener_that_fails_does_not_undo_the_change(manager: SessionManager) -> None:
    async def listener(session_key: str, lifecycle: str) -> None:
        raise RuntimeError("no client is listening")

    manager.attach_lifecycle_listener(listener)
    await manager.create(ROOT)

    await manager.archive(ROOT)

    assert await manager.is_open(ROOT) is False


async def test_the_gateway_announces_a_lifecycle_change_as_sessions_changed(
    manager: SessionManager,
) -> None:
    from agentos.gateway.boot import _make_session_lifecycle_announcer

    sent: list[tuple[str, str, dict]] = []

    async def emit(session_key: str, event: str, payload: dict) -> None:
        sent.append((session_key, event, payload))

    manager.attach_lifecycle_listener(_make_session_lifecycle_announcer(emit, manager))
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT, parent_session_key=ROOT)

    await manager.kill_session(CHILD)

    [(key, event, payload)] = sent
    assert (key, event) == (CHILD, "sessions.changed")
    assert payload["reason"] == "lifecycle" and payload["lifecycle"] == "closed"
    assert payload["key"] == CHILD and payload["parent_session_key"] == ROOT
    # Not a statement about a run: clients keep the run state they have.
    assert "run_status" not in payload
