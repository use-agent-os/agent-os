"""The store of node approvals: sealed, read once, and never wider than what was decided."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agentos.gateway.node_approvals import (
    MAX_NODE_APPROVALS,
    NodeApprovals,
    NodeApprovalsFullError,
    NodeApprovalsLockedError,
    NodeApprovalsWriteError,
    is_dangerous,
    scope_tier,
)

_KEY = b"k" * 32


def _store(path: Path, key: bytes | None = _KEY) -> NodeApprovals:
    return NodeApprovals(path=path, seal_key=lambda: key, clock_ms=lambda: 1234)


def _approve(store: NodeApprovals, device_id: str = "dev-1", commands: tuple[str, ...] = ()):
    return store.put(
        device_id,
        "approved",
        commands=commands or ("notify",),
        caps=("clipboard",),
        permissions={"screen.capture": False},
    )


@pytest.mark.parametrize(
    ("command", "dangerous"),
    [
        ("system.run", True),
        ("System.Run", True),
        ("screen.capture", True),
        ("Clipboard.Read", True),
        ("clipboard.write", False),
        ("camera", True),
        ("camera.snap", True),
        ("CAMERA.clip", True),
        ("notify", False),
        ("cameraman", False),
        ("screen.captures", False),
        ("system.running", False),
    ],
)
def test_dangerous_commands(command: str, dangerous: bool) -> None:
    assert is_dangerous(command) is dangerous


@pytest.mark.parametrize(
    ("commands", "tier"),
    [
        ((), "pairing"),
        (("notify",), "write"),
        (("camera.snap", "screen.capture"), "write"),
        (("notify", "system.run"), "admin"),
        (("SYSTEM.RUN",), "admin"),
    ],
)
def test_scope_tier(commands: tuple[str, ...], tier: str) -> None:
    assert scope_tier(commands) == tier


def test_an_approval_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "wallets" / "node-approvals.json"
    saved = _approve(_store(path), commands=("notify", "system.run"))
    assert (saved.scope, saved.decided_at) == ("admin", 1234)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    again = _store(path)
    assert again.verified()
    assert again.get("dev-1") == saved
    assert again.list() == [saved]
    assert again.get("dev-2") is None


def test_a_rejection_records_nothing_as_approved(tmp_path: Path) -> None:
    store = _store(tmp_path / "a.json")
    _approve(store)
    rejected = store.put("dev-1", "rejected", commands=(), caps=(), permissions={})
    assert (rejected.state, rejected.commands, rejected.scope) == ("rejected", (), None)
    with pytest.raises(ValueError, match="rejection"):
        store.put("dev-1", "rejected", commands=("notify",), caps=(), permissions={})
    assert _store(tmp_path / "a.json").get("dev-1") == rejected


def test_a_file_widened_outside_the_gateway_approves_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    _approve(_store(path))
    body = json.loads(path.read_text(encoding="utf-8"))
    body["approvals"][0]["commands"].append("system.run")
    body["approvals"][0]["scope"] = "admin"
    path.write_text(json.dumps(body), encoding="utf-8")
    tampered = _store(path)
    assert tampered.verified()
    assert tampered.get("dev-1") is None and tampered.list() == []
    # Sealed with another vault's key, or not sealed at all: the same.
    _approve(_store(path))
    assert _store(path, b"other" * 8).get("dev-1") is None
    path.write_text("{not json", encoding="utf-8")
    assert _store(path).list() == []


def test_the_file_is_read_once(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    store = _store(path)
    first = _approve(store)
    other = _store(tmp_path / "b.json")
    _approve(other, commands=("notify", "system.run"))
    path.write_bytes((tmp_path / "b.json").read_bytes())
    assert store.get("dev-1") == first


def test_nothing_counts_or_changes_while_the_vault_is_locked(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    saved = _approve(_store(path))
    key: list[bytes | None] = [None]
    store = NodeApprovals(path=path, seal_key=lambda: key[0])
    assert not store.verified()
    assert store.get("dev-1") is None
    for change in (lambda: _approve(store, "dev-2"), lambda: store.remove("dev-1"), store.list):
        with pytest.raises(NodeApprovalsLockedError):
            change()
    key[0] = _KEY
    assert store.verified() and store.get("dev-1") == saved
    # Verified in this process: locking the vault again takes no approval away,
    # and still lets nothing be written.
    key[0] = None
    assert store.get("dev-1") == saved
    with pytest.raises(NodeApprovalsLockedError):
        store.remove("dev-1")
    assert store.get("dev-1") == saved


def test_an_approval_that_cannot_be_saved_is_not_made(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    store = _store(blocker / "a.json")
    with pytest.raises(NodeApprovalsWriteError):
        _approve(store)
    assert store.get("dev-1") is None and store.list() == []


def test_remove_and_the_cap(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    store = _store(path)
    for index in range(MAX_NODE_APPROVALS):
        _approve(store, f"dev-{index}")
    with pytest.raises(NodeApprovalsFullError):
        _approve(store, "one-more")
    # Deciding again for a device already recorded is not one more.
    _approve(store, "dev-0", commands=("notify", "open"))
    assert store.remove("dev-0") is True
    assert store.remove("dev-0") is False
    assert _store(path).get("dev-0") is None
    assert len(_store(path).list()) == MAX_NODE_APPROVALS - 1
