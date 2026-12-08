"""``POST /api/v1/rpc`` against the same gateway's WebSocket (``docs/http-api.md``)."""

from __future__ import annotations

import re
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

# Values that legitimately differ between two calls a moment apart.
_VOLATILE_SNAKE = re.compile(r"(^|_)(ts|at|ms|time|timestamp|uptime|now|seconds|age|elapsed)$")
_VOLATILE_CAMEL = re.compile(r"[a-z](At|Ms|Time)$")
_VOLATILE_NAMES = frozenset({"conn_id", "connId"})


def _volatile(key: str) -> bool:
    return (
        key in _VOLATILE_NAMES
        or _VOLATILE_SNAKE.search(key) is not None
        or _VOLATILE_CAMEL.search(key) is not None
    )


def normalise(value: Any) -> Any:
    """Blank out clock- and connection-dependent fields, keep everything else."""
    if isinstance(value, dict):
        return {
            key: "<volatile>" if _volatile(key) else normalise(item) for key, item in value.items()
        }
    if isinstance(value, list):
        return [normalise(item) for item in value]
    return value


def test_parity_methods_are_checked_reads() -> None:
    assert set(PARITY_METHODS) <= READS


def test_normalise_blanks_only_volatile_fields() -> None:
    raw = {
        "uptime_ms": 5,
        "updatedAt": "x",
        "conn_id": "c",
        "items": [{"created_at": 1, "name": "keep"}],
        "count": 2,
    }
    assert normalise(raw) == {
        "uptime_ms": "<volatile>",
        "updatedAt": "<volatile>",
        "conn_id": "<volatile>",
        "items": [{"created_at": "<volatile>", "name": "keep"}],
        "count": 2,
    }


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
        assert normalise(body["payload"]) == normalise(ws_res["payload"])
    else:
        assert body["error"]["code"] == ws_res["error"]["code"]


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
