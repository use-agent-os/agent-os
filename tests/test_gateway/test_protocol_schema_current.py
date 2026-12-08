"""The checked-in JSON Schema export matches the contract in code.

Regenerate with ``python scripts/protocol_schema.py write``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.gateway.contract import export
from scripts import protocol_schema


def test_checked_in_schema_files_are_current() -> None:
    problems = export.check()
    assert problems == [], (
        "the contract schema files are out of date; run "
        f"python scripts/protocol_schema.py write\n{problems}"
    )


def test_check_and_write_find_and_fix_drift(tmp_path: Path) -> None:
    assert export.check(tmp_path) == [f"missing: {name}" for name in export.render()]
    assert sorted(export.write(tmp_path)) == sorted(f"wrote {name}" for name in export.render())
    assert export.write(tmp_path) == []
    assert export.check(tmp_path) == []

    (tmp_path / "models.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "gone.json").write_text("{}\n", encoding="utf-8")
    assert export.check(tmp_path) == ["stale: models.json", "no longer generated: gone.json"]
    assert export.write(tmp_path) == ["wrote models.json", "removed gone.json"]
    assert not (tmp_path / "gone.json").exists()


def test_crlf_checkouts_count_as_current(tmp_path: Path) -> None:
    export.write(tmp_path)
    for path in tmp_path.glob("*.json"):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert export.check(tmp_path) == []


def test_written_files_use_lf_newlines(tmp_path: Path) -> None:
    export.write(tmp_path)
    for path in tmp_path.glob("*.json"):
        assert b"\r\n" not in path.read_bytes(), path.name


def test_script_check_exits_zero_when_current(capsys: pytest.CaptureFixture[str]) -> None:
    assert protocol_schema.main(["check"]) == 0
    assert "schema files are current" in capsys.readouterr().out
