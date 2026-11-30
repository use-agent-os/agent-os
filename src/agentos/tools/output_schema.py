"""Structured sub-agent results: ``sessions_spawn(output_schema=...)``.

Pure helpers shared by the spawn tools (schema check, task instructions) and
the completion path (JSON extraction, validation, the retry message). Nothing
here touches a session or the network.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

#: Longest serialized ``output_schema`` a spawn accepts.
MAX_SCHEMA_CHARS = 8_000
#: Longest serialized parsed result; a bigger one is invalid, not truncated.
MAX_RESULT_CHARS = 12_000
#: Validation errors reported, and the length of each.
MAX_ERRORS = 8
_ERROR_CHARS = 300

#: Opens the automatic follow-up turn; also how a restart recognises that the
#: one retry was already sent.
RETRY_MARKER = "[OUTPUT_SCHEMA_RETRY]"

#: ``origin`` key the schema is stored under on the child session.
ORIGIN_KEY = "output_schema"


class OutputSchemaError(ValueError):
    """The ``output_schema`` argument cannot be used."""


def validate_output_schema(schema: Any) -> dict[str, Any]:
    """The schema itself, after checking it is a usable, bounded JSON Schema.

    Remote ``$ref`` targets are refused: validation must stay offline.
    """
    if not isinstance(schema, dict) or not schema:
        raise OutputSchemaError("output_schema must be a non-empty JSON Schema object")
    try:
        encoded = json.dumps(schema, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise OutputSchemaError(f"output_schema is not JSON serializable: {exc}") from exc
    if len(encoded) > MAX_SCHEMA_CHARS:
        raise OutputSchemaError(
            f"output_schema is {len(encoded):,} characters; the limit is {MAX_SCHEMA_CHARS:,}"
        )
    if _has_remote_ref(schema):
        raise OutputSchemaError("output_schema may only use local '#...' $ref targets")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise OutputSchemaError(f"output_schema is not a valid JSON Schema: {exc.message}") from exc
    return schema


def _has_remote_ref(node: Any) -> bool:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef") and isinstance(value, str):
                if not value.startswith("#"):
                    return True
            elif _has_remote_ref(value):
                return True
    elif isinstance(node, list):
        return any(_has_remote_ref(item) for item in node)
    return False


def schema_instructions(schema: dict[str, Any]) -> str:
    """The paragraph appended to the child's task."""
    pretty = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
    return (
        "OUTPUT FORMAT: when the work is done, finish with a single JSON value that "
        "validates against this JSON Schema. Put it in your final message, alone or in one "
        "```json fenced block, with nothing after it. Keep it under "
        f"{MAX_RESULT_CHARS:,} characters.\n"
        f"```json\n{pretty}\n```"
    )


def with_schema_instructions(task: str, schema: dict[str, Any]) -> str:
    return f"{task}\n\n{schema_instructions(schema)}"


def extract_json(text: str) -> tuple[bool, Any]:
    """``(found, value)``: the JSON value a final message carries.

    Tried in order: the whole text, the last fenced block, then the last
    object or array found in the prose.
    """
    stripped = text.strip()
    if not stripped:
        return False, None
    found, value = _loads(stripped)
    if found:
        return True, value
    for block in reversed(_fenced_blocks(stripped)):
        found, value = _loads(block)
        if found:
            return True, value
    return _last_embedded(stripped)


def _loads(text: str) -> tuple[bool, Any]:
    try:
        return True, json.loads(text)
    except ValueError:
        return False, None


def _fenced_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    parts = text.split("```")
    # Odd-indexed parts sit between a pair of fences.
    for body in parts[1::2]:
        first, _, rest = body.partition("\n")
        label = first.strip().lower()
        blocks.append((rest if label in ("", "json", "jsonc") or label.isalnum() else body).strip())
    return blocks


def _last_embedded(text: str) -> tuple[bool, Any]:
    decoder = json.JSONDecoder()
    best: Any = None
    found = False
    index = 0
    while index < len(text):
        if text[index] not in "{[":
            index += 1
            continue
        try:
            value, end = decoder.raw_decode(text, index)
        except ValueError:
            index += 1
            continue
        best, found = value, True
        index = end
    return found, best


@dataclass(frozen=True)
class OutputEvaluation:
    """The outcome of checking a child's answer against its schema."""

    valid: bool
    result: Any = None
    errors: list[str] = field(default_factory=list)

    def fields(self) -> dict[str, Any]:
        """The keys a completion payload / session row carries."""
        out: dict[str, Any] = {
            "schema_valid": self.valid,
            "structured_result": self.result if self.valid else None,
        }
        if self.errors:
            out["schema_errors"] = list(self.errors)
        return out


def evaluate_output(schema: dict[str, Any], text: str) -> OutputEvaluation:
    """Extract the JSON in ``text`` and validate it against ``schema``."""
    found, value = extract_json(text)
    if not found:
        return OutputEvaluation(False, None, ["no JSON value found in the final message"])
    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):  # pragma: no cover - json.loads output always encodes
        return OutputEvaluation(False, None, ["result is not JSON serializable"])
    if len(encoded) > MAX_RESULT_CHARS:
        return OutputEvaluation(
            False,
            None,
            [f"result is {len(encoded):,} characters; the limit is {MAX_RESULT_CHARS:,}"],
        )
    validator = Draft202012Validator(schema)
    errors: list[str] = []
    for error in sorted(validator.iter_errors(value), key=lambda e: list(map(str, e.path))):
        where = "/" + "/".join(str(p) for p in error.path) if error.path else "(root)"
        message = f"{where}: {error.message}"
        errors.append(message[:_ERROR_CHARS])
        if len(errors) >= MAX_ERRORS:
            break
    if errors:
        return OutputEvaluation(False, None, errors)
    return OutputEvaluation(True, value, [])


def failed_run_evaluation(status: str) -> OutputEvaluation:
    return OutputEvaluation(False, None, [f"the child did not finish successfully ({status})"])


def retry_message(errors: list[str]) -> str:
    listed = "\n".join(f"- {error}" for error in errors)
    return (
        f"{RETRY_MARKER} Your last answer did not match the required JSON Schema:\n"
        f"{listed}\n\n"
        "Reply again with only the corrected JSON value (alone or in one ```json block). "
        "Do not redo the work."
    )
