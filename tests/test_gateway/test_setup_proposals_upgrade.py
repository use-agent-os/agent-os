"""A database created from the V019 that shipped upgrades without losing its proposals."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.session.storage import SessionStorage

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

# V019 as merged: no requires_console column.
V019_TABLE = """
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

CONSOLE = sp.Decider(conn_id="console-1", surface="control")


def _load_v020():
    spec = importlib.util.spec_from_file_location(
        "v020_setup_proposals_requires_console",
        MIGRATIONS / "V020__setup_proposals_requires_console.py",
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def _legacy_hash(row: dict) -> str:
    payload = {
        "id": row["id"],
        "summary": row["summary"],
        "operations": json.loads(row["operations"]),
        "changes": json.loads(row["changes"]),
        "risks": json.loads(row["risks"]),
        "baseRevision": row["base_revision"],
        "requester": {
            k: json.loads(row["requester"]).get(k) for k in ("agentId", "sessionKey", "callerKind")
        },
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def test_v020_adds_the_column_once_and_skips_a_missing_table() -> None:
    migration = _load_v020()
    assert migration.__depends__ == {"V019__setup_proposals"}
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        conn.execute(V019_TABLE)
        migration.apply_step(conn)
        migration.apply_step(conn)
        columns = {r[1]: r for r in conn.execute("PRAGMA table_info(setup_proposals)")}
        assert columns["requires_console"][4] == "0"
    finally:
        conn.close()


async def test_a_pending_proposal_filed_before_the_upgrade_lists_and_approves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.gateway.config_persist.persist_config", lambda *a, **k: None)
    cfg = GatewayConfig(agents=[{"id": "ops"}])

    def service_for(storage: SessionStorage) -> sp.SetupProposalService:
        return sp.SetupProposalService(
            storage=storage,
            registry=AgentRegistry(cfg),
            session_manager=SimpleNamespace(inject_message=lambda *a, **k: _true()),
            workspace_root=tmp_path / "workspaces",
        )

    # File a proposal, then move its row into a database with the V019 schema.
    fresh = await SessionStorage.open(str(tmp_path / "fresh.db"))
    try:
        view = await service_for(fresh).propose(
            summary="Add research",
            changes=[{"op": "agent.create", "agent_id": "research"}],
            agent_id="ops",
            session_key="agent:ops:chat-1",
            caller_kind="agent",
        )
    finally:
        await fresh.close()
    src = sqlite3.connect(tmp_path / "fresh.db")
    src.row_factory = sqlite3.Row
    row = dict(src.execute("SELECT * FROM setup_proposals").fetchone())
    src.close()
    assert row["content_hash"] == _legacy_hash(row)
    for column in ("requires_console", "kind", "revert_of", "reverted_by"):
        row.pop(column)

    old = sqlite3.connect(tmp_path / "old.db")
    old.execute(V019_TABLE)
    old.execute(
        f"INSERT INTO setup_proposals ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        list(row.values()),
    )
    old.commit()
    old.close()

    storage = await SessionStorage.open(str(tmp_path / "old.db"))
    try:
        service = service_for(storage)
        listed = await service.list_proposals()
        assert [p["id"] for p in listed] == [view["id"]]
        assert listed[0]["requiresConsole"] is False
        assert listed[0]["contentHash"] == view["contentHash"]

        done = await service.approve(view["id"], content_hash=view["contentHash"], decider=CONSOLE)
        assert done["status"] == "applied"
    finally:
        await storage.close()


async def _true() -> bool:
    return True
