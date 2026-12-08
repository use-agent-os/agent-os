"""Render the JSON Schema export as TypeScript for the console and the desktop.

Input is what :func:`agentos.gateway.contract.export.render` produces, so the
types cannot say anything the schema does not. Output, under
``frontend/src/lib/protocol/``:

* ``<module>.generated.ts`` per contract file, specs or not: one declaration
  per model, and ``<Module>Methods``, the map of its methods to their
  ``{ params; result }`` (empty for a file with no specs yet);
* ``_frames.generated.ts``: the frames, the handshake, the error codes;
* ``_methods.generated.ts``: ``RpcMethods``, every module's map joined, which
  is what the hand-written ``index.ts`` builds ``RpcParams`` and
  ``RpcResult`` from. It and the index change only when a contract file is
  added or removed, so two changes that each give a different module its
  first spec touch no common line.

Only the JSON Schema pydantic emits is handled: objects, arrays, tuples,
scalars, ``const``/``enum``, ``anyOf``/``oneOf``, ``$ref`` into ``$defs``.
Any other construct raises, naming the method; ``unknown`` is only for a
schema that puts no constraint on the value (``Any``). Optional means not
in ``required``: a field with a default may be absent on the wire. Unknown
fields are allowed on the wire, yet no model type gets an index signature:
``additionalProperties: true`` on a model is dropped, so a misspelt field in
an object literal and a read of a field no spec lists stay type errors (the
index exports ``WithExtra<T>`` for a caller that needs one).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

GENERATED_GLOB = "*.generated.ts"
FRAMES_TS = "_frames.generated.ts"
METHODS_TS = "_methods.generated.ts"
REGENERATE = "uv run python scripts/protocol_schema.py write"

_FRAMES_JSON = "_frames.json"
_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_REF_PREFIX = "#/$defs/"
_SCALARS = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "null": "null",
}
#: A single-line union longer than this is written one member per line.
_LINE = 100
#: Keywords that only describe or bound a value; the type ignores them.
_ANNOTATIONS = frozenset(
    {
        "title", "description", "default", "examples", "deprecated", "readOnly",
        "writeOnly", "format", "minimum", "maximum", "exclusiveMinimum",
        "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "pattern",
        "minItems", "maxItems", "uniqueItems", "minProperties", "maxProperties",
        "discriminator",
    }
)  # fmt: skip
#: Keywords the rendering reads.
_SHAPES = frozenset(
    {
        "type", "properties", "required", "additionalProperties", "items",
        "prefixItems", "anyOf", "oneOf", "allOf", "const", "enum", "$ref", "$defs",
    }
)  # fmt: skip
#: Names a model cannot take: the generated code means something else by them.
_TAKEN = frozenset(
    {
        "Array", "Record", "Partial", "Readonly", "Pick", "Omit", "any", "bigint",
        "boolean", "never", "null", "number", "object", "string", "symbol",
        "undefined", "unknown", "void",
    }
)  # fmt: skip


def render(json_files: Mapping[str, str], modules: Iterable[str]) -> dict[str, str]:
    """File name → content of every TypeScript file.

    ``json_files`` are the schema files' contents; ``modules`` every contract
    file, so one without specs (and so without a schema file) still gets its
    empty map.
    """

    files: dict[str, str] = {}
    methods: dict[str, Mapping[str, Any]] = {module: {} for module in modules}
    for name in sorted(json_files):
        document = json.loads(json_files[name])
        if name == _FRAMES_JSON:
            files[FRAMES_TS] = _frames_file(document)
        elif not name.startswith("_") and "methods" in document:
            methods[document["module"]] = document["methods"]
    for module in sorted(methods):
        files[f"{module}.generated.ts"] = _module_file(module, methods[module])
    files[METHODS_TS] = _methods_file(sorted(methods))
    return files


def methods_interface(module: str) -> str:
    """``chat_unlock`` → ``ChatUnlockMethods``."""

    return "".join(part[:1].upper() + part[1:] for part in module.split("_")) + "Methods"


def _header(source: str) -> list[str]:
    return [
        f"// Generated from {source}: do not edit.",
        f"// Regenerate with `{REGENERATE}`.",
        "",
    ]


def _module_file(module: str, methods: Mapping[str, Any]) -> str:
    declarations = _Declarations(f"contract/methods/{module}.py")
    entries: list[str] = []
    interface = methods_interface(module)
    declarations.reserve(interface)
    for method in sorted(methods):
        entry = methods[method]
        types: dict[str, str] = {}
        for side in ("params", "result"):
            try:
                types[side] = declarations.add_document(entry[side])
            except ValueError as exc:
                raise ValueError(f"contract/methods/{module}.py {method} {side}: {exc}") from None
        if "since" in entry:
            entries.append(f"  /** Since {entry['since']}. */")
        entries.append(
            f"  {_key(method)}: {{ params: {types['params']}; result: {types['result']} }}"
        )
    lines = _header(f"src/agentos/gateway/contract/methods/{module}.py")
    lines += declarations.lines()
    lines.append(f"/** The methods `contract/methods/{module}.py` specifies. */")
    if entries:
        lines += [f"export type {interface} = {{", *entries, "}"]
    else:
        lines.append(f"export type {interface} = Record<never, never>")
    return "\n".join(lines) + "\n"


def _frames_file(document: Mapping[str, Any]) -> str:
    declarations = _Declarations("agentos.gateway.protocol")
    declarations.reserve("ErrorCode")
    declarations.reserve("ErrorDetailCode")
    for frame, schema in document["frames"].items():
        try:
            declarations.add_document(schema)
        except ValueError as exc:
            raise ValueError(f"agentos.gateway.protocol {frame}: {exc}") from None
    lines = _header("agentos.gateway.protocol")
    lines += [
        "/** The protocol version this gateway speaks, and the oldest it accepts. */",
        f"export const PROTOCOL_VERSION = {int(document['protocol_version'])}",
        f"export const MIN_PROTOCOL_VERSION = {int(document['min_protocol_version'])}",
        "",
        "/** `ErrorShape.code`. */",
        *_alias("ErrorCode", [_literal(code) for code in document["error_codes"]]),
        "",
        "/** `ErrorShape.details.code`, when the gateway says more than `code`. */",
        *_alias("ErrorDetailCode", [_literal(code) for code in document["error_detail_codes"]]),
        "",
    ]
    lines += declarations.lines()
    return "\n".join(lines).rstrip("\n") + "\n"


def _methods_file(modules: Iterable[str]) -> str:
    names = [(module, methods_interface(module)) for module in modules]
    lines = _header("src/agentos/gateway/contract/methods/")
    lines += [f"import type {{ {name} }} from './{module}.generated'" for module, name in names]
    if names:
        lines.append("")
    lines.append("/** Every method that has a spec → its `{ params; result }`. */")
    if names:
        lines.append("export type RpcMethods =")
        lines += [f"  & {name}" for _, name in names]
    else:
        lines.append("export type RpcMethods = Record<never, never>")
    return "\n".join(lines) + "\n"


class _Declarations:
    """The named types of one file, in first-seen order."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._schemas: dict[str, Any] = {}
        self._reserved: set[str] = set()

    def reserve(self, name: str) -> None:
        if name in self._schemas:
            raise ValueError(
                f"{self._source}: a model is named {name}, which the generated code uses"
            )
        self._reserved.add(name)

    def add_document(self, schema: Mapping[str, Any]) -> str:
        """Declare a top-level schema's models; returns the type that names it."""

        body = {key: value for key, value in schema.items() if key != "$defs"}
        named = body.get("type") == "object" and isinstance(body.get("title"), str)
        if named:
            self._declare(body["title"], body)
        definitions = schema.get("$defs", {})
        for name in sorted(definitions):
            self._declare(name, definitions[name])
        return _identifier(body["title"]) if named else _type(body, "")

    def _declare(self, name: str, schema: Any) -> None:
        known = self._schemas.get(name)
        if known is None:
            _identifier(name)
            if name in self._reserved or name in _TAKEN:
                raise ValueError(
                    f"{self._source}: a model is named {name}, which the generated code uses"
                )
            _type(schema, "")  # Fails now, while the method is known, on what cannot render.
            self._schemas[name] = schema
        elif known != schema:
            raise ValueError(
                f"{self._source}: two different models are named {name}; rename one"
                " (a model with aliases differs as params and as a result: use one for each)"
            )

    def lines(self) -> list[str]:
        out: list[str] = []
        for name, schema in self._schemas.items():
            out += _doc(schema.get("description"), "")
            properties = schema.get("properties")
            if schema.get("type") == "object" and properties:
                out.append(f"export type {name} = {{")
                out += _members(schema, "  ")
                out.append("}")
            else:
                out += _alias(name, _union_members(schema, ""))
            out.append("")
        return out


