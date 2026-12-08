"""The contract-schema loader validates payloads only when schemas are exported."""

from __future__ import annotations

import json
from pathlib import Path

from bb_contract import load_contract, schema_errors


def _write(directory: Path, name: str, data: object) -> None:
    (directory / name).write_text(json.dumps(data), encoding="utf-8")


def test_a_tree_without_schemas_validates_nothing(tmp_path: Path) -> None:
    contract = load_contract(tmp_path / "missing")
    assert contract.present is False
    assert contract.result_schema("health") is None
    assert contract.frame_schema("hello-ok") is None
    assert contract.knows_event("anything") is None
    assert schema_errors(contract.result_schema("health"), {"whatever": 1}) == []


def test_exported_schemas_are_loaded_and_enforced(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "builtins.json",
        {
            "$defs": {"Status": {"type": "string", "enum": ["ok", "degraded"]}},
            "methods": {
                "health": {
                    "params": None,
                    "result": {
                        "type": "object",
                        "properties": {
                            "status": {"$ref": "#/$defs/Status"},
                            "uptime_ms": {"type": "integer"},
                        },
                        "required": ["status"],
                        "additionalProperties": True,
                    },
                }
            },
        },
    )
    _write(
        tmp_path,
        "_frames.json",
        {"frames": {"hello-ok": {"type": "object", "required": ["type", "protocol"]}}},
    )
    _write(
        tmp_path,
        "_events.json",
        {"events": {"tick": None, "connect.challenge": {}}, "families": ["session.event."]},
    )
    _write(tmp_path, "notes.json", ["not", "a", "schema", "file"])

    contract = load_contract(tmp_path)

    assert contract.present is True
    # A JSON file that is not an object is not a schema file.
    assert contract.files == ("_events.json", "_frames.json", "builtins.json")
    health = contract.result_schema("health")
    assert schema_errors(health, {"status": "ok", "uptime_ms": 3, "extra": True}) == []
    assert schema_errors(health, {"status": "broken"}) == [
        "status: 'broken' is not one of ['ok', 'degraded']"
    ]
    assert schema_errors(health, {"uptime_ms": "3"}) == [
        "<root>: 'status' is a required property",
        "uptime_ms: '3' is not of type 'integer'",
    ]
    assert contract.result_schema("status") is None
    assert schema_errors(contract.frame_schema("hello-ok"), {"type": "hello-ok"}) == [
        "<root>: 'protocol' is a required property"
    ]
    assert contract.knows_event("tick") is True
    assert contract.knows_event("session.event.text_delta") is True
    assert contract.knows_event("bb.never") is False


def test_an_event_list_may_be_plain_names(tmp_path: Path) -> None:
    _write(tmp_path, "_events.json", {"events": ["tick", "health"]})
    contract = load_contract(tmp_path)
    assert contract.knows_event("health") is True
    assert contract.knows_event("presence") is False
