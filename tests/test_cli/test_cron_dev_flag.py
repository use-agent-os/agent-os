"""``agentos cron add|update --dev`` and the note about grants a job lacks."""

from __future__ import annotations

import re
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import cron_cmd
from agentos.cli.main import app

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

_MISSING = [
    {
        "grant": "elevated",
        "lacks": "no shell and no file writes (exec_command, write_file, edit_file)",
        "fix": "--elevated",
    },
    {
        "grant": "acp",
        "lacks": "cannot start coding harnesses (sessions_spawn runtime='acp')",
        "fix": "--acp <harness ids>",
    },
]


def _plain(output: str) -> str:
    return " ".join(_ANSI.sub("", output).replace("│", " ").split())


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The gateway's answer, and what the CLI sent it."""
    state: dict[str, Any] = {"calls": [], "reply": {"id": "job-1", "missingGrants": []}}

    class _Client:
        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            state["calls"].append((method, params))
            return state["reply"]

    def _runner(fn, **_kwargs):
        import asyncio

        return asyncio.run(fn(_Client()))

    monkeypatch.setattr(cron_cmd, "run_gateway_sync", _runner)
    return state


def _add(*extra: str) -> list[str]:
    return ["cron", "add", "--every", "1h", "--job-kind", "agent_turn", "--text", "fix", *extra]


def test_cron_add_dev_asks_the_gateway_for_a_dev_job(gateway) -> None:
    result = runner.invoke(app, _add("--dev"))

    assert result.exit_code == 0, result.output
    method, params = gateway["calls"][-1]
    assert method == "cron.add" and params["dev"] is True
    # The gateway picks the installed harnesses: the CLI names none.
    assert "acp" not in params and "elevated" not in params and "delegation" not in params


def test_cron_add_dev_keeps_the_grants_named_beside_it(gateway) -> None:
    result = runner.invoke(app, _add("--dev", "--acp", "codex", "--no-delegation"))

    assert result.exit_code == 0, result.output
    params = gateway["calls"][-1][1]
    assert params["dev"] is True and params["delegation"] is False
    assert params["acp"] == {"agents": ["codex"], "worktree": True}


def test_cron_update_dev_is_a_change_on_its_own(gateway) -> None:
    result = runner.invoke(app, ["cron", "update", "job-1", "--dev"])

    assert result.exit_code == 0, result.output
    assert gateway["calls"][-1] == ("cron.update", {"id": "job-1", "dev": True})


def test_cron_add_without_dev_sends_no_dev(gateway) -> None:
    result = runner.invoke(app, _add())

    assert result.exit_code == 0, result.output
    assert "dev" not in gateway["calls"][-1][1]


@pytest.mark.parametrize("command", ["add", "update", "status"])
def test_the_result_says_what_the_job_cannot_do(gateway, command: str) -> None:
    gateway["reply"] = {"id": "job-1", "missingGrants": _MISSING}
    argv = {
        "add": _add(),
        "update": ["cron", "update", "job-1", "--name", "nightly"],
        "status": ["cron", "status", "job-1"],
    }[command]

    result = runner.invoke(app, argv)

    assert result.exit_code == 0, result.output
    text = _plain(result.output)
    assert "no shell and no file writes" in text and "edit_file); add --elevated" in text
    assert "cannot start coding harnesses" in text and "add --acp <harness ids>" in text
    assert "agentos cron update job-1 --dev" in text
    assert "missingGrants" not in text


def test_a_job_with_every_grant_gets_no_note(gateway) -> None:
    result = runner.invoke(app, _add("--dev"))

    assert result.exit_code == 0, result.output
    assert "reports success either way" not in _plain(result.output)


def test_json_output_carries_the_list_untouched(gateway) -> None:
    gateway["reply"] = {"id": "job-1", "missingGrants": _MISSING}

    result = runner.invoke(app, _add("--json"))

    assert result.exit_code == 0, result.output
    assert '"missingGrants"' in result.output and "reports success" not in result.output
