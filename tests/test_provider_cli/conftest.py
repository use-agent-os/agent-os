"""Fixtures for the subscription CLI provider tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from cli_provider_helpers import FAKE_ARGV, FakeHome

from agentos.provider.cli import CliProvider, CliProviderSettings
from agentos.provider.cli.runs import live_run_count, shutdown_all_runs
from agentos.provider.cli.sessions import SessionBindingStore


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHome:
    root = tmp_path / "fake-cli-home"
    root.mkdir()
    monkeypatch.setenv("FAKE_CLI_HOME", str(root))
    return FakeHome(root)


@pytest.fixture
def store(tmp_path: Path) -> SessionBindingStore:
    return SessionBindingStore(tmp_path / "bindings" / "sessions.json")


@pytest.fixture
def make_provider(
    fake_home: FakeHome, store: SessionBindingStore, tmp_path: Path
) -> Callable[..., CliProvider]:
    workdir = tmp_path / "workdir"
    workdir.mkdir()

    def _make(provider_id: str, model: str = "fake-model", **settings: Any) -> CliProvider:
        return CliProvider(
            provider_id,
            model,
            settings=CliProviderSettings(**settings),
            store=store,
            workdir=str(workdir),
            argv_prefix=FAKE_ARGV,
        )

    return _make


@pytest.fixture(autouse=True)
async def _no_leaked_runs() -> AsyncIterator[None]:
    yield
    leaked = live_run_count()
    await shutdown_all_runs()
    assert leaked == 0, f"{leaked} CLI run(s) left alive by the test"
