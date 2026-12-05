"""The approval text of every liquidity order, as the signing sheet reads it.

A paired device signs an approval only when it can word the order's plan
(``frontend/src/lib/sign-terms.ts``), and it refuses a plan with a field it
does not know. The canonicals here are produced by the engine and kept in
``tests/fixtures/lp_approvals``; the sheet's own tests read the same files.
A new plan field fails this test first: regenerate the fixtures
(``AGENTOS_UPDATE_LP_APPROVALS=1``) and teach the sheet the field.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from agentos.trading import binding
from agentos.trading.chains import BASE
from agentos.trading.service import TradingService
from tests.test_trading.lp_world import LIB, POS_WETH, weth_usdc_key
from tests.test_trading.test_lp_write import lp_service  # noqa: F401  (fixture)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "lp_approvals"

#: What differs from run to run: ids, clocks, and the test wallet (a fresh key
#: each run) with the plan hash that covers it. Everything else is terms.
_VOLATILE = ("orderId", "expiresAt")


def _stable(canonical: str) -> dict[str, Any]:
    doc = json.loads(canonical)
    wallet = str(doc["legs"][0]["wallet"]).lower()
    doc = json.loads(re.sub(re.escape(wallet), "<wallet>", canonical, flags=re.IGNORECASE))
    for index, leg in enumerate(doc["legs"]):
        for key in _VOLATILE:
            if leg.get(key) is not None:
                leg[key] = f"<{key}:{index}>"
        if isinstance(leg.get("plan"), dict) and "planHash" in leg["plan"]:
            leg["plan"]["planHash"] = "<planHash>"
    return doc


async def _orders(service: TradingService) -> dict[str, list[str]]:
    pool = str(LIB.v4_pool.compute_pool_id(weth_usdc_key())).lower()
    common: dict[str, Any] = {"initiator": "agent", "session_key": None, "note": None}
    add = await service.lp_add(chain=BASE, target=pool, usd=100, range_spec="pct:10", **common)
    top_up = await service.lp_add(chain=BASE, target=None, usd=50, to_position=POS_WETH, **common)
    remove = await service.lp_remove(chain=BASE, token_id=POS_WETH, pct=50, **common)
    collect = await service.lp_collect(chain=BASE, token_id=POS_WETH, **common)
    burn = await service.lp_remove(chain=BASE, token_id=POS_WETH, **common)
    return {
        "add": [add["orderId"]],
        "top_up": [top_up["orderId"]],
        "remove": [remove["orderId"]],
        "collect": [collect["orderId"]],
        "burn": [burn["orderId"]],
        "batch": [add["orderId"], remove["orderId"], collect["orderId"]],
    }


@pytest.mark.asyncio
async def test_lp_approval_canonicals_match_the_fixtures(lp_service: dict[str, Any]) -> None:  # noqa: F811
    service: TradingService = lp_service["service"]
    update = os.environ.get("AGENTOS_UPDATE_LP_APPROVALS") == "1"
    for name, ids in (await _orders(service)).items():
        rows = [service.ledger.get_order(order_id) for order_id in ids]
        canonical = binding.approval_canonical(rows)  # type: ignore[arg-type]
        path = FIXTURES / f"{name}.json"
        if update:
            path.write_text(canonical + "\n", encoding="ascii")
            continue
        kept = path.read_text(encoding="ascii").rstrip("\n")
        assert _stable(canonical) == _stable(kept), (
            f"{name}: the engine's approval text changed; regenerate the fixtures and "
            "update frontend/src/lib/sign-terms.ts"
        )
