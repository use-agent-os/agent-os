from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from agentos.compat import aiosqlite


@pytest.mark.asyncio
async def test_sqlite3_fallback_execute_supports_await_and_async_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_FORCE_SQLITE3_BACKEND", "1")
    module = importlib.reload(aiosqlite)
    conn = await module.connect(":memory:")
    try:
        await conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        async with conn.execute("INSERT INTO items (name) VALUES (?)", ("alpha",)) as cur:
            inserted_id = cur.lastrowid
        await conn.commit()

        assert inserted_id == 1

        async with conn.execute("SELECT name FROM items") as cur:
            row = await cur.fetchone()

        assert row is not None
        assert row[0] == "alpha"
    finally:
        await conn.close()
        monkeypatch.delenv("AGENTOS_FORCE_SQLITE3_BACKEND", raising=False)
        importlib.reload(aiosqlite)


@pytest.mark.asyncio
async def test_sqlite3_fallback_execute_fetchall_matches_native(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sqlite3 fallback must expose execute_fetchall just like aiosqlite.

    Regression: gateway code reads delivery rows with
    ``conn.execute_fetchall(...)``. Native aiosqlite provides that helper, but
    the fallback connection did not, so the read raised AttributeError
    whenever the native backend was unavailable (e.g. on a loaded Windows CI
    runner). See use-agent-os/agent-os#4339.
    """
    # The convenience helper is part of the public Connection contract.
    assert hasattr(aiosqlite.Connection, "execute_fetchall")

    monkeypatch.setenv("AGENTOS_FORCE_SQLITE3_BACKEND", "1")
    module = importlib.reload(aiosqlite)
    conn = await module.connect(":memory:")
    try:
        # Simulate the fallback being selected at runtime.
        assert type(conn).__name__ == "_AsyncConnection"
        assert hasattr(conn, "execute_fetchall")

        await conn.execute("CREATE TABLE deliveries (id INTEGER PRIMARY KEY, state TEXT NOT NULL)")
        await conn.execute("INSERT INTO deliveries (state) VALUES (?)", ("pending",))
        await conn.execute("INSERT INTO deliveries (state) VALUES (?)", ("done",))
        await conn.commit()

        # No parameters: all rows, in insertion order.
        rows = await conn.execute_fetchall("SELECT state FROM deliveries ORDER BY id")
        assert [row[0] for row in rows] == ["pending", "done"]

        # With parameters: positional binding works and returns all matches.
        rows = await conn.execute_fetchall(
            "SELECT state FROM deliveries WHERE state = ?", ("pending",)
        )
        assert [row[0] for row in rows] == ["pending"]

        # No matches: an empty result, not an error.
        rows = await conn.execute_fetchall(
            "SELECT state FROM deliveries WHERE state = ?", ("missing",)
        )
        assert rows == []

        # The cursors opened above are closed; the connection stays usable.
        rows = await conn.execute_fetchall("SELECT COUNT(*) FROM deliveries")
        assert rows[0][0] == 2
    finally:
        await conn.close()
        monkeypatch.delenv("AGENTOS_FORCE_SQLITE3_BACKEND", raising=False)
        importlib.reload(aiosqlite)


async def test_a_file_that_cannot_be_opened_does_not_change_the_backend(tmp_path: Path) -> None:
    if aiosqlite._native_aiosqlite is None:
        pytest.skip("needs the native backend")
    with pytest.raises(aiosqlite.OperationalError, match="unable to open"):
        await aiosqlite.connect(str(tmp_path / "missing" / "x.db"))

    async with aiosqlite.connect(":memory:") as conn:
        assert not isinstance(conn, aiosqlite._AsyncConnection)
