"""Render the contract as JSON Schema files under ``contract/schema/``.

One ``<module>.json`` per contract file with at least one spec, plus
``_frames.json`` for the frames, the handshake and the error codes, and
``_events.json`` for the event names (:mod:`agentos.gateway.contract.events`):
``{"events": [every name], "fixed": [...], "families": [{"prefix", "source",
"members"}]}``. The method and frame documents are rendered again as
TypeScript under ``frontend/src/lib/protocol/``
(:mod:`agentos.gateway.contract.typescript`); ``_events.json`` is not. Both
sets are checked in; ``scripts/protocol_schema.py check`` (and a test) fails
when they no longer match the code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from agentos.gateway import protocol
from agentos.gateway.contract import events, typescript
from agentos.gateway.contract.table import ContractTable, load_table

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
FRAMES_FILE = "_frames.json"
EVENTS_FILE = "_events.json"
#: Where the TypeScript goes: a source checkout's console (absent from a wheel).
TS_DIR = Path(__file__).resolve().parents[4] / "frontend" / "src" / "lib" / "protocol"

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
#: Frames a client sends: listed under every spelling, like method params.
_CLIENT_FRAMES = frozenset({protocol.ReqFrame, protocol.PingFrame, protocol.ConnectParams})


class _EverySpelling(GenerateJsonSchema):
    """List a field under every name validation accepts, not only the first.

    pydantic names a property after a field's first alias; ``name`` accepted
    for ``id``, or ``display_name`` for ``displayName``, would be invisible.
    The other names are added after it, optional, with the same schema.
    Used for what a client sends (params, client frames) only: a result keeps
    one spelling, so a field the handler always returns stays required.
    """

    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        json_schema = super().model_schema(schema)
        properties = json_schema.get("properties")
        if not isinstance(properties, dict):
            return json_schema
        model = schema["cls"]
        by_name = bool(model.model_config.get("populate_by_name"))
        #: The property pydantic emitted → the other names of the same field.
        spelled: dict[str, list[str]] = {}
        for field_name, info in model.model_fields.items():
            names = _accepted_names(field_name, info.alias, info.validation_alias, by_name)
            primary = next((name for name in names if name in properties), None)
            others = [name for name in names if name not in properties]
            if primary is not None and others:
                spelled[primary] = others
        if not spelled:
            return json_schema
        merged: dict[str, Any] = {}
        for name, value in properties.items():
            merged[name] = value
            for other in spelled.get(name, ()):
                merged[other] = value
        json_schema["properties"] = merged
        required = json_schema.get("required")
        if required:
            # Either spelling satisfies a required field, so neither is required.
            json_schema["required"] = [name for name in required if name not in spelled]
            if not json_schema["required"]:
                del json_schema["required"]
        return json_schema


def _accepted_names(
    field_name: str, alias: str | None, validation_alias: Any, by_name: bool
) -> list[str]:
    names: list[str] = []
    if isinstance(validation_alias, AliasChoices):
        names.extend(choice for choice in validation_alias.choices if isinstance(choice, str))
    elif isinstance(validation_alias, str):
        names.append(validation_alias)
    elif alias is not None:
        names.append(alias)
    if by_name or not names:
        names.append(field_name)
    return list(dict.fromkeys(names))


def _schema(annotation: Any, *, every_spelling: bool) -> dict[str, Any]:
    generator = _EverySpelling if every_spelling else GenerateJsonSchema
    return TypeAdapter(annotation).json_schema(schema_generator=generator)


def _dump(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=True) + "\n"


def _frames_document() -> dict[str, Any]:
    return {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "min_protocol_version": protocol.MIN_PROTOCOL_VERSION,
        "error_codes": [code.value for code in protocol.ErrorCode],
        "error_detail_codes": [code.value for code in protocol.ErrorDetailCode],
        "frames": {
            model.__name__: _schema(model, every_spelling=model in _CLIENT_FRAMES)
            for model in _FRAME_MODELS
        },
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
                "params": _schema(spec.params, every_spelling=True),
                "result": _schema(spec.result, every_spelling=False),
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


def render_typescript(table: ContractTable | None = None) -> dict[str, str]:
    """File name → content of every TypeScript file, rendered from the schema files.

    One file per contract module, specs or not, so a module's first spec
    changes that module's file and no shared one.
    """

    table = table if table is not None else load_table()
    return typescript.render(render(table), [f.module for f in table.files])


def _read(path: Path) -> str:
    # Normalised: a Windows checkout may have turned the newlines into CRLF.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _differences(directory: Path, expected: dict[str, str], pattern: str) -> list[str]:
    problems: list[str] = []
    for name, content in expected.items():
        path = directory / name
        if not path.exists():
            problems.append(f"missing: {name}")
        elif _read(path) != content:
            problems.append(f"stale: {name}")
    for path in sorted(directory.glob(pattern)) if directory.exists() else []:
        if path.name not in expected:
            problems.append(f"no longer generated: {path.name}")
    return problems


def _bring_up_to_date(directory: Path, expected: dict[str, str], pattern: str) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    for name, content in expected.items():
        path = directory / name
        if path.exists() and _read(path) == content:
            continue
        path.write_text(content, encoding="utf-8", newline="\n")
        changed.append(f"wrote {name}")
    for path in sorted(directory.glob(pattern)):
        if path.name not in expected:
            path.unlink()
            changed.append(f"removed {path.name}")
    return changed


def check(directory: Path = SCHEMA_DIR, ts_directory: Path = TS_DIR) -> list[str]:
    """What differs between the checked-in files and the code (empty: current)."""

    table = load_table()
    return _differences(directory, render(table), "*.json") + _differences(
        ts_directory, render_typescript(table), typescript.GENERATED_GLOB
    )


def write(directory: Path = SCHEMA_DIR, ts_directory: Path = TS_DIR) -> list[str]:
    """Bring the files up to date; returns what changed (``wrote x.json``, ``removed y.json``)."""

    table = load_table()
    return _bring_up_to_date(directory, render(table), "*.json") + _bring_up_to_date(
        ts_directory, render_typescript(table), typescript.GENERATED_GLOB
    )
