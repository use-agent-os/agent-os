"""``agentos cron add|update --acp`` reaches the gateway as the ``acp`` grant."""

from __future__ import annotations

import re
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import cron_cmd
from agentos.cli.main import app

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _plain(output: str) -> str:
    """Error text as words: no colour codes (CI colours option names), no box."""
    return " ".join(_ANSI.sub("", output).replace("│", " ").split())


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
    return ["cron", "add", "--every", "1h", "--job-kind", "agent_turn", "--text", "fix", *extra]


def test_cron_add_sends_the_grant(calls) -> None:
    result = runner.invoke(app, _add("--acp", "Codex, claude", "--acp-mode", "approve-all"))

    assert result.exit_code == 0, result.output
    method, params = calls[-1]
    assert method == "cron.add"
    assert params["acp"] == {
        "agents": ["codex", "claude"],
        "permission_mode": "approve-all",
        "worktree": True,
    }


def test_cron_add_leaves_the_mode_to_the_gateways_default(calls) -> None:
    result = runner.invoke(app, _add("--acp", "codex"))

    assert result.exit_code == 0, result.output
    assert calls[-1][1]["acp"] == {"agents": ["codex"], "worktree": True}


def test_cron_add_without_the_flag_sends_nothing(calls) -> None:
    result = runner.invoke(app, _add())

    assert result.exit_code == 0, result.output
    assert "acp" not in calls[-1][1]


def test_cron_update_sets_it_on_its_own(calls) -> None:
    result = runner.invoke(app, ["cron", "update", "job-1", "--acp", "codex"])

    assert result.exit_code == 0, result.output
    # Sent alone, so the gateway merges it into the job's stored policy.
    assert calls[-1] == (
        "cron.update",
        {"id": "job-1", "acp": {"agents": ["codex"], "worktree": True}},
    )


def test_cron_update_no_acp_removes_it(calls) -> None:
    result = runner.invoke(app, ["cron", "update", "job-1", "--no-acp"])

    assert result.exit_code == 0, result.output
    assert calls[-1] == ("cron.update", {"id": "job-1", "acp": False})


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--acp", "codex", "--acp-mode", "ask"], "cannot be ask"),
        (["--acp", "codex", "--acp-mode", "yolo"], "must be one of"),
        (["--acp-mode", "approve-all"], "needs --acp"),
        (["--acp", " , "], "at least one harness id"),
        (["--acp", "codex", "--no-acp"], "cannot be combined"),
    ],
)
def test_a_grant_that_cannot_work_is_refused_before_the_gateway(
    calls, args: list[str], message: str
) -> None:
    result = runner.invoke(app, _add(*args))

    assert result.exit_code != 0
    assert message in _plain(result.output)
    assert calls == []


def _listed(rows: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> str:
    from rich.console import Console

    wide = Console(width=240, record=True)
    monkeypatch.setattr(cron_cmd, "console", wide)
    cron_cmd._render_jobs(rows)
    return wide.export_text()


def test_cron_list_shows_the_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    granted = {"agents": ["codex", "claude"], "permission_mode": "approve-all", "worktree": True}

    out = _listed(
        [{"id": "job-1", "name": "nightly", "acp": granted}, {"id": "job-2", "name": "plain"}],
        monkeypatch,
    )

    assert "Harnesses" in out
    assert "codex, claude (approve-all)" in out


def test_cron_list_is_unchanged_when_no_job_has_the_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _listed([{"id": "job-2", "name": "plain", "acp": None}], monkeypatch)

    assert "Harnesses" not in out
