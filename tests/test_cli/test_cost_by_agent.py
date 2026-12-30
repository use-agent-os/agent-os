"""``agentos cost --by-agent`` groups the breakdown rows by agent (#4163 item 8).

Mirrors ``--by-model``: the grouping is client-side over the rows the gateway
already returns, so no RPC change is involved. ``agentos cost --daily`` is the
remaining half of item 8 and is not covered here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app

runner = CliRunner()

_ROWS = [
    {
        "sessionKey": "agent:main:main",
        "model": "claude-sonnet-5",
        "agentId": "main",
        "inputTokens": 1000,
        "outputTokens": 100,
        "costUsd": 0.01,
    },
    {
        "sessionKey": "agent:main:telegram:group:1",
        "model": "gpt-5.5",
        "agentId": "main",
        "inputTokens": 500,
        "outputTokens": 50,
        "costUsd": 0.002,
    },
    {
        "sessionKey": "agent:researcher:main",
        "model": "claude-sonnet-5",
        "agent_id": "researcher",
        "inputTokens": 2000,
        "outputTokens": 200,
        "costUsd": 0.02,
    },
    {
        "sessionKey": "legacy",
        "model": "gpt-5.5",
        "inputTokens": 10,
        "outputTokens": 1,
        "costUsd": 0.0001,
    },
]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"breakdown": _ROWS, "totalCostUsd": 0.0321}

    monkeypatch.setattr("agentos.cli.cost_cmd.run_gateway_sync", _fake_run)


def test_cost_by_agent_json_aggregates_across_models(gateway: None) -> None:
    result = runner.invoke(app, ["cost", "--by-agent", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "byAgent": [
            {"agentId": "main", "inputTokens": 1500, "outputTokens": 150, "costUsd": 0.012},
            {
                "agentId": "researcher",
                "inputTokens": 2000,
                "outputTokens": 200,
                "costUsd": 0.02,
            },
            {"agentId": "unknown", "inputTokens": 10, "outputTokens": 1, "costUsd": 0.0001},
        ],
        "totalCostUsd": 0.0321,
        "truncated": False,
        "limit": None,
    }


def test_cost_by_agent_table(gateway: None) -> None:
    result = runner.invoke(app, ["cost", "--by-agent"])

    assert result.exit_code == 0, result.output
    assert "Cost by Agent" in result.output
    assert "main" in result.output
    assert "researcher" in result.output
    assert "1,500" in result.output
    assert "$0.012000" in result.output


def test_cost_by_model_json_unchanged(gateway: None) -> None:
    result = runner.invoke(app, ["cost", "--by-model", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "byModel": [
            {"model": "claude-sonnet-5", "inputTokens": 3000, "outputTokens": 300, "costUsd": 0.03},
            {"model": "gpt-5.5", "inputTokens": 510, "outputTokens": 51, "costUsd": 0.0021},
        ],
        "totalCostUsd": 0.0321,
        "truncated": False,
        "limit": None,
    }


def test_cost_by_model_and_by_agent_rejected(gateway: None) -> None:
    result = runner.invoke(app, ["cost", "--by-model", "--by-agent"])

    assert result.exit_code != 0
    assert "--by-model and --by-agent cannot be combined" in result.output


def test_cost_by_agent_truncated_note_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"breakdown": _ROWS, "totalCostUsd": 0.0321, "truncated": True, "limit": 4}

    monkeypatch.setattr("agentos.cli.cost_cmd.run_gateway_sync", _fake_run)

    result = runner.invoke(app, ["cost", "--by-agent", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["truncated"] is True
    assert payload["limit"] == 4

    result = runner.invoke(app, ["cost", "--by-agent"])
    assert result.exit_code == 0, result.output
    assert "Grouped from the 4 most recent rows; more match (truncated)." in result.output
