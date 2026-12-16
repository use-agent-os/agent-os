"""The TypeScript rendering of the contract says what the JSON Schema says."""

from __future__ import annotations

import enum
import json
import re
from typing import Annotated, Any, Literal

import pytest
from pydantic import ConfigDict, Field

from agentos.gateway.contract import export, typescript
from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel
from agentos.gateway.contract.table import ContractFile, ContractTable, load_table


class Inner(WireModel):
    label: str


class Kind(WireModel):
    kind: Literal["a", "b"]


class DemoParams(WireModel):
    #: Required, not nullable.
    name: str
    #: Required, nullable.
    owner: str | None
    #: Optional, nullable.
    note: str | None = None
    limit: int = 50
    taskId: str | None = None  # noqa: N815 - wire name
    task_id: str | None = None
    mode: Literal["fast", "slow"] | None = None
    tags: list[str] | None = None
    pairs: list[int | str] = []
    extra: dict[str, Any] | None = None
    flags: dict[str, bool] = {}
    anything: Any = None
    inner: Inner | None = None
    inners: list[Inner] = []


class DemoResult(WireModel):
    """What a demo answers.

    Second paragraph, with a */ in it.
    """

    ok: bool
    count: float
    kinds: list[Kind]


def _table(specs: dict[str, MethodSpec], module: str = "demo") -> ContractTable:
    return ContractTable(files=(ContractFile(module=module, specs=specs, pending=frozenset()),))


def _ts(specs: dict[str, MethodSpec], module: str = "demo") -> dict[str, str]:
    return export.render_typescript(_table(specs, module))


def _block(text: str, name: str) -> str:
    start = text.index(f"export type {name} = ")
    return text[start : text.index("\n}\n", start) + 3]


@pytest.fixture(scope="module")
def demo() -> str:
    specs = {
        "demo.run": MethodSpec(params=DemoParams, result=DemoResult, since="9.9.0"),
        "demo.list": MethodSpec(params=NoParams, result=list[Inner]),
        "demo-free": MethodSpec(params=NoParams, result=Any),
        "demo.maybe": MethodSpec(params=NoParams, result=Inner | None),
    }
    return _ts(specs)["demo.generated.ts"]


def test_every_kind_of_field_keeps_its_meaning(demo: str) -> None:
    assert _block(demo, "DemoParams") == (
        "export type DemoParams = {\n"
        "  name: string\n"
        "  owner: string | null\n"
        "  note?: string | null\n"
        "  limit?: number\n"
        "  taskId?: string | null\n"
        "  task_id?: string | null\n"
        "  mode?: 'fast' | 'slow' | null\n"
        "  tags?: string[] | null\n"
        "  pairs?: (number | string)[]\n"
        "  extra?: Record<string, unknown> | null\n"
        "  flags?: Record<string, boolean>\n"
        "  anything?: unknown\n"
        "  inner?: Inner | null\n"
        "  inners?: Inner[]\n"
        "}\n"
    )
    assert _block(demo, "Inner") == "export type Inner = {\n  label: string\n}\n"
    assert "  kind: 'a' | 'b'\n" in _block(demo, "Kind")


def test_open_models_get_no_index_signature(demo: str) -> None:
    # Unknown fields are allowed on the wire (``additionalProperties: true``),
    # but an index signature would let every misspelt field through.
    assert not re.search(r"^\s*\[\w+: string\]", demo, flags=re.MULTILINE)
    assert "export type NoParams = Record<string, unknown>\n" in demo


def test_the_method_map_names_params_and_result(demo: str) -> None:
    assert demo.endswith(
        "/** The methods `contract/methods/demo.py` specifies. */\n"
        "export type DemoMethods = {\n"
        "  'demo-free': { params: NoParams; result: unknown }\n"
        "  'demo.list': { params: NoParams; result: Inner[] }\n"
        "  'demo.maybe': { params: NoParams; result: Inner | null }\n"
        "  /** Since 9.9.0. */\n"
        "  'demo.run': { params: DemoParams; result: DemoResult }\n"
        "}\n"
    )


def test_model_docstrings_become_comments_that_cannot_close_early(demo: str) -> None:
    assert (
        "/**\n * What a demo answers.\n *\n * Second paragraph, with a *\\/ in it.\n */\n"
        "export type DemoResult = {" in demo
    )


def test_the_header_says_generated_and_how_to_regenerate(demo: str) -> None:
    assert demo.startswith(
        "// Generated from src/agentos/gateway/contract/methods/demo.py: do not edit.\n"
        "// Regenerate with `uv run python scripts/protocol_schema.py write`.\n"
    )


def test_two_different_models_of_one_name_are_refused() -> None:
    other = type("Inner", (WireModel,), {"__annotations__": {"size": int}})
    specs = {
        "demo.a": MethodSpec(params=NoParams, result=Inner),
        "demo.b": MethodSpec(params=NoParams, result=other),
    }
    with pytest.raises(ValueError, match="two different models are named Inner"):
        _ts(specs)


