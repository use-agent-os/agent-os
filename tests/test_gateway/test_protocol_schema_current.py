"""The checked-in JSON Schema and TypeScript export matches the contract in code.

Regenerate with ``uv run python scripts/protocol_schema.py write``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.gateway.contract import export
from scripts import protocol_schema

REGENERATE = "uv run python scripts/protocol_schema.py write"


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    """A schema directory and a TypeScript directory, both empty."""

    return tmp_path / "schema", tmp_path / "protocol"


def test_checked_in_schema_files_are_current() -> None:
    problems = export.check()
    assert problems == [], f"the contract's export is out of date; run {REGENERATE}\n{problems}"


def test_the_typescript_sits_in_the_console_source() -> None:
    assert export.TS_DIR.parts[-4:] == ("frontend", "src", "lib", "protocol")
    assert (export.TS_DIR / "index.ts").is_file()


def test_check_and_write_find_and_fix_drift(dirs: tuple[Path, Path]) -> None:
    schema, ts = dirs
    every = [*export.render(), *export.render_typescript()]
    assert export.check(schema, ts) == [f"missing: {name}" for name in every]
    assert sorted(export.write(schema, ts)) == sorted(f"wrote {name}" for name in every)
    assert export.write(schema, ts) == []
    assert export.check(schema, ts) == []

    (schema / "models.json").write_text("{}\n", encoding="utf-8")
    (schema / "gone.json").write_text("{}\n", encoding="utf-8")
    assert export.check(schema, ts) == ["stale: models.json", "no longer generated: gone.json"]
    assert export.write(schema, ts) == ["wrote models.json", "removed gone.json"]
    assert not (schema / "gone.json").exists()


def test_check_and_write_cover_the_typescript(dirs: tuple[Path, Path]) -> None:
    schema, ts = dirs
    export.write(schema, ts)
    (ts / "models.generated.ts").write_text("export {}\n", encoding="utf-8")
    (ts / "gone.generated.ts").write_text("export {}\n", encoding="utf-8")
    # Hand-written files beside the generated ones are never checked or removed.
    (ts / "index.ts").write_text("export {}\n", encoding="utf-8")
    assert export.check(schema, ts) == [
        "stale: models.generated.ts",
        "no longer generated: gone.generated.ts",
    ]
    assert export.write(schema, ts) == ["wrote models.generated.ts", "removed gone.generated.ts"]
    assert (ts / "index.ts").read_text(encoding="utf-8") == "export {}\n"


def test_crlf_checkouts_count_as_current(dirs: tuple[Path, Path]) -> None:
    export.write(*dirs)
    for directory in dirs:
        for path in directory.iterdir():
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert export.check(*dirs) == []


def test_written_files_use_lf_newlines(dirs: tuple[Path, Path]) -> None:
    export.write(*dirs)
    for directory in dirs:
        for path in directory.iterdir():
            assert b"\r\n" not in path.read_bytes(), path.name


def test_script_check_exits_zero_when_current(capsys: pytest.CaptureFixture[str]) -> None:
    assert protocol_schema.main(["check"]) == 0
    assert "schema files are current" in capsys.readouterr().out


def test_script_check_names_the_one_command_to_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(export, "check", lambda: ["stale: chat.generated.ts", "missing: chat.json"])
    assert protocol_schema.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "stale: frontend/src/lib/protocol/chat.generated.ts" in out
    assert "missing: src/agentos/gateway/contract/schema/chat.json" in out
    assert out.rstrip().endswith(f"run {REGENERATE}")
