"""The TypeScript rendering of the contract says what the JSON Schema says."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import pytest

from agentos.gateway.contract import export, typescript
from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel
from agentos.gateway.contract.table import ContractFile, ContractTable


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


def _ts(specs: dict[str, MethodSpec], module: str = "demo") -> dict[str, str]:
    table = ContractTable(files=(ContractFile(module=module, specs=specs, pending=frozenset()),))
    return typescript.render(export.render(table))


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


def test_the_methods_file_joins_every_module_with_specs() -> None:
    files = export.render_typescript()
    modules = sorted(
        json.loads(c)["module"] for n, c in export.render().items() if not n.startswith("_")
    )
    assert set(files) == {"_frames.generated.ts", "_methods.generated.ts"} | {
        f"{module}.generated.ts" for module in modules
    }
    joined = files["_methods.generated.ts"]
    for module in modules:
        name = typescript.methods_interface(module)
        assert f"import type {{ {name} }} from './{module}.generated'\n" in joined
        assert f"\n  & {name}" in joined
    assert typescript.methods_interface("chat_unlock") == "ChatUnlockMethods"


def test_the_index_never_lists_a_module() -> None:
    # A module gaining specs regenerates ``_methods.generated.ts`` only.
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
