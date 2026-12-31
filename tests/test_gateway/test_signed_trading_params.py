"""The params a signed trading write accepts, held to who reads them and who sends them.

A signed request is shown to a person before it is signed, so a param no
handler reads is refused (``signed_requests.SIGNED_TRADING_PARAMS``). The list
must be exactly what the handlers in ``rpc_trading`` read: one param less and a
request that works today fails, one more and the sheet shows a term nobody
keeps. The web console's tests send their requests through a gateway stand-in
that holds them to the same list, from the fixture checked here.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import rpc_trading
from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
from agentos.gateway.signed_requests import (
    SIGNED_RECIPIENT_PARAMS,
    SIGNED_TRADING_PARAMS,
    SignedRequestError,
    check_unambiguous,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "signed_trading_params.json"
WALLET = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20
TOKEN = "0x" + "11" * 20

_TREE = ast.parse(Path(rpc_trading.__file__).read_text(encoding="utf-8"))
_FUNCTIONS = {
    node.name: node
    for node in _TREE.body
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
}


def _handlers() -> dict[str, str]:
    """Per RPC method, the function that handles it."""
    found = {}
    for name, node in _FUNCTIONS.items():
        for mark in node.decorator_list:
            if isinstance(mark, ast.Call) and ast.unparse(mark.func) == "_d.method":
                found[ast.literal_eval(mark.args[0])] = name
    return found


def _constants(node: ast.expr, known: dict[str, set[str]]) -> set[str]:
    """The strings *node* can be; fails on one this reader cannot tell."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name) and node.id in known:
        return known[node.id]
    raise AssertionError(f"cannot tell which param {ast.unparse(node)} is")


def _reads(function: str, given: dict[str, set[str]] | None = None) -> set[str]:
    """Every param *function* reads off the request, also through the helpers it calls.

    *given*: what the caller passed for the helper's own arguments (a key's name).
    """
    node = _FUNCTIONS[function]
    args = [a.arg for a in node.args.args]
    # The request is the first argument that carries it; ``p`` is its checked form.
    request = {"p", "params"}
    known = dict(given or {})
    for arg, default in zip(reversed(args), reversed(node.args.defaults), strict=False):
        if isinstance(default, ast.Constant) and isinstance(default.value, str):
            known.setdefault(arg, {default.value})
    for loop in ast.walk(node):
        if isinstance(loop, ast.For) and ast.unparse(loop.iter) == "_DCA_UPDATE_FIELDS.items()":
            assert isinstance(loop.target, ast.Tuple)
            known[ast.unparse(loop.target.elts[0])] = set(rpc_trading._DCA_UPDATE_FIELDS)

    def is_request(value: ast.expr) -> bool:
        if isinstance(value, ast.Call) and ast.unparse(value.func) == "_params":
            value = value.args[0]
        return isinstance(value, ast.Name) and value.id in request

    found: set[str] = set()
    for part in ast.walk(node):
        if isinstance(part, ast.Subscript) and is_request(part.value):
            found |= _constants(part.slice, known)
        elif isinstance(part, ast.Compare) and any(is_request(c) for c in part.comparators):
            found |= _constants(part.left, known)
        elif isinstance(part, ast.Call):
            if isinstance(part.func, ast.Attribute) and is_request(part.func.value):
                assert part.func.attr == "get", ast.unparse(part)
                found |= _constants(part.args[0], known)
            elif any(is_request(a) for a in part.args):
                name = ast.unparse(part.func)
                if name == "isinstance":
                    continue
                assert name in _FUNCTIONS, f"{function} hands the request to {name}"
                if name == "_params":
                    continue
                names = [a.arg for a in _FUNCTIONS[name].args.args]
                passed = {
                    arg: _constants(value, known)
                    for arg, value in zip(names, part.args, strict=False)
                    if arg == "key"
                }
                found |= _reads(name, passed)
    return found


def _signed_methods() -> set[str]:
    return {
        method
        for table in DEVICE_METHOD_CLASSES.values()
        for method, kind in table.items()
        if kind == "signed" and method.startswith("trading.")
    }


def test_every_signed_trading_write_has_its_list() -> None:
    assert set(SIGNED_TRADING_PARAMS) == _signed_methods()


@pytest.mark.parametrize("method", sorted(SIGNED_TRADING_PARAMS))
def test_the_list_is_what_the_handler_reads(method: str) -> None:
    assert SIGNED_TRADING_PARAMS[method] == _reads(_handlers()[method])


def test_the_web_consoles_tests_hold_it_to_the_same_list() -> None:
    # Not equal: the list changed. Change the fixture with it.
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == {
        "params": {m: sorted(names) for m, names in sorted(SIGNED_TRADING_PARAMS.items())},
        "recipient": sorted(SIGNED_RECIPIENT_PARAMS),
    }


_SEND: dict[str, Any] = {"chainId": 8453, "wallet": WALLET, "token": TOKEN}


@pytest.mark.parametrize(
    ("method", "params", "named"),
    [
        ("trading.send", {**_SEND, "to": OTHER, "amount": "1", "from": WALLET}, "params.from"),
        ("trading.send", {**_SEND, "to": OTHER, "amount": "1", "from": None}, "params.from"),
        (
            "trading.send",
            {**_SEND, "recipients": [{"to": OTHER, "amount": "1", "memo": "x"}]},
            "params.recipients[].memo",
        ),
        # Read only without a list of recipients, so beside one it is nobody's term.
        (
            "trading.send",
            {**_SEND, "recipients": [{"to": OTHER, "amount": "1"}], "amount": "5"},
            "params.recipients or params.amount",
        ),
        (
            "trading.lp.collect",
            {"chainId": 8453, "tokenId": "7", "wallet": WALLET},
            "params.wallet",
        ),
        ("trading.dca.resume", {"mandateId": "dca_1", "capUsd": 5}, "params.capUsd"),
        (
            "trading.orders.approve",
            {"orderId": "o", "approvalDigest": "d", "slippagePct": 1},
            "params.slippagePct",
        ),
        ("trading.probe", {"chainId": 8453}, "params.chainId"),
    ],
)
def test_a_param_nobody_reads_is_refused(method: str, params: dict[str, Any], named: str) -> None:
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous(method, params)
    assert err.value.code == "trading.signed_params_ambiguous"
    assert named in err.value.message


def test_only_signed_trading_writes_are_held_to_a_list() -> None:
    # The safe direction is not signed, and other methods answer for their own params.
    check_unambiguous("trading.orders.reject", {"orderId": "o", "extra": 1})
    check_unambiguous("config.patch", {"patch": {}, "extra": 1})
