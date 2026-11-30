from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.checkpoints import summary
from agentos.checkpoints.store import CheckpointPolicy, CheckpointStore, reset_runtime_state


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test gets its own state dir (shadow stores), clean timers and no cached summary."""
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    reset_runtime_state()
    summary.clear_cache()
    yield
    reset_runtime_state()
    summary.clear_cache()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work space"  # a space: argv and pathspec handling must cope
    root.mkdir()
    return root


@pytest.fixture
def make_store(workspace: Path):
    def _make(**policy: object) -> CheckpointStore:
        return CheckpointStore(workspace, CheckpointPolicy(**policy))  # type: ignore[arg-type]

    return _make
