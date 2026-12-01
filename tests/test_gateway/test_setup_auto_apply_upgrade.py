"""A database from main (V019 + V020, no undo columns, no operator_proofs) upgrades cleanly.

Migrations already merged are never edited: V021 adds the undo columns and V022 the
remembered-console table, and ``SessionStorage.connect`` repeats both guarded, for a database
no migration runner has touched.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from agentos.session.storage import SessionStorage

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

# V019 + V020 as merged on main.
MAIN_TABLE = """
CREATE TABLE setup_proposals (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    summary TEXT NOT NULL,
    operations TEXT NOT NULL DEFAULT '[]',
    changes TEXT NOT NULL DEFAULT '[]',
    risks TEXT NOT NULL DEFAULT '[]',
    affected TEXT NOT NULL DEFAULT '{}',
    requester TEXT NOT NULL DEFAULT '{}',
    requester_agent_id TEXT NOT NULL DEFAULT '',
    requires_console INTEGER NOT NULL DEFAULT 0,
    base_revision TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    decided_at INTEGER,
    decided_by TEXT,
    result TEXT,
    updated_at INTEGER NOT NULL
)
"""


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name.lower(), MIGRATIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def _columns(conn: sqlite3.Connection, table: str) -> dict[str, tuple]:
    return {row[1]: row for row in conn.execute(f"PRAGMA table_info({table})")}


def test_the_migrations_chain_after_main() -> None:
    assert _load("V021__setup_proposals_undo").__depends__ == {
        "V020__setup_proposals_requires_console"
    }
    assert _load("V022__operator_proofs").__depends__ == {"V021__setup_proposals_undo"}


def test_v021_adds_the_undo_columns_once_and_skips_a_missing_table() -> None:
    migration = _load("V021__setup_proposals_undo")
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)  # no table yet: nothing to do
        conn.execute(MAIN_TABLE)
        conn.execute(
            "INSERT INTO setup_proposals (id, summary, base_revision, content_hash, created_at, "
            "expires_at, updated_at) VALUES ('sp_old', 's', 'r', 'h', 1, 2, 1)"
        )
        migration.apply_step(conn)
        migration.apply_step(conn)
        columns = _columns(conn, "setup_proposals")
        assert columns["kind"][4] == "'proposal'"
        assert columns["revert_of"][2] == "TEXT" and columns["reverted_by"][2] == "TEXT"
        assert conn.execute("SELECT kind, revert_of FROM setup_proposals").fetchone() == (
            "proposal",
            None,
        )
    finally:
        conn.close()


def test_v022_creates_the_table_once_with_no_proof_column() -> None:
    migration = _load("V022__operator_proofs")
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.apply_step(conn)
        assert set(_columns(conn, "operator_proofs")) == {
            "id",
            "digest",
            "label",
            "created_at",
            "last_used_at",
            "expires_at",
        }
    finally:
        conn.close()


@pytest.mark.parametrize("through_migrations", [False, True])
async def test_a_main_database_upgrades_on_connect(tmp_path: Path, through_migrations) -> None:
    db = tmp_path / "main.db"
    raw = sqlite3.connect(db)
    raw.execute(MAIN_TABLE)
    raw.execute(
        "INSERT INTO setup_proposals (id, status, summary, base_revision, content_hash, "
        "created_at, expires_at, updated_at) VALUES ('sp_main', 'applied', 'from main', 'r', "
        "'h', 1, 2, 1)"
    )
    raw.commit()
    raw.close()
    if through_migrations:
        conn = sqlite3.connect(db)
        _load("V021__setup_proposals_undo").apply_step(conn)
        _load("V022__operator_proofs").apply_step(conn)
        conn.commit()
        conn.close()

    storage = await SessionStorage.open(str(db))
    try:
        row = await storage.get_setup_proposal("sp_main")
        assert row is not None
        assert (row["kind"], row["revert_of"], row["reverted_by"]) == ("proposal", None, None)
        assert await storage.list_operator_proofs() == []
        await storage.insert_operator_proof(
            {
                "id": "op_1",
                "digest": "d",
                "label": "Chrome",
                "created_at": 1,
                "last_used_at": 1,
                "expires_at": 2,
            }
        )
        assert await storage.mark_setup_reverted("sp_main", "sp_undo", 5) is True
        assert await storage.mark_setup_reverted("sp_main", "sp_other", 6) is False
    finally:
        await storage.close()
    # Opening it again is a no-op.
    again = await SessionStorage.open(str(db))
    try:
        assert [p["id"] for p in await again.list_operator_proofs()] == ["op_1"]
    finally:
        await again.close()