def test_every_contract_module_gets_a_file_and_a_place_in_the_map() -> None:
    files = export.render_typescript()
    modules = [contract_file.module for contract_file in load_table().files]
    methods_dir = export.SCHEMA_DIR.parent / "methods"
    on_disk = {path.stem for path in methods_dir.glob("*.py") if path.stem != "__init__"}
    assert set(modules) == on_disk
    assert set(files) == {"_frames.generated.ts", "_methods.generated.ts"} | {
        f"{module}.generated.ts" for module in modules
    }
    joined = files["_methods.generated.ts"]
    imports = re.findall(r"^import type \{ (\w+) \} from './(\w+)\.generated'$", joined, re.M)
    assert imports == [(typescript.methods_interface(module), module) for module in modules]
    for module in modules:
        assert f"\n  & {typescript.methods_interface(module)}" in joined
    assert typescript.methods_interface("chat_unlock") == "ChatUnlockMethods"


def test_a_module_without_specs_gets_an_empty_map() -> None:
    files = _ts({}, module="later")
    assert files["later.generated.ts"].endswith(
        "/** The methods `contract/methods/later.py` specifies. */\n"
        "export type LaterMethods = Record<never, never>\n"
    )
    assert "  & LaterMethods" in files["_methods.generated.ts"]


def test_a_first_spec_changes_only_its_own_module_files() -> None:
    # Two changes that each give a different module its first spec must not
    # touch a common line: neither the aggregate nor any other module's files.
    def table(alpha: dict[str, MethodSpec], beta: dict[str, MethodSpec]) -> ContractTable:
        return ContractTable(
            files=(
                ContractFile(module="alpha", specs=alpha, pending=frozenset()),
                ContractFile(module="beta", specs=beta, pending=frozenset()),
            )
        )

    spec = {"x.do": MethodSpec(params=NoParams, result=Inner)}
    before = table({}, {})
    for after, module in ((table(spec, {}), "alpha"), (table({}, spec), "beta")):
        old = {**export.render(before), **export.render_typescript(before)}
        new = {**export.render(after), **export.render_typescript(after)}
        changed = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
        # The JSON file is new (no module had one); the TypeScript one is rewritten.
        assert changed == {f"{module}.json", f"{module}.generated.ts"}
        assert f"{module}.json" not in old


def test_the_index_never_lists_a_module() -> None:
    # Only the generated files list modules; this one is written by hand.
    index = (export.TS_DIR / "index.ts").read_text(encoding="utf-8")
    imports = [line for line in index.splitlines() if " from './" in line]
    assert imports == [
        "import type { RpcMethods } from './_methods.generated'",
        "export * from './_frames.generated'",
    ]
    for name in ("RpcMethod", "RpcParams<M", "RpcResult<M", "WithExtra<T>"):
        assert f"export type {name}" in index


def test_frames_carry_the_error_codes_and_every_handshake_spelling() -> None:
    frames = export.render_typescript()["_frames.generated.ts"]
    assert "export const PROTOCOL_VERSION = 3\n" in frames
    assert "  | 'CONTRACT_VIOLATION'\n" in frames
    for name in ("ReqFrame", "ResFrame", "ErrorShape", "EventFrame", "ConnectParams", "HelloOk"):
        assert f"export type {name} = {{" in frames
    client = _block(frames, "ClientInfo")
    # ``name`` is accepted for ``id``, and every field under both spellings.
    for spelling in ("id", "name", "displayName", "display_name", "instanceId", "instance_id"):
        assert f"  {spelling}?: string | null\n" in client
    connect = _block(frames, "ConnectParams")
    assert "  minProtocol?: number\n  min_protocol?: number\n" in connect


def test_the_json_schema_lists_every_spelling_too() -> None:
    frames = json.loads(export.render()["_frames.json"])["frames"]
    client = frames["ConnectParams"]["$defs"]["ClientInfo"]["properties"]
    assert list(client)[:4] == ["id", "name", "displayName", "display_name"]
    assert client["name"] == client["id"]


def test_rendering_is_deterministic_and_lf_only() -> None:
    first = export.render_typescript()
    assert first == export.render_typescript()
    for name, content in first.items():
        assert "\r" not in content, name
        assert content.endswith("\n") and not content.endswith("\n\n"), name


class AliasedParams(WireModel):
    session_key: str = Field(alias="sessionKey")


class AliasedResult(WireModel):
    session_key: str = Field(alias="sessionKey")


def test_result_fields_keep_one_spelling_and_stay_required() -> None:
    # Params list every name a client may send; a result lists the one the
    # handler returns, so a missing key is still caught.
    table = _table({"demo.alias": MethodSpec(params=AliasedParams, result=AliasedResult)})
    entry = json.loads(export.render(table)["demo.json"])["methods"]["demo.alias"]
    assert entry["result"]["required"] == ["sessionKey"]
    assert list(entry["result"]["properties"]) == ["sessionKey"]
    assert "required" not in entry["params"]
    assert list(entry["params"]["properties"]) == ["sessionKey", "session_key"]
    ts = export.render_typescript(table)["demo.generated.ts"]
    assert _block(ts, "AliasedResult") == "export type AliasedResult = {\n  sessionKey: string\n}\n"
    assert _block(ts, "AliasedParams") == (
        "export type AliasedParams = {\n  sessionKey?: string\n  session_key?: string\n}\n"
    )


