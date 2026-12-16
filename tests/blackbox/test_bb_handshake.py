"""The WebSocket handshake, as a client sees it (``docs/http-api.md``, "Handshake")."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import websockets
from bb_client import PROTOCOL, connect, connect_params, raw_handshake
from bb_contract import CONTRACT, schema_errors
from bb_gateway import TOKEN, Gateway


async def _closed_code(ws: Any) -> int | None:
    """The close code the server ends a refused handshake with."""
    try:
        await asyncio.wait_for(ws.recv(), 10)
    except websockets.ConnectionClosed as exc:
        return exc.rcvd.code if exc.rcvd is not None else None
    raise AssertionError("the server kept a refused socket open")


async def test_challenge_connect_hello_ok(live_gateway: Gateway) -> None:
    ws, challenge, hello = await raw_handshake(live_gateway.ws_url, connect_params(TOKEN))
    await ws.close()

    assert challenge["type"] == "event"
    assert challenge["event"] == "connect.challenge"
    assert isinstance(challenge["payload"]["nonce"], str) and challenge["payload"]["nonce"]
    assert isinstance(challenge["payload"]["ts"], int)

    assert hello["type"] == "hello-ok", hello
    assert hello["protocol"] == PROTOCOL
    assert hello["auth"]["nonce"] == challenge["payload"]["nonce"]
    assert isinstance(hello["server"]["version"], str) and hello["server"]["conn_id"]
    features = hello["features"]
    assert {"health", "status", "chat.send", "sessions.list"} <= set(features["methods"])
    assert {"rpc-http", "typed-errors", "challenge-ts"} <= set(features["capabilities"])
    assert isinstance(features["events"], list)
    if CONTRACT.event_names:
        # The handshake advertises exactly the exported event names.
        assert features["events"] == sorted(CONTRACT.event_names)
    assert hello["policy"]["max_payload"] > 0
    assert schema_errors(CONTRACT.frame_schema("hello-ok"), hello) == []


async def test_unknown_connect_fields_are_ignored(live_gateway: Gateway) -> None:
    params = connect_params(TOKEN, bbUnknownField={"nested": True})
    params["client"]["bbUnknownClientField"] = "x"
    ws, _challenge, hello = await raw_handshake(live_gateway.ws_url, params)
    await ws.close()
    assert hello["type"] == "hello-ok", hello


@pytest.mark.parametrize(
    ("client_range", "reload_required"),
    [((2, 2), True), ((PROTOCOL + 6, PROTOCOL + 6), False)],
    ids=["older-client", "newer-client"],
)
async def test_protocol_mismatch_is_refused_with_details(
    live_gateway: Gateway, client_range: tuple[int, int], reload_required: bool
) -> None:
    low, high = client_range
    params = connect_params(TOKEN, minProtocol=low, maxProtocol=high)
    ws, _challenge, answer = await raw_handshake(live_gateway.ws_url, params)
    close_code = await _closed_code(ws)

    assert answer["type"] == "res" and answer["ok"] is False, answer
    error = answer["error"]
    assert error["code"] == "INVALID_REQUEST"
    assert error["details"] == {
        "code": "PROTOCOL_MISMATCH",
        "client_min": low,
        "client_max": high,
        "server_min": PROTOCOL,
        "server_max": PROTOCOL,
        "reload_required": reload_required,
    }
    assert close_code == 1002


@pytest.mark.parametrize("token", ["not-the-token", None], ids=["wrong-token", "no-token"])
async def test_bad_token_is_refused(live_gateway: Gateway, token: str | None) -> None:
    ws, _challenge, answer = await raw_handshake(live_gateway.ws_url, connect_params(token))
    close_code = await _closed_code(ws)

    assert answer["type"] == "res" and answer["ok"] is False, answer
    assert answer["error"]["code"] == "UNAUTHORIZED"
    assert close_code == 1008


async def test_unknown_method_answers_method_not_found(live_gateway: Gateway) -> None:
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        res = await client.request("bb.no_such_method", {})
    finally:
        await client.close()
    assert res["ok"] is False
    assert res["error"]["code"] == "METHOD_NOT_FOUND"


async def test_extra_unknown_param_field_is_accepted(live_gateway: Gateway) -> None:
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        plain = await client.request("sessions.list", {"limit": 5})
        extra = await client.request("sessions.list", {"limit": 5, "bbUnknownField": [1, 2]})
    finally:
        await client.close()
    assert plain["ok"] is True, plain
    assert extra["ok"] is True, extra
    assert extra["payload"]["count"] == plain["payload"]["count"]


async def test_the_frame_hook_sees_every_frame_in_order(live_gateway: Gateway) -> None:
    recorded: list[tuple[str, str]] = []

    def record(direction: str, frame: dict[str, Any]) -> None:
        recorded.append(
            (direction, str(frame.get("event") or frame.get("method") or frame["type"]))
        )

    client = await connect(live_gateway.ws_url, TOKEN, on_frame=record)
    try:
        await client.call("health", {})
    finally:
        await client.close()
    assert recorded[:5] == [
        ("recv", "connect.challenge"),
        ("send", "connect"),
        ("recv", "hello-ok"),
        ("send", "health"),
        ("recv", "res"),
    ]
    # Off unless asked for.
    plain = await connect(live_gateway.ws_url, TOKEN)
    await plain.close()
    assert plain.on_frame is None
