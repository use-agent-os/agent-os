"""``agentos cron add|update --delegation`` reaches the gateway as ``delegation``."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import cron_cmd
from agentos.cli.main import app

runner = CliRunner()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    recorded: list[tuple[str, dict[str, Any]]] = []

    class _Client:
        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            recorded.append((method, params))
            return {"id": "job-1"}

    def _runner(fn, **_kwargs):
        import asyncio

        return asyncio.run(fn(_Client()))

    monkeypatch.setattr(cron_cmd, "run_gateway_sync", _runner)
    monkeypatch.setattr(cron_cmd, "_emit_success", lambda *a, **kw: None)
    return recorded


def _add(*extra: str) -> list[str]:
    return ["cron", "add", "--every", "1h", "--job-kind", "agent_turn", "--text", "brief", *extra]


def test_cron_add_sends_the_opt_in(calls) -> None:
    result = runner.invoke(app, _add("--delegation"))

    assert result.exit_code == 0, result.output
    method, params = calls[-1]
    assert method == "cron.add"
    assert params["delegation"] is True


def test_cron_add_without_the_flag_sends_nothing(calls) -> None:
    result = runner.invoke(app, _add())

    assert result.exit_code == 0, result.output
    assert "delegation" not in calls[-1][1]


@pytest.mark.parametrize(("flag", "expected"), [("--delegation", True), ("--no-delegation", False)])
def test_cron_update_toggles_it_on_its_own(calls, flag: str, expected: bool) -> None:
    result = runner.invoke(app, ["cron", "update", "job-1", flag])

    assert result.exit_code == 0, result.output
    method, params = calls[-1]
    assert method == "cron.update"
    # Sent alone, so the gateway merges it into the job's stored policy
    # instead of replacing the allow/deny lists.
    assert params == {"id": "job-1", "delegation": expected}
