"""The RPC contract check on dispatch (``agentos.gateway.contract``).

The registry here is a fresh one with a contract joined by hand, so each
test controls the handler, the spec and ``AGENTOS_RPC_CONTRACT``.
"""

from __future__ import annotations

from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.gateway.contract import (
    ContractDriftError,
    ContractFile,
    ContractTable,
    MethodSpec,
    WireModel,
    enforce,
    validate_table,
)
from agentos.gateway.contract.enforce import ContractMode, contract_mode
from agentos.gateway.rpc import RpcContext, RpcRegistry
from agentos.gateway.rpc import get_dispatcher as get_full_dispatcher


class _Params(WireModel):
    name: str


class _Result(WireModel):
    count: int


_SPEC = MethodSpec(params=_Params, result=_Result)


def _registry(handler: Any) -> RpcRegistry:
    registry = RpcRegistry()
    registry.register("demo.call", handler)
    registry.join_contract({"demo.call": _SPEC})
    return registry


async def _call(registry: RpcRegistry, params: Any) -> Any:
    return await registry.dispatch("r1", "demo.call", params, RpcContext(conn_id="c1"))


@pytest.mark.parametrize(
    ("raw", "mode"),
    [
        (None, ContractMode.OFF),
        ("", ContractMode.OFF),
        ("bogus", ContractMode.OFF),
        ("off", ContractMode.OFF),
        ("observe", ContractMode.OBSERVE),
        (" Strict ", ContractMode.STRICT),
    ],
)
def test_mode_comes_from_the_env(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, mode: ContractMode
) -> None:
    if raw is None:
        monkeypatch.delenv("AGENTOS_RPC_CONTRACT", raising=False)
    else:
        monkeypatch.setenv("AGENTOS_RPC_CONTRACT", raw)
    assert contract_mode() is mode


class _CountingMode:
    """Stands in for :class:`ContractMode` and counts the values it is asked to parse."""

    OFF = ContractMode.OFF

    def __init__(self) -> None:
        self.parsed: list[str] = []

    def __call__(self, raw: str) -> ContractMode:
        self.parsed.append(raw)
        return ContractMode(raw)


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [(None, []), ("", []), ("  ", [""]), ("bogus", ["bogus"])],
    ids=["unset", "empty", "whitespace", "invalid"],
)
def test_an_unset_mode_is_off_without_parsing(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, parsed: list[str]
) -> None:
    # Read on every call and every event frame: unset or empty is off without
    # the enum (and the ValueError an unknown value costs).
    if raw is None:
        monkeypatch.delenv("AGENTOS_RPC_CONTRACT", raising=False)
    else:
        monkeypatch.setenv("AGENTOS_RPC_CONTRACT", raw)
    counting = _CountingMode()
    monkeypatch.setattr(enforce, "ContractMode", counting)
    assert contract_mode() is ContractMode.OFF
    assert counting.parsed == parsed


@pytest.mark.parametrize("mode", [None, "off"])
async def test_off_checks_nothing(monkeypatch: pytest.MonkeyPatch, mode: str | None) -> None:
    if mode is None:
        monkeypatch.delenv("AGENTOS_RPC_CONTRACT", raising=False)
    else:
        monkeypatch.setenv("AGENTOS_RPC_CONTRACT", mode)
    result = {"count": "not a number"}

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return result

    res = await _call(_registry(handler), {"name": 7})
    assert res.ok is True
    assert res.payload is result


async def test_handler_gets_the_raw_params_and_its_result_is_sent_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")
    params = {"name": "x", "unknown_field": {"nested": True}}
    # Key order, extra fields and a value pydantic would coerce all survive.
    result = {"zeta": None, "count": 3, "alpha": [1, 2]}
    seen: list[Any] = []

    async def handler(p: Any, ctx: RpcContext) -> Any:
        seen.append(p)
        return result

    res = await _call(_registry(handler), params)
    assert res.ok is True
    assert seen == [params] and seen[0] is params
    assert res.payload is result
    assert list(res.payload) == ["zeta", "count", "alpha"]


async def test_strict_fails_a_result_that_breaks_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return {"count": "many", "secret": "hunter2"}

    res = await _call(_registry(handler), {"name": "x"})
    assert res.ok is False
    assert res.error.code == "INTERNAL_ERROR"
    assert res.error.details["code"] == "CONTRACT_VIOLATION"
    assert res.error.details["method"] == "demo.call"
    assert [e["loc"] for e in res.error.details["errors"]] == ["result.count"]
    assert "demo.call" in res.error.message and "result.count" in res.error.message
    assert "many" not in str(res.error) and "hunter2" not in str(res.error)


async def test_strict_fails_params_the_handler_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return {"count": 1}

    res = await _call(_registry(handler), {"name": 42})
    assert res.ok is False
    assert res.error.details["code"] == "CONTRACT_VIOLATION"
    assert [e["loc"] for e in res.error.details["errors"]] == ["params.name"]


async def test_a_params_mismatch_never_replaces_the_handlers_own_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        raise ValueError("params.name is required")

    res = await _call(_registry(handler), {})
    assert res.ok is False
    assert res.error.code == "INVALID_REQUEST"
    assert res.error.message == "params.name is required"


