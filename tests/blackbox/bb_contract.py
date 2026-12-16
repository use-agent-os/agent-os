"""Validate wire payloads against exported contract schemas, when the tree has them.

The gateway's contract registry exports JSON Schemas under
``src/agentos/gateway/contract/schema/``. This module reads those files as
data (it never imports ``agentos``). A tree without the directory validates
nothing, so the suite runs the same before and after the export lands.
``BB_CONTRACT_SCHEMA_DIR`` points the suite at another directory.

The layout read here is the one the registry's ``export.py`` writes:

- ``_frames.json``: ``{"protocol_version", "min_protocol_version",
  "error_codes": [...], "error_detail_codes": [...],
  "frames": {"HelloOk": {...}, "ResFrame": {...}, ...}}``, frames keyed by
  the model's class name;
- ``_events.json``: ``{"events": [every event name], "fixed": [...],
  "families": [{"prefix", "source", "members"}]}``;
- ``<module>.json``: ``{"module": "<module>", "methods": {"<method>":
  {"params": {...}, "result": {...}, "since"?: "..."}}}``.

Each schema carries its own ``$defs``. Event payloads are not exported: an
event is checked against the ``EventFrame`` envelope and, when the tree
exports event names, its name against them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = Path(
    os.environ.get("BB_CONTRACT_SCHEMA_DIR")
    or REPO_ROOT / "src" / "agentos" / "gateway" / "contract" / "schema"
)
FRAMES_FILE = "_frames.json"
EVENTS_FILE = "_events.json"

# Wire ``type`` (or role) → the frame model's exported name.
FRAME_NAMES = {
    "req": "ReqFrame",
    "res": "ResFrame",
    "event": "EventFrame",
    "ping": "PingFrame",
    "pong": "PongFrame",
    "error": "ErrorShape",
    "connect": "ConnectParams",
    "hello-ok": "HelloOk",
}


@dataclass
class Contract:
    methods: dict[str, dict[str, Any]] = field(default_factory=dict)
    frames: dict[str, dict[str, Any]] = field(default_factory=dict)
    error_codes: frozenset[str] = frozenset()
    error_detail_codes: frozenset[str] = frozenset()
    event_names: frozenset[str] = frozenset()
    files: tuple[str, ...] = ()

    @property
    def present(self) -> bool:
        return bool(self.files)

    def result_schema(self, method: str) -> dict[str, Any] | None:
        spec = self.methods.get(method) or {}
        schema = spec.get("result")
        return schema if isinstance(schema, dict) else None

    def frame_schema(self, frame: str) -> dict[str, Any] | None:
        """The schema of a frame, by wire type (``hello-ok``) or model name (``HelloOk``)."""
        schema = self.frames.get(FRAME_NAMES.get(frame, frame))
        return schema if isinstance(schema, dict) else None


def load_contract(directory: Path = SCHEMA_DIR) -> Contract:
    contract = Contract()
    if not directory.is_dir():
        return contract
    files: list[str] = []
    owner: dict[str, str] = {}
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        files.append(path.name)
        if path.name == FRAMES_FILE:
            contract.frames = {
                name: schema
                for name, schema in (data.get("frames") or {}).items()
                if isinstance(schema, dict)
            }
            contract.error_codes = frozenset(map(str, data.get("error_codes") or ()))
            contract.error_detail_codes = frozenset(map(str, data.get("error_detail_codes") or ()))
            continue
        if path.name == EVENTS_FILE:
            contract.event_names = frozenset(map(str, data.get("events") or ()))
            continue
        for name, spec in (data.get("methods") or {}).items():
            if not isinstance(spec, dict):
                continue
            if name in owner:
                raise ValueError(f"{name} is exported by both {owner[name]} and {path.name}")
            owner[name] = path.name
            contract.methods[name] = spec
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


def frame_errors(frame: Any, contract: Contract | None = None) -> list[str]:
    """Validation errors of one received frame against its exported envelope."""
    contract = contract if contract is not None else CONTRACT
    kind = frame.get("type") if isinstance(frame, dict) else None
    errors = schema_errors(contract.frame_schema(str(kind)), frame)
    if kind == "res" and isinstance(frame.get("error"), dict):
        errors += [f"error: {e}" for e in error_code_problems(frame["error"], contract)]
    if kind == "event" and contract.event_names and frame.get("event") not in contract.event_names:
        errors.append(f"event {frame.get('event')!r} is not in the exported event names")
    return errors


# The closed sets the gateway's protocol module declares (``ErrorCode``,
# ``ErrorDetailCode``). Used until the export provides them; a test checks
# these copies against the export once it does.
ERROR_CODES = frozenset(
    {
        "INVALID_REQUEST",
        "UNAUTHORIZED",
        "FORBIDDEN",
        "NOT_FOUND",
        "METHOD_NOT_FOUND",
        "UNAVAILABLE",
        "RATE_LIMITED",
        "INTERNAL_ERROR",
        "NOT_LINKED",
        "NOT_PAIRED",
        "AGENT_TIMEOUT",
        "APPROVAL_NOT_FOUND",
    }
)
ERROR_DETAIL_CODES = frozenset(
    {
        "PROTOCOL_MISMATCH",
        "AUTH_RATE_LIMITED",
        "DEVICE_REQUIRED",
        "REQUEST_START_TIMEOUT",
        "QUEUE_FULL",
        "GATEWAY_RESTARTING",
        "SLOW_CONSUMER",
        "REQUEST_CONFLICT",
        "ABORT_INCOMPLETE",
        "STARTUP_SIDECARS",
        "INVALID_FRAME",
        "INVALID_CONNECT_PARAMS",
        "PAYLOAD_TOO_LARGE",
        "METHOD_NOT_ALLOWED_OVER_HTTP",
        "POLICY_DENIED",
        "APPROVAL_REQUIRED",
        "TOOL_TIMEOUT",
        "FANOUT_LIMIT",
        "INTEGRITY_ERROR",
        "UNSUPPORTED_MEDIA_TYPE",
    }
)
# Wire codes older than the enum (``LEGACY_ERROR_CATEGORIES``), not exported.
LEGACY_WIRE_CODES = frozenset(
    {
        "QUEUE_FULL",
        "QUEUE_FULL_DIRTY",
        "GATEWAY_RESTARTING",
        "RESTART_UNSUPPORTED",
        "INVALID_PARAMS",
        "flush_unavailable",
    }
)
LEGACY_FAMILIES = ("ACP_",)


def _is_domain_code(code: str) -> bool:
    """A namespaced domain code ``<namespace>.<reason>``; the reason is lower-case."""
    parts = code.split(".")
    return (
        len(parts) >= 2
        and parts[-1].islower()
        and all(part[:1].isalpha() and part.replace("_", "a").isalnum() for part in parts)
    )


def error_code_problems(error: dict[str, Any], contract: Contract | None = None) -> list[str]:
    """Why an ``error`` object's codes fall outside the declared sets (empty: fine)."""
    contract = contract if contract is not None else CONTRACT
    codes = contract.error_codes or ERROR_CODES
    details_codes = contract.error_detail_codes or ERROR_DETAIL_CODES
    problems: list[str] = []
    code = error.get("code")
    if not isinstance(code, str) or not (
        code in codes
        or code in LEGACY_WIRE_CODES
        or code.startswith(LEGACY_FAMILIES)
        or _is_domain_code(code)
    ):
        problems.append(f"undeclared error.code {code!r}")
    details = error.get("details")
    reason = details.get("code") if isinstance(details, dict) else None
    if reason is not None and not (
        isinstance(reason, str) and (reason in details_codes or _is_domain_code(reason))
    ):
        problems.append(f"undeclared error.details.code {reason!r}")
    return problems


CONTRACT = load_contract()
