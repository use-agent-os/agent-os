"""The contract-schema loader reads the registry's export layout, and only when present.

``contract_fixture/`` holds files in the exact layout the gateway's contract
registry exports (``_frames.json`` with frames keyed by model name and the
error-code sets; ``_events.json`` with the event names; one
``<module>.json`` per contract module), trimmed to a few entries. If the
loader stopped finding frames, methods, codes or event names in that layout,
validation would silently switch off; these tests fail instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from bb_contract import (
    CONTRACT,
    ERROR_CODES,
    ERROR_DETAIL_CODES,
    error_code_problems,
    frame_errors,
    load_contract,
    schema_errors,
)
from bb_methods import READS

FIXTURE = Path(__file__).resolve().parent / "contract_fixture"
HELLO = {
    "type": "hello-ok",
    "protocol": 3,
    "server": {"version": "0", "conn_id": "c1"},
    "features": {"methods": ["health"], "events": ["tick"], "capabilities": []},
    "snapshot": {},
    "policy": {"max_payload": 1},
    "auth": {"nonce": "n"},
}


def test_a_tree_without_schemas_validates_nothing(tmp_path: Path) -> None:
    contract = load_contract(tmp_path / "missing")
    assert contract.present is False
    assert contract.result_schema("health") is None
    assert contract.frame_schema("hello-ok") is None
    assert schema_errors(contract.result_schema("health"), {"whatever": 1}) == []
    assert frame_errors({"type": "hello-ok"}, contract) == []


def test_the_registry_layout_is_read() -> None:
    contract = load_contract(FIXTURE)

    assert contract.files == ("_events.json", "_frames.json", "builtins.json", "models.json")
    # Frames are exported under their model name; wire names map onto them.
    assert contract.frame_schema("hello-ok") is contract.frame_schema("HelloOk") is not None
    assert contract.frame_schema("res") is not None
    assert contract.frame_schema("event") is not None
    assert {"INVALID_REQUEST", "METHOD_NOT_FOUND"} <= contract.error_codes
    assert "PROTOCOL_MISMATCH" in contract.error_detail_codes
    assert {"health", "status", "models.list"} <= contract.methods.keys()
    assert {"tick", "session.event.done"} <= contract.event_names


def test_registry_schemas_are_enforced() -> None:
    contract = load_contract(FIXTURE)

    assert frame_errors(HELLO, contract) == []
    assert frame_errors({**HELLO, "protocol": "3"}, contract) == [
        "protocol: '3' is not of type 'integer'"
    ]
    assert frame_errors({"type": "hello-ok"}, contract) != []
    health = contract.result_schema("health")
    assert schema_errors(health, {"status": "ok", "uptime_ms": 3, "extra": True}) == []
    assert schema_errors(health, {"status": "ok"}) == ["<root>: 'uptime_ms' is a required property"]
    # A schema with its own $defs (models.list's ModelInfo) resolves its refs.
    models = contract.result_schema("models.list")
    assert models is not None and "$defs" in models
    assert schema_errors(models, {"models": [{"id": 1}]}) != []
    # The envelope of an event and of an error answer.
    assert frame_errors({"type": "event", "event": "tick", "payload": {}}, contract) == []
    assert frame_errors({"type": "event", "payload": {}}, contract) == [
        "<root>: 'event' is a required property",
        "event None is not in the exported event names",
    ]
    assert frame_errors({"type": "event", "event": "chat.done", "payload": {}}, contract) == [
        "event 'chat.done' is not in the exported event names"
    ]
    # Without exported names, any name passes.
    names_off = load_contract(FIXTURE)
    names_off.event_names = frozenset()
    assert frame_errors({"type": "event", "event": "chat.done", "payload": {}}, names_off) == []
    refused = {"type": "res", "id": "1", "ok": False, "error": {"code": "BOGUS", "message": "m"}}
    assert frame_errors(refused, contract) == ["error: undeclared error.code 'BOGUS'"]


def test_a_method_exported_twice_is_an_error(tmp_path: Path) -> None:
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text(
            json.dumps({"module": name, "methods": {"health": {"params": {}, "result": {}}}}),
            encoding="utf-8",
        )
    with pytest.raises(ValueError, match="health is exported by both a.json and b.json"):
        load_contract(tmp_path)


@pytest.mark.parametrize(
    ("error", "problems"),
    [
        ({"code": "INVALID_REQUEST"}, []),
        ({"code": "QUEUE_FULL"}, []),
        ({"code": "ACP_SESSION_CLOSED"}, []),
        ({"code": "trading.bracket.invalid"}, []),
        ({"code": "sessions.contextCompact.review_failed"}, []),
        ({"code": "FORBIDDEN", "details": {"code": "METHOD_NOT_ALLOWED_OVER_HTTP"}}, []),
        ({"code": "INVALID_REQUEST", "details": {"code": "workspace.unsupported"}}, []),
        ({"code": "SOMETHING_NEW"}, ["undeclared error.code 'SOMETHING_NEW'"]),
        ({"code": "a.B"}, ["undeclared error.code 'a.B'"]),
        ({"code": ".x"}, ["undeclared error.code '.x'"]),
        (
            {"code": "INVALID_REQUEST", "details": {"code": "NOT_A_REASON"}},
            ["undeclared error.details.code 'NOT_A_REASON'"],
        ),
    ],
)
def test_error_codes_are_checked_against_the_declared_sets(
    error: dict[str, object], problems: list[str]
) -> None:
    assert error_code_problems(error, load_contract(FIXTURE)) == problems
    assert error_code_problems(error, load_contract(FIXTURE / "missing")) == problems


def test_the_built_in_code_sets_match_the_fixture_export() -> None:
    contract = load_contract(FIXTURE)
    assert contract.error_codes == ERROR_CODES
    assert ERROR_DETAIL_CODES <= contract.error_detail_codes


def test_an_exported_tree_switches_validation_on() -> None:
    """Once the tree exports schemas, the checks above must find something in it."""
    if not CONTRACT.present:
        pytest.skip("this tree exports no contract schemas yet")
    assert CONTRACT.frame_schema("hello-ok") is not None, CONTRACT.files
    assert CONTRACT.error_codes and CONTRACT.error_detail_codes, CONTRACT.files
    assert any(CONTRACT.result_schema(method) for method in READS), CONTRACT.files
    assert "connect.challenge" in CONTRACT.event_names, CONTRACT.files
