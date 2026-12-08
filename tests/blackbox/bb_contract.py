"""Validate wire payloads against exported contract schemas, when the tree has them.

The gateway may export JSON Schemas for its methods, frames and events under
``src/agentos/gateway/contract/schema/``. This module reads those files as
data (it never imports ``agentos``). A tree without the directory validates
nothing, so the suite runs the same before and after the export lands.

Recognised layout, every key optional:

- ``<module>.json``: ``{"methods": {"<method>": {"params": {...}, "result": {...}}},
  "$defs": {...}}``
- ``_frames.json``: ``{"frames": {"hello-ok": {...}, ...}, "$defs": {...}}``
- ``_events.json``: ``{"events": {"<name>": {...}}, "families": ["<prefix>", ...]}``
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = REPO_ROOT / "src" / "agentos" / "gateway" / "contract" / "schema"


@dataclass
class Contract:
    methods: dict[str, dict[str, Any]] = field(default_factory=dict)
    frames: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, Any] = field(default_factory=dict)
    event_families: tuple[str, ...] = ()
    files: tuple[str, ...] = ()

    @property
    def present(self) -> bool:
        return bool(self.files)

    def result_schema(self, method: str) -> dict[str, Any] | None:
        spec = self.methods.get(method) or {}
        schema = spec.get("result")
        return schema if isinstance(schema, dict) else None

    def frame_schema(self, frame: str) -> dict[str, Any] | None:
        schema = self.frames.get(frame)
        return schema if isinstance(schema, dict) else None

    def knows_event(self, name: str) -> bool | None:
        """Whether ``name`` is a declared event; ``None`` when no event list is exported."""
        if not self.events and not self.event_families:
            return None
        return name in self.events or any(name.startswith(p) for p in self.event_families)


def _with_defs(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    if not defs:
        return schema
    return {**schema, "$defs": {**defs, **schema.get("$defs", {})}}


def load_contract(directory: Path = SCHEMA_DIR) -> Contract:
    contract = Contract()
    if not directory.is_dir():
        return contract
    files: list[str] = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        files.append(path.name)
        defs = data.get("$defs") if isinstance(data.get("$defs"), dict) else {}
        for name, spec in (data.get("methods") or {}).items():
            if not isinstance(spec, dict):
                continue
            contract.methods[name] = {
                key: _with_defs(value, defs) if isinstance(value, dict) else value
                for key, value in spec.items()
            }
        for name, schema in (data.get("frames") or {}).items():
            if isinstance(schema, dict):
                contract.frames[name] = _with_defs(schema, defs)
        events = data.get("events")
        if isinstance(events, dict):
            contract.events.update(
                {k: _with_defs(v, defs) if isinstance(v, dict) else v for k, v in events.items()}
            )
        elif isinstance(events, list):
            contract.events.update({str(name): None for name in events})
        families = data.get("families")
        if isinstance(families, list):
            contract.event_families += tuple(str(prefix) for prefix in families)
    contract.files = tuple(files)
    return contract


def schema_errors(schema: dict[str, Any] | None, payload: Any) -> list[str]:
    """Validation errors of ``payload`` against ``schema``; none when there is no schema."""
    if schema is None:
        return []
    validator_cls = jsonschema.validators.validator_for(schema)
    validator = validator_cls(schema)
    return [
        f"{'/'.join(str(p) for p in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(
            validator.iter_errors(payload), key=lambda e: [str(p) for p in e.absolute_path]
        )
    ]


CONTRACT = load_contract()
