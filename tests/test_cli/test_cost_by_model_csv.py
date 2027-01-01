"""``agentos cost --by-model`` groups by model in every form of output.

With ``--csv`` or ``--export`` the option was ignored: the rows came out one per
session, as without it.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app

runner = CliRunner()


def _row(session: str, model: str | None, tokens: int, cost: float) -> dict[str, Any]:
    return {
        "sessionKey": session,
        "model": model,
        "inputTokens": tokens,
        "outputTokens": 10,
        "costUsd": cost,
    }


_GROUPED = [
    ["Model", "Input", "Output", "Cost"],
    ["model-a", "300", "20", "0.75"],
    ["model-b", "50", "10", "0.125"],
    ["unknown", "5", "10", "0.0"],
]


@pytest.fixture
def payload(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "breakdown": [
            _row("agent:main:one", "model-b", 50, 0.125),
            _row("agent:main:one", "model-a", 100, 0.25),
            _row("agent:main:two", "model-a", 200, 0.5),
            _row("agent:main:two", None, 5, 0.0),
        ],
        "totalCostUsd": 0.875,
    }
    monkeypatch.setattr("agentos.cli.cost_cmd.run_gateway_sync", lambda *_a, **_k: answer)
    return answer


def _records(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def test_csv(payload: dict[str, Any]) -> None:
    result = runner.invoke(app, ["cost", "--by-model", "--csv"])

    assert result.exit_code == 0, result.output
    assert _records(result.stdout) == _GROUPED
    assert result.stderr == ""


def test_an_exported_csv(payload: dict[str, Any], tmp_path: Path) -> None:
    target = tmp_path / "reports" / "models.csv"

    result = runner.invoke(app, ["cost", "--by-model", "--export", str(target)])

    assert result.exit_code == 0, result.output
    assert _records(target.read_bytes().decode("utf-8")) == _GROUPED


def test_an_exported_json_is_what_json_prints(payload: dict[str, Any], tmp_path: Path) -> None:
    target = tmp_path / "models.json"

    exported = runner.invoke(app, ["cost", "--by-model", "--export", str(target)])
    printed = runner.invoke(app, ["cost", "--by-model", "--json"])

    assert exported.exit_code == 0 and printed.exit_code == 0
    report = json.loads(target.read_text(encoding="utf-8"))
    assert report == json.loads(printed.stdout)
    assert [row["model"] for row in report["byModel"]] == ["model-a", "model-b", "unknown"]


def test_what_the_rows_leave_out_is_said_beside_the_csv(payload: dict[str, Any]) -> None:
    payload.update(truncated=True, missedCalls=True)

    result = runner.invoke(app, ["cost", "--by-model", "--csv"])

    assert _records(result.stdout) == _GROUPED
    assert "Grouped from the 4 most recent rows" in result.stderr
    assert "Incomplete" in result.stderr
