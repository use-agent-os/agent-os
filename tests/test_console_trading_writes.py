"""The web Trading page signs a write before sending it unless the gateway
takes that write on the session alone. Its two lists are held to the
gateway's own table here: a write the page thought unsigned but the gateway
signs would go out bare first (with whatever password it carries), and one
the page signs but the gateway does not would ask for a passkey for nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES

WRITES = Path(__file__).resolve().parents[1] / "frontend/src/web/features/trading/writes.ts"


def _list(name: str) -> list[str]:
    source = WRITES.read_text(encoding="utf-8")
    match = re.search(rf"export const {name} = \[(.*?)\] as const", source, re.S)
    assert match, name
    return re.findall(r"'([^']+)'", match.group(1))


def test_the_page_signs_first_exactly_what_the_gateway_holds_to_a_signature() -> None:
    writes = _list("TRADING_WRITE_METHODS")
    unsigned = set(_list("TRADING_UNSIGNED_WRITES"))
    assert writes and unsigned <= set(writes)
    table = DEVICE_METHOD_CLASSES["device_session"]
    for method in writes:
        want = "session" if method in unsigned else "signed"
        assert table[method] == want, method
