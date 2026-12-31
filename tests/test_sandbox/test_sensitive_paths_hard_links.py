"""A hard link to a protected file is recognised by the identity of the file."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agentos.sandbox import sensitive_paths
from agentos.sandbox.sensitive_paths import floor_only, hard_link_marker


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    (root / ".ssh" / "keys").mkdir(parents=True)
    (root / "ws").mkdir()
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(root / "state-root"))
    monkeypatch.setattr(sensitive_paths, "_link_scans", {})
    return root


def _link(source: Path, name: Path, text: str = "x") -> Path:
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(text)
    name.hardlink_to(source)
    return name


def test_a_link_is_named_by_the_place_it_leads_to(home: Path) -> None:
    key = _link(home / ".ssh" / "keys" / "deploy", home / "ws" / "a")
    vault = _link(home / "state-root" / "wallets" / "k.json", home / "ws" / "b")
    assert hard_link_marker(key) == "~/.ssh"
    assert hard_link_marker(vault) == str(home / "state-root" / "wallets")
    with floor_only():
        assert hard_link_marker(key) is None
        assert hard_link_marker(vault) is not None


def test_ordinary_files_are_not_swept_in(home: Path) -> None:
    single = home / "ws" / "single"
    single.write_text("x")
    linked = _link(home / "cache" / "module.py", home / "ws" / "module.py")
    # A local clone shares the object files of the gateway's repository.
    clone = _link(home / "state-root" / "state" / "work" / "repos" / "o" / "ab", home / "ws" / "ab")
    for path in (single, linked, clone, home / "ws", home / "ws" / "missing"):
        assert hard_link_marker(path) is None, path


def test_many_linked_files_are_checked_with_one_scan(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sensitive_paths.time, "monotonic", lambda: 100.0)
    scans: list[Path] = []
    real = sensitive_paths._linked_files
    monkeypatch.setattr(
        sensitive_paths, "_linked_files", lambda place: scans.append(place) or real(place)
    )
    links = [_link(home / "cache" / f"{n}", home / "ws" / f"{n}") for n in range(20)]
    assert [hard_link_marker(link) for link in links] == [None] * 20
    assert len(scans) == len(set(scans))
    # A link made later is seen once the scan is a second old.
    key = _link(home / ".ssh" / "deploy", home / "ws" / "key")
    monkeypatch.setattr(sensitive_paths.time, "monotonic", lambda: 101.0)
    assert hard_link_marker(key) == "~/.ssh"


def test_a_scan_stops_at_its_limit(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[str] = []
    for n in range(10):
        (home / ".ssh" / f"k{n}").write_text("x")
    monkeypatch.setattr(sensitive_paths, "_LINK_SCAN_FILES", 4)
    real = os.stat
    monkeypatch.setattr(
        sensitive_paths.os, "stat", lambda p, **kw: looked.append(str(p)) or real(p, **kw)
    )
    list(sensitive_paths._linked_files(home / ".ssh"))
    assert len([p for p in looked if p.startswith(str(home / ".ssh"))]) == 4