def _alias(name: str, members: list[str]) -> list[str]:
    line = f"export type {name} = {' | '.join(members)}"
    if len(members) < 2 or len(line) <= _LINE:
        return [line]
    return [f"export type {name} =", *(f"  | {member}" for member in members)]


def _members(schema: Mapping[str, Any], indent: str) -> list[str]:
    required = set(schema.get("required", ()))
    out: list[str] = []
    for name, field in schema["properties"].items():
        out += _doc(field.get("description") if isinstance(field, dict) else None, indent)
        optional = "" if name in required else "?"
        out.append(f"{indent}{_key(name)}{optional}: {_type(field, indent)}")
    return out


def _type(schema: Any, indent: str) -> str:
    members = _union_members(schema, indent)
    return " | ".join(members)


def _union_members(schema: Any, indent: str) -> list[str]:
    """The members of the union a schema stands for (``["unknown"]`` absorbs the rest)."""

    if schema is True or not isinstance(schema, dict):
        return ["unknown"]
    unsupported = sorted(set(schema) - _SHAPES - _ANNOTATIONS)
    if unsupported:
        raise ValueError(f"unsupported schema construct {', '.join(unsupported)}")
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith(_REF_PREFIX):
            raise ValueError(f"unsupported $ref {ref!r}")
        return [_identifier(ref.removeprefix(_REF_PREFIX))]
    if "const" in schema:
        return [_literal(schema["const"])]
    if "enum" in schema:
        return _unique(_literal(value) for value in schema["enum"])
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema:
            members = _unique(m for part in schema[keyword] for m in _union_members(part, indent))
            return ["unknown"] if "unknown" in members else members
    if "allOf" in schema:
        if len(schema["allOf"]) != 1:
            raise ValueError(f"unsupported schema construct allOf of {len(schema['allOf'])}")
        return _union_members(schema["allOf"][0], indent)
    kind = schema.get("type")
    if isinstance(kind, list):
        return _unique(m for one in kind for m in _union_members({**schema, "type": one}, indent))
    if kind in _SCALARS:
        return [_SCALARS[kind]]
    if kind == "array":
        return [_array(schema, indent)]
    if kind == "object":
        return [_object(schema, indent)]
    if kind is None and not set(schema) & _SHAPES:
        return ["unknown"]  # Free-form: nothing but annotations.
    raise ValueError(f"unsupported schema construct type {kind!r}")


