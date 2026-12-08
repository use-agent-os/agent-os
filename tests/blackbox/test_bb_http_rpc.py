"""``POST /api/v1/rpc`` against the same gateway's WebSocket (``docs/http-api.md``)."""

from __future__ import annotations

from typing import Any

import pytest
from bb_client import connect, http_client, http_rpc
from bb_gateway import TOKEN, Gateway
from bb_methods import READS

# Reads on the HTTP allowlist whose answers do not depend on the transport.
# Every one is also on the black-box read allowlist (bb_methods.READS).
PARITY_METHODS = (
    "health",
    "status",
    "config.get",
    "sessions.list",
    "models.list",
    "agents.list",
    "projects.list",
    "skills.list",
    "cron.list",
    "channels.status",
    "usage.status",
    "approval.list",
    "router.hold.get",
    "commands.list_for_surface",
    "onboarding.status",
    "activity.inbox",
)

# Top-level clock fields that legitimately differ between two calls a moment
# apart, per method. Nothing else is blanked: any other difference fails.
VOLATILE: dict[str, frozenset[str]] = {
    "health": frozenset({"uptime_ms"}),
    "status": frozenset({"uptime_ms"}),
    "sessions.list": frozenset({"ts"}),
    "projects.list": frozenset({"ts"}),
    "activity.inbox": frozenset({"now"}),
}

# docs/http-api.md, "RPC over HTTP": the status of an error, by category.
ERROR_STATUS = {
    "INVALID_REQUEST": 400,
    "UNAUTHORIZED": 403,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "METHOD_NOT_FOUND": 404,
    "RATE_LIMITED": 429,
    "UNAVAILABLE": 503,
    "INTERNAL_ERROR": 500,
}


def normalise(method: str, payload: Any) -> Any:
    """Blank the method's named clock fields when they hold a number, keep the rest."""
    names = VOLATILE.get(method, frozenset())
    if not isinstance(payload, dict):
        return payload
    return {
        key: "<volatile>" if key in names and isinstance(value, int | float) else value
        for key, value in payload.items()
    }


def test_parity_methods_are_checked_reads() -> None:
    assert set(PARITY_METHODS) <= READS.keys()
    assert VOLATILE.keys() <= set(PARITY_METHODS)


def test_normalise_blanks_only_named_numeric_fields() -> None:
    raw = {"ts": 5, "count": 2, "items": [{"ts": 1}], "now": 3}
    assert normalise("sessions.list", raw) == {
        "ts": "<volatile>",
        "count": 2,
        "items": [{"ts": 1}],
        "now": 3,
    }
    assert normalise("sessions.list", {"ts": {"nested": 1}}) == {"ts": {"nested": 1}}
    assert normalise("config.get", raw) == raw


@pytest.mark.parametrize("method", PARITY_METHODS)
async def test_http_and_websocket_answer_the_same(live_gateway: Gateway, method: str) -> None:
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        ws_res = await client.request(method, {})
    finally:
        await client.close()
    async with http_client(live_gateway.http_url, TOKEN) as http:
        status, body = await http_rpc(http, method, {}, req_id="parity-1")

    assert body["id"] == "parity-1"
    assert body["ok"] is ws_res["ok"], (body, ws_res)
    if ws_res["ok"]:
        assert status == 200
        assert normalise(method, body["payload"]) == normalise(method, ws_res["payload"])
    else:
        assert body["error"] == ws_res["error"]
        code = ws_res["error"]["code"]
        expected = ERROR_STATUS.get(code)
        assert expected is not None, (
            f"{method} answered {code!r}, which has no documented HTTP status here; "
            "add it to ERROR_STATUS from docs/http-api.md or drop the method from PARITY_METHODS"
        )
        assert status == expected, (status, body)


async def test_method_not_allowed_over_http_is_refused(live_gateway: Gateway) -> None:
    async with http_client(live_gateway.http_url, TOKEN) as http:
        status, body = await http_rpc(http, "config.set", {"path": "x", "value": 1})
    assert status == 403
    assert body["ok"] is False
    assert body["error"]["code"] == "FORBIDDEN"
    assert body["error"]["details"] == {
        "code": "METHOD_NOT_ALLOWED_OVER_HTTP",
        "method": "config.set",
    }


async def test_http_rpc_needs_the_token(live_gateway: Gateway) -> None:
    async with http_client(live_gateway.http_url, None) as http:
        status, body = await http_rpc(http, "health")
    assert status == 401
    assert body["code"] == "UNAUTHORIZED"


async def test_http_rpc_rejects_a_malformed_body(live_gateway: Gateway) -> None:
    async with http_client(live_gateway.http_url, TOKEN) as http:
        res = await http.post("/api/v1/rpc", json={"id": "m1", "method": "health", "params": [1]})
    assert res.status_code == 400
    body = res.json()
    assert body["error"]["code"] == "INVALID_REQUEST"
    assert body["error"]["details"]["code"] == "INVALID_FRAME"
