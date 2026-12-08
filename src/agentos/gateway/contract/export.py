"""Render the contract as JSON Schema files under ``contract/schema/``.

One ``<module>.json`` per contract file with at least one spec, plus
``_frames.json`` for the frames, the handshake and the error codes, and
``_events.json`` for the event names (:mod:`agentos.gateway.contract.events`):
``{"events": [every name], "fixed": [...], "families": [{"prefix", "source",
"members"}]}``. The files
are checked in; ``scripts/protocol_schema.py check`` (and a test) fails when
they no longer match the code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from agentos.gateway import protocol
from agentos.gateway.contract import events
from agentos.gateway.contract.table import ContractTable, load_table

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
FRAMES_FILE = "_frames.json"
EVENTS_FILE = "_events.json"

_FRAME_MODELS: tuple[type[Any], ...] = (
    protocol.ReqFrame,
    protocol.ResFrame,
    protocol.ErrorShape,
    protocol.EventFrame,
    protocol.PingFrame,
    protocol.PongFrame,
    protocol.ConnectParams,
    protocol.HelloOk,
)


def _schema(annotation: Any) -> dict[str, Any]:
    return TypeAdapter(annotation).json_schema()


def _dump(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=True) + "\n"


def _frames_document() -> dict[str, Any]:
    return {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "min_protocol_version": protocol.MIN_PROTOCOL_VERSION,
        "error_codes": [code.value for code in protocol.ErrorCode],
        "error_detail_codes": [code.value for code in protocol.ErrorDetailCode],
        "frames": {model.__name__: _schema(model) for model in _FRAME_MODELS},
    }


def _events_document() -> dict[str, Any]:
    return {
        "events": events.event_names(),
        "fixed": sorted(events.FIXED_EVENTS),
        "families": [
            {"prefix": family.prefix, "source": family.source, "members": list(family.members())}
            for family in events.FAMILIES
        ],
    }


def render(table: ContractTable | None = None) -> dict[str, str]:
    """File name → content of every schema file, as ``write`` would leave them."""

    table = table if table is not None else load_table()
    files = {FRAMES_FILE: _dump(_frames_document())}
    files[EVENTS_FILE] = _dump(_events_document())
    for contract_file in table.files:
        if not contract_file.specs:
            continue
        methods: dict[str, Any] = {}
        for name in sorted(contract_file.specs):
            spec = contract_file.specs[name]
            entry: dict[str, Any] = {
                "params": _schema(spec.params),
                "result": _schema(spec.result),
            }
            if spec.since is not None:
                entry["since"] = spec.since
            methods[name] = entry
        # ``PENDING`` stays out: it is test bookkeeping, and adding a name
        # to it must not need a regenerate.
        files[f"{contract_file.module}.json"] = _dump(
            {"module": contract_file.module, "methods": methods}
        )
    return files


def _read(path: Path) -> str:
    # Normalised: a Windows checkout may have turned the newlines into CRLF.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def check(directory: Path = SCHEMA_DIR) -> list[str]:
    """What differs between the checked-in files and the code (empty: current)."""

    expected = render()
    problems: list[str] = []
    for name, content in expected.items():
        path = directory / name
        if not path.exists():
            problems.append(f"missing: {name}")
        elif _read(path) != content:
            problems.append(f"stale: {name}")
    for path in sorted(directory.glob("*.json")) if directory.exists() else []:
        if path.name not in expected:
            problems.append(f"no longer generated: {path.name}")
    return problems


def write(directory: Path = SCHEMA_DIR) -> list[str]:
    """Bring the files up to date; returns what changed (``wrote x.json``, ``removed y.json``)."""

    expected = render()
    directory.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    for name, content in expected.items():
        path = directory / name
        if path.exists() and _read(path) == content:
            continue
        path.write_text(content, encoding="utf-8", newline="\n")
        changed.append(f"wrote {name}")
    for path in sorted(directory.glob("*.json")):
        if path.name not in expected:
            path.unlink()
            changed.append(f"removed {path.name}")
    return changed