async def test_params_are_checked_as_the_handler_received_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A handler that mutates its params is judged on what the client sent."""
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        params["name"] = 5
        return {"count": 1}

    res = await _call(_registry(handler), {"name": "x"})
    assert res.ok is True


async def test_none_params_are_checked_as_an_empty_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return {"count": 1}

    res = await _call(_registry(handler), None)
    assert [e["loc"] for e in res.error.details["errors"]] == ["params.name"]


async def test_observe_logs_locations_and_answers_as_usual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "observe")
    result = {"count": "secret-result-value"}

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return result

    with capture_logs() as logs:
        res = await _call(_registry(handler), {"name": ["secret-param-value"]})
    assert res.ok is True and res.payload is result
    mismatches = [entry for entry in logs if entry["event"] == "rpc.contract_mismatch"]
    assert len(mismatches) == 1
    assert mismatches[0]["method"] == "demo.call"
    assert mismatches[0]["errors"] == ["params.name:string_type", "result.count:int_parsing"]
    assert "secret" not in repr(mismatches)


async def test_a_method_without_a_spec_is_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        return "anything"

    registry = RpcRegistry()
    registry.register("demo.unspecced", handler)
    res = await registry.dispatch("r1", "demo.unspecced", 5, RpcContext(conn_id="c1"))
    assert res.ok is True and res.payload == "anything"


class _Opaque:
    """A type pydantic cannot build a validator for."""


class _ExplodingSpec(MethodSpec):
    """A spec whose validators raise as soon as anything reads them."""

    @property
    def params_adapter(self) -> Any:  # type: ignore[override]
        raise RuntimeError("params validator")

    @property
    def result_adapter(self) -> Any:  # type: ignore[override]
        raise RuntimeError("result validator")


_BROKEN_SPECS = {
    "unbuildable result": MethodSpec(params=_Params, result=_Opaque),
    "raising validators": _ExplodingSpec(params=_Params, result=_Result),
}


def _broken_registry(spec: MethodSpec, result: Any) -> RpcRegistry:
    async def handler(params: Any, ctx: RpcContext) -> Any:
        return result

    registry = RpcRegistry()
    registry.register("demo.call", handler)
    registry.join_contract({"demo.call": spec})
    return registry


@pytest.mark.parametrize("mode", [None, "off"])
@pytest.mark.parametrize("which", sorted(_BROKEN_SPECS))
async def test_off_never_touches_a_broken_spec(
    monkeypatch: pytest.MonkeyPatch, mode: str | None, which: str
) -> None:
    if mode is None:
        monkeypatch.delenv("AGENTOS_RPC_CONTRACT", raising=False)
    else:
        monkeypatch.setenv("AGENTOS_RPC_CONTRACT", mode)
    result = {"count": 1}
    res = await _call(_broken_registry(_BROKEN_SPECS[which], result), {"name": "x"})
    assert res.ok is True and res.payload is result


@pytest.mark.parametrize("which", sorted(_BROKEN_SPECS))
async def test_observe_answers_as_usual_when_a_spec_cannot_be_checked(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "observe")
    result = {"count": 1}
    with capture_logs() as logs:
        res = await _call(_broken_registry(_BROKEN_SPECS[which], result), {"name": "x"})
    assert res.ok is True and res.payload is result
    mismatches = [entry for entry in logs if entry["event"] == "rpc.contract_mismatch"]
    assert len(mismatches) == 1
    assert "result:contract_error" in mismatches[0]["errors"]


@pytest.mark.parametrize("which", sorted(_BROKEN_SPECS))
async def test_strict_answers_a_spec_that_cannot_be_checked_with_a_contract_error(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")
    res = await _call(_broken_registry(_BROKEN_SPECS[which], {"count": 1}), {"name": "x"})
    assert res.ok is False
    assert res.error.code == "INTERNAL_ERROR"
    assert res.error.details["code"] == "CONTRACT_VIOLATION"
    assert "result" in [e["loc"] for e in res.error.details["errors"]]
    assert {e["type"] for e in res.error.details["errors"]} == {"contract_error"}
    assert "cannot be checked" in res.error.message
    # The exception's type, never its text (which may quote a value).
    assert "validator" not in str(res.error)


async def test_a_broken_spec_never_replaces_the_handlers_own_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")

    async def handler(params: Any, ctx: RpcContext) -> Any:
        raise ValueError("params.name is required")

    registry = RpcRegistry()
    registry.register("demo.call", handler)
    registry.join_contract({"demo.call": _ExplodingSpec(params=_Params, result=_Result)})
    res = await _call(registry, {})
    assert res.error.code == "INVALID_REQUEST"
    assert res.error.message == "params.name is required"


def _table(specs: dict[str, MethodSpec], pending: frozenset[str] = frozenset()) -> ContractTable:
    owner = dict.fromkeys([*specs, *pending], "demo")
    return ContractTable(
        files=(ContractFile(module="demo", specs=specs, pending=pending),),
        specs=specs,
        owner=owner,
    )


def test_a_spec_for_an_unregistered_method_fails_the_lock() -> None:
    with pytest.raises(ContractDriftError, match=r"demo\.gone \(contract/methods/demo\.py\)"):
        validate_table(_table({"demo.gone": _SPEC}), ["demo.call"])


def test_a_pending_name_that_is_not_registered_fails_the_lock() -> None:
    with pytest.raises(ContractDriftError, match=r"demo\.gone"):
        validate_table(_table({}, frozenset({"demo.gone"})), ["demo.call"])


def test_a_method_in_both_specs_and_pending_fails_to_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    from agentos.gateway.contract import load_table

    module = types.ModuleType("agentos.gateway.contract.methods.zz_demo")
    module.SPECS = {"demo.call": _SPEC}  # type: ignore[attr-defined]
    module.PENDING = frozenset({"demo.call"})  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(
        "agentos.gateway.contract.table.pkgutil.iter_modules",
        lambda path: [types.SimpleNamespace(name="zz_demo")],
    )
    with pytest.raises(ContractDriftError, match="both SPECS and PENDING"):
        load_table()


def test_the_process_registry_is_joined_to_the_contract() -> None:
    registry = get_full_dispatcher()
    assert "models.list" in registry._contract
    assert set(registry._contract) <= set(registry.methods())