def _array(schema: Mapping[str, Any], indent: str) -> str:
    if "prefixItems" in schema:
        if "items" in schema:
            raise ValueError("unsupported schema construct prefixItems with items")
        items = [_type(item, indent) for item in schema["prefixItems"]]
        return f"[{', '.join(items)}]"
    members = _union_members(schema.get("items", True), indent)
    element = " | ".join(members)
    return f"({element})[]" if len(members) > 1 else f"{element}[]"


def _object(schema: Mapping[str, Any], indent: str) -> str:
    if schema.get("properties"):
        inner = indent + "  "
        return "{\n" + "\n".join(_members(schema, inner)) + f"\n{indent}}}"
    extra = schema.get("additionalProperties", True)
    if extra is False:
        return "Record<string, never>"
    return f"Record<string, {_type(extra, indent)}>"


def _unique(members: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(members))


def _identifier(name: str) -> str:
    if not _IDENTIFIER.match(name):
        raise ValueError(f"{name!r} cannot name a TypeScript type")
    return name


def _key(name: str) -> str:
    return name if _IDENTIFIER.match(name) else _literal(name)


def _literal(value: Any) -> str:
    if isinstance(value, str):
        return "'" + json.dumps(value, ensure_ascii=True)[1:-1].replace("'", "\\'") + "'"
    return json.dumps(value)


def _doc(text: Any, indent: str) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return []
    lines = [line.rstrip() for line in text.strip().replace("*/", "*\\/").splitlines()]
    if len(lines) == 1:
        return [f"{indent}/** {lines[0]} */"]
    return [f"{indent}/**", *(f"{indent} * {line}".rstrip() for line in lines), f"{indent} */"]