def test_one_aliased_model_on_both_sides_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match="two different models are named AliasedParams"):
        _ts({"demo.alias": MethodSpec(params=AliasedParams, result=AliasedParams)})


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Level(enum.Enum):
    """Long enough that the union is written one member per line."""

    FIRST = "first-level-of-something"
    SECOND = "second-level-of-something"
    THIRD = "third-level-of-something"
    FOURTH = "fourth-level-of-something"


class Cat(WireModel):
    kind: Literal["cat"]
    lives: int


class Dog(WireModel):
    kind: Literal["dog"]
    good: bool


class Node(WireModel):
    """A tree node; a */ here must not end the comment."""

    value: int
    children: list[Node] = []


class Closed(WireModel):
    model_config = ConfigDict(extra="forbid")

    a: int


class Shapes(WireModel):
    point: tuple[int, str]
    many: tuple[int, ...]
    pet: Annotated[Cat | Dog, Field(discriminator="kind")]
    color: Color
    level: Level
    fixed: Literal["it's \\ é"]
    version: Literal[3]
    closed: Closed
    shut: dict[str, Any] = Field(default={}, json_schema_extra={"additionalProperties": False})
    tree: Node
    heartbeat: int = Field(alias="last-heartbeat")


@pytest.fixture(scope="module")
def shapes() -> str:
    return _ts({"demo.shapes": MethodSpec(params=NoParams, result=Shapes)})["demo.generated.ts"]


def test_tuples_unions_enums_and_odd_keys(shapes: str) -> None:
    assert _block(shapes, "Shapes") == (
        "export type Shapes = {\n"
        "  point: [number, string]\n"
        "  many: number[]\n"
        "  pet: Cat | Dog\n"
        "  color: Color\n"
        "  level: Level\n"
        "  fixed: 'it\\'s \\\\ \\u00e9'\n"
        "  version: 3\n"
        "  closed: Closed\n"
        "  shut?: Record<string, never>\n"
        "  tree: Node\n"
        "  'last-heartbeat': number\n"
        "}\n"
    )
    # The discriminated members keep their tags, so ``pet.kind`` narrows.
    assert "  kind: 'cat'\n" in _block(shapes, "Cat")
    assert "  kind: 'dog'\n" in _block(shapes, "Dog")
    assert "export type Color = 'red' | 'blue'\n" in shapes


def test_a_long_union_is_written_one_member_per_line(shapes: str) -> None:
    assert (
        "export type Level =\n"
        "  | 'first-level-of-something'\n"
        "  | 'second-level-of-something'\n"
        "  | 'third-level-of-something'\n"
        "  | 'fourth-level-of-something'\n"
    ) in shapes


def test_a_recursive_model_refers_to_itself(shapes: str) -> None:
    assert (
        "/** A tree node; a *\\/ here must not end the comment. */\n"
        "export type Node = {\n  value: number\n  children?: Node[]\n}\n"
    ) in shapes


def test_a_closed_model_is_just_its_fields(shapes: str) -> None:
    # ``additionalProperties: false`` beside properties adds nothing to the type.
    assert _block(shapes, "Closed") == "export type Closed = {\n  a: number\n}\n"


class Negated(WireModel):
    value: int = Field(json_schema_extra={"not": {"const": 0}})


class Holder(WireModel):
    inner: Negated


class Both(WireModel):
    value: Any = Field(json_schema_extra={"allOf": [{"type": "string"}, {"minLength": 1}]})


@pytest.mark.parametrize(
    ("params", "result", "where"),
    [
        (Negated, Inner, r"demo\.py demo\.bad params: unsupported schema construct not"),
        (NoParams, Holder, r"demo\.py demo\.bad result: unsupported schema construct not"),
        (NoParams, Both, r"demo\.bad result: unsupported schema construct allOf of 2"),
    ],
)
def test_a_construct_the_emitter_cannot_render_names_the_method(
    params: type[WireModel], result: Any, where: str
) -> None:
    with pytest.raises(ValueError, match=where):
        _ts({"demo.bad": MethodSpec(params=params, result=result)})


def test_a_model_cannot_take_a_name_the_generated_code_uses() -> None:
    record = type("Record", (WireModel,), {"__annotations__": {"size": int}})
    with pytest.raises(ValueError, match="a model is named Record"):
        _ts({"demo.a": MethodSpec(params=NoParams, result=record)})
    methods = type("DemoMethods", (WireModel,), {"__annotations__": {"size": int}})
    with pytest.raises(ValueError, match="a model is named DemoMethods"):
        _ts({"demo.a": MethodSpec(params=NoParams, result=methods)})
