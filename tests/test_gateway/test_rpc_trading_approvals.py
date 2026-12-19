"""``trading.approvals.list``: everything the owner has to decide, in one list.

Runs through the real dispatcher and service. The last tests hold the list to
the approve methods the gateway registers and to the web console's own
table, so a kind that can be approved cannot be missing from either.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.trading.service import APPROVAL_KINDS, TradingService
from tests.test_gateway.test_rpc_trading import _agent_ctx, call, ctx, stack  # noqa: F401
from tests.test_gateway.test_rpc_trading_lp_write import _lp_ready
from tests.test_trading.lp_world import POS_WETH

CHAT = "agent:main:webchat:t1"
WEB_WRITES = Path(__file__).resolve().parents[2] / "frontend/src/web/features/trading/writes.ts"

PROPOSALS: dict[str, tuple[str, dict[str, Any]]] = {
    "dca": (
        "trading.dca.create",
        {"token": "WETH", "usdPerRun": 50, "capUsd": 500, "everySeconds": 86400},
    ),
    "trigger": (
        "trading.trigger.create",
        {"kind": "sell", "token": "WETH", "direction": "below", "price": "1000", "amountPct": 50},
    ),
    "bracket": (
        "trading.bracket.create",
        {"token": "WETH", "takeProfit": "3000", "stopLoss": "1000", "amountPct": 100},
    ),
}


async def _waiting(ctx: RpcContext) -> list[dict[str, Any]]:  # noqa: F811
    res = await call("trading.approvals.list", {}, ctx)
    assert res.ok, res.error
    assert res.payload["count"] == len(res.payload["approvals"])
    return list(res.payload["approvals"])


async def test_every_kind_an_agent_can_propose_is_listed_until_it_is_decided(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
) -> None:
    await _lp_ready(ctx, stack)
    agent = _agent_ctx(stack, CHAT)
    assert await _waiting(ctx) == []

    swap = await call(
        "trading.swap",
        {"chainId": 8453, "tokenIn": "USDC", "tokenOut": "WETH", "amountIn": "250"},
        agent,
    )
    assert swap.ok, swap.error
    liquidity = await call(
        "trading.lp.collect", {"chainId": 8453, "tokenId": f"#{POS_WETH}"}, agent
    )
    assert liquidity.ok, liquidity.error
    for method, params in PROPOSALS.values():
        res = await call(method, {"chainId": 8453, **params}, agent)
        assert res.ok, (method, res.error)

    found = await _waiting(ctx)
    assert sorted(a["kind"] for a in found) == ["bracket", "dca", "order", "order", "trigger"]
    assert {a["item"]["kind"] for a in found if a["kind"] == "order"} == {"swap", "lp_collect"}
    for entry in found:
        assert entry["sessionKey"] == CHAT
        assert entry["digest"] == entry["item"]["approval"]["digest"]
        assert entry["legs"] == 1
        assert entry["expiresAt"] > entry["createdAt"] > 1_000_000_000_000
    assert [a["createdAt"] for a in found] == sorted(a["createdAt"] for a in found)

    # The id and the digest it lists are what the kind's own methods take.
    ids = {"order": "orderId", "dca": "mandateId", "trigger": "triggerId", "bracket": "bracketId"}
    for entry in found:
        family = APPROVAL_KINDS[entry["kind"]]
        params = {ids[entry["kind"]]: entry["id"]}
        if entry["kind"] == "order":
            res = await call(f"{family}.reject", params, ctx)
        else:
            res = await call(
                f"{family}.approve", {**params, "approvalDigest": entry["digest"]}, ctx
            )
        assert res.ok, (entry["kind"], res.error)
    # Running automations are not waiting ones.
    assert await _waiting(ctx) == []


async def test_a_multisend_is_one_decision(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
) -> None:
    await _lp_ready(ctx, stack)
    res = await call(
        "trading.send",
        {
            "chainId": 8453,
            "token": "USDC",
            "recipients": [
                {"to": "0x" + "ab" * 20, "amount": "10"},
                {"to": "0x" + "cd" * 20, "amount": "20"},
            ],
        },
        _agent_ctx(stack, CHAT),
    )
    assert res.ok, res.error
    [entry] = await _waiting(ctx)
    assert entry["legs"] == 2
    assert entry["digest"] is None
    assert entry["item"]["approval"]["total"] == "30"


def test_every_approve_method_has_a_kind_in_the_list() -> None:
    approves = {
        m for m in get_dispatcher().methods() if re.fullmatch(r"(trading|wallet)\..*\.approve", m)
    }
    assert approves == {f"{family}.approve" for family in APPROVAL_KINDS.values()}


@pytest.mark.parametrize("kind", sorted(APPROVAL_KINDS))
def test_every_kind_has_a_reader(kind: str) -> None:
    assert callable(getattr(TradingService, f"_waiting_{kind}", None))


def test_the_web_console_decides_every_kind() -> None:
    source = WEB_WRITES.read_text(encoding="utf-8")
    match = re.search(r"export const DECISIONS = \{(.*?)\n\} as const", source, re.S)
    assert match
    table = dict(
        re.findall(r"^  (\w+): \{.*?approve: '([^']+)\.approve'", match.group(1), re.S | re.M)
    )
    assert table == APPROVAL_KINDS
