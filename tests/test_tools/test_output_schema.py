"""Pure helpers behind ``sessions_spawn(output_schema=...)``."""

from __future__ import annotations

import pytest

from agentos.tools import output_schema as os_

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "score": {"type": "integer"}},
    "required": ["title", "score"],
    "additionalProperties": False,
}


def test_validate_accepts_a_normal_schema() -> None:
    assert os_.validate_output_schema(SCHEMA) is SCHEMA


@pytest.mark.parametrize("bad", [None, [], {}, "x", 3])
def test_validate_rejects_non_objects(bad) -> None:
    with pytest.raises(os_.OutputSchemaError):
        os_.validate_output_schema(bad)


def test_validate_rejects_an_invalid_schema() -> None:
    with pytest.raises(os_.OutputSchemaError, match="not a valid JSON Schema"):
        os_.validate_output_schema({"type": "nonsense"})


def test_validate_rejects_oversized_schema() -> None:
    big = {"type": "object", "description": "x" * os_.MAX_SCHEMA_CHARS}
    with pytest.raises(os_.OutputSchemaError, match="limit"):
        os_.validate_output_schema(big)


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "https://example.invalid/schema.json"},
        {"properties": {"a": {"$ref": "file:///etc/passwd"}}},
        {"items": [{"$ref": "other.json"}]},
    ],
)
def test_validate_rejects_remote_refs(schema) -> None:
    with pytest.raises(os_.OutputSchemaError, match="local"):
        os_.validate_output_schema(schema)


def test_validate_allows_local_refs() -> None:
    schema = {"$defs": {"n": {"type": "integer"}}, "type": "array", "items": {"$ref": "#/$defs/n"}}
    assert os_.evaluate_output(os_.validate_output_schema(schema), "[1, 2]").valid


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1}', {"a": 1}),
        ("  [1, 2]\n", [1, 2]),
        ('Here you go:\n```json\n{"a": 2}\n```\nDone.', {"a": 2}),
        ('```\n{"a": 3}\n```', {"a": 3}),
        ('First {"a": 1} then the answer {"a": 4} end', {"a": 4}),
        ('```json\n{"a": 1}\n```\ntext\n```json\n{"a": 5}\n```', {"a": 5}),
    ],
)
def test_extract_json_shapes(text, expected) -> None:
    assert os_.extract_json(text) == (True, expected)


@pytest.mark.parametrize("text", ["", "   ", "no json here", "{broken"])
def test_extract_json_not_found(text) -> None:
    assert os_.extract_json(text)[0] is False


def test_evaluate_valid() -> None:
    verdict = os_.evaluate_output(SCHEMA, 'Result:\n```json\n{"title": "a", "score": 3}\n```')
    assert verdict.valid
    assert verdict.fields() == {
        "schema_valid": True,
        "structured_result": {"title": "a", "score": 3},
    }


def test_evaluate_reports_paths_and_caps_errors() -> None:
    verdict = os_.evaluate_output(SCHEMA, '{"title": 1, "score": "x", "extra": true}')
    assert not verdict.valid
    assert any(e.startswith("/title:") for e in verdict.errors)
    assert any(e.startswith("/score:") for e in verdict.errors)
    fields = verdict.fields()
    assert fields["schema_valid"] is False
    assert fields["structured_result"] is None
    assert fields["schema_errors"] == verdict.errors

    many = os_.evaluate_output(
        {"type": "array", "items": {"type": "string"}}, "[1,2,3,4,5,6,7,8,9,10]"
    )
    assert len(many.errors) == os_.MAX_ERRORS


def test_evaluate_missing_json() -> None:
    verdict = os_.evaluate_output(SCHEMA, "I could not do it.")
    assert not verdict.valid
    assert verdict.errors == ["no JSON value found in the final message"]


def test_evaluate_result_size_cap() -> None:
    import json

    big = json.dumps({"title": "x" * os_.MAX_RESULT_CHARS, "score": 1})
    verdict = os_.evaluate_output(SCHEMA, big)
    assert not verdict.valid
    assert "limit" in verdict.errors[0]


def test_task_and_retry_text() -> None:
    task = os_.with_schema_instructions("Do it.", SCHEMA)
    assert task.startswith("Do it.")
    assert '"required"' in task and "```json" in task
    retry = os_.retry_message(["/title: bad"])
    assert retry.startswith(os_.RETRY_MARKER) and "- /title: bad" in retry
