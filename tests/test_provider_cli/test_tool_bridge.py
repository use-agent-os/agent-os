"""The loopback MCP bridge: protocol, access checks, parking."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agentos.provider.cli.tool_bridge import (
    BridgeCall,
    BridgeResult,
    ToolBridge,
    wire_tool_names,
)
from agentos.provider.types import ToolDefinition, ToolInputSchema

TOOLS = [
    ToolDefinition(
        name="echo",
        description="Echo.",
        input_schema=ToolInputSchema(properties={"text": {"type": "string"}}, required=["text"]),
    ),
    ToolDefinition(name="mcp_files/read:v2", description="Read.", input_schema=ToolInputSchema()),
]


async def _http(
    bridge: ToolBridge,
    *,
    method: str = "POST",
    path: str = "/mcp",
    body: Any = None,
    headers: dict[str, str] | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """One HTTP request over a fresh connection; reads until the server closes."""
    payload = (
        raw_body if raw_body is not None else (b"" if body is None else json.dumps(body).encode())
    )
    merged = {
        "Host": f"127.0.0.1:{bridge.port}",
        "Authorization": f"Bearer {bridge.token}",
        "Content-Type": "application/json",
        "Content-Length": str(len(payload)),
        "Connection": "close",
    }
    merged.update(headers or {})
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in merged.items())
    reader, writer = await asyncio.open_connection("127.0.0.1", bridge.port)
    try:
        writer.write(head.encode() + b"\r\n" + payload)
        await writer.drain()
        raw_head = await reader.readuntil(b"\r\n\r\n")
        lines = raw_head.decode().split("\r\n")
        status = int(lines[0].split(" ")[1])
        response_headers = {
            k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])
        }
        if "content-length" in response_headers:
            data = await reader.readexactly(int(response_headers["content-length"]))
        else:
            data = await reader.read()
        return status, response_headers, data
    finally:
        writer.close()


def _rpc(method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


@pytest.fixture
async def bridge() -> Any:
    calls: list[BridgeCall] = []
    instance = ToolBridge(TOOLS, on_call=calls.append, keepalive_interval_s=0.01)
    instance.calls = calls  # type: ignore[attr-defined]
    await instance.start()
    yield instance
    await instance.close()


async def test_initialize_and_list_tools(bridge: ToolBridge) -> None:
    status, _, data = await _http(
        bridge, body=_rpc("initialize", {"protocolVersion": "2025-03-26"})
    )
    result = json.loads(data)["result"]
    assert status == 200
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"]["name"] == "agentos"

    status, _, data = await _http(
        bridge, body={"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert (status, data) == (202, b"")

    _, _, data = await _http(bridge, body=_rpc("tools/list"))
    tools = json.loads(data)["result"]["tools"]
    assert [t["name"] for t in tools] == ["echo", "mcp_files_read_v2"]
    assert tools[0]["inputSchema"] == {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    _, _, data = await _http(bridge, body=_rpc("initialize", {"protocolVersion": "1999-01-01"}))
    assert json.loads(data)["result"]["protocolVersion"] == "2025-06-18"
    _, _, data = await _http(bridge, body=_rpc("ping"))
    assert json.loads(data)["result"] == {}
    _, _, data = await _http(bridge, body=_rpc("resources/list"))
    assert json.loads(data)["error"]["code"] == -32601


async def test_tool_call_is_parked_until_resolved(bridge: ToolBridge) -> None:
    request = asyncio.ensure_future(
        _http(
            bridge,
            body=_rpc(
                "tools/call",
                {
                    "name": "mcp_files_read_v2",
                    "arguments": {"path": "a"},
                    "_meta": {"claudecode/toolUseId": "toolu_9"},
                },
                msg_id=7,
            ),
        )
    )
    while not bridge.calls:  # type: ignore[attr-defined]
        await asyncio.sleep(0)
    (call,) = bridge.calls  # type: ignore[attr-defined]
    # The engine sees its own tool name and the CLI's tool-use id.
    assert (call.name, call.arguments, call.native_id) == (
        "mcp_files/read:v2",
        {"path": "a"},
        "toolu_9",
    )
    assert not request.done()

    assert call.resolve(
        BridgeResult(
            content=[
                {"type": "text", "text": "file body"},
                {"type": "image", "data": "aGk=", "mimeType": "image/png"},
            ],
            is_error=True,
        )
    )
    status, headers, data = await request

    assert status == 200
    assert headers["content-type"] == "text/event-stream"
    events = [line for line in data.decode().splitlines() if line.startswith("data:")]
    payload = json.loads(events[0][5:])
    assert payload["id"] == 7
    assert payload["result"]["isError"] is True
    assert payload["result"]["content"][0] == {"type": "text", "text": "file body"}
    assert payload["result"]["content"][1]["mimeType"] == "image/png"
    assert call.resolve(BridgeResult(content=[])) is False  # answered once


async def test_parked_call_sends_keepalives(bridge: ToolBridge) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", bridge.port)
    body = json.dumps(_rpc("tools/call", {"name": "echo", "arguments": {"text": "x"}})).encode()
    writer.write(
        (
            f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{bridge.port}\r\n"
            f"Authorization: Bearer {bridge.token}\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode()
        + body
    )
    await reader.readuntil(b"\r\n\r\n")

    assert await reader.readuntil(b"\n\n") == b": keepalive\n\n"

    # The client going away abandons the call: nobody can answer it later.
    (call,) = bridge.calls  # type: ignore[attr-defined]
    writer.close()
    await writer.wait_closed()
    while not call.future.done():
        await asyncio.sleep(0)
    assert call.future.cancelled()


async def test_unknown_tool_and_bad_arguments_are_refused_without_parking(
    bridge: ToolBridge,
) -> None:
    _, _, data = await _http(bridge, body=_rpc("tools/call", {"name": "bash", "arguments": {}}))
    result = json.loads(data)["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "Unknown tool: bash"

    _, _, data = await _http(bridge, body=_rpc("tools/call", {"name": "echo", "arguments": [1]}))
    assert json.loads(data)["result"]["isError"] is True
    assert bridge.calls == []  # type: ignore[attr-defined]

    # Tools are replaced as a set: what is no longer offered is no longer callable.
    bridge.set_tools(TOOLS[1:])
    _, _, data = await _http(bridge, body=_rpc("tools/call", {"name": "echo", "arguments": {}}))
    assert json.loads(data)["result"]["content"][0]["text"] == "Unknown tool: echo"


@pytest.mark.parametrize(
    ("headers", "path", "status"),
    [
        ({"Authorization": "Bearer wrong"}, "/mcp", 401),
        ({"Authorization": ""}, "/mcp", 401),
        ({"Authorization": "Basic abc"}, "/mcp", 401),
        ({"Host": "evil.example:80"}, "/mcp", 403),
        ({"Host": "127.0.0.1:1"}, "/mcp", 403),
        ({"Origin": "http://localhost:3000"}, "/mcp", 403),
        ({}, "/other", 404),
    ],
)
async def test_requests_without_the_token_or_loopback_host_are_rejected(
    bridge: ToolBridge, headers: dict[str, str], path: str, status: int
) -> None:
    got, _, _ = await _http(bridge, path=path, headers=headers, body=_rpc("tools/list"))

    assert got == status
    assert bridge.calls == []  # type: ignore[attr-defined]


async def test_http_edge_cases(bridge: ToolBridge) -> None:
    status, headers, _ = await _http(bridge, method="GET")
    assert (status, headers["allow"]) == (405, "POST")
    status, _, _ = await _http(bridge, method="DELETE")
    assert status == 200
    status, _, data = await _http(bridge, raw_body=b"{not json")
    assert status == 400 and json.loads(data)["error"]["code"] == -32700
    status, _, _ = await _http(bridge, headers={"Transfer-Encoding": "chunked"}, body={})
    assert status == 411
    # A batch is answered for its plain requests; a tool call in it is refused.
    _, _, data = await _http(
        bridge,
        body=[_rpc("ping", msg_id=1), _rpc("tools/call", {"name": "echo"}, msg_id=2)],
    )
    replies = json.loads(data)
    assert replies[0]["result"] == {}
    assert replies[1]["error"]["code"] == -32600


async def test_oversized_body_is_rejected() -> None:
    small = ToolBridge(TOOLS, on_call=lambda call: None, max_body_bytes=64)
    await small.start()
    try:
        status, _, _ = await _http(
            small, body=_rpc("tools/call", {"name": "echo", "arguments": {"text": "x" * 500}})
        )
        assert status == 413
    finally:
        await small.close()


async def test_bridge_binds_loopback_on_a_random_port_with_a_fresh_token() -> None:
    first = ToolBridge(TOOLS, on_call=lambda call: None)
    second = ToolBridge(TOOLS, on_call=lambda call: None)
    await first.start()
    await second.start()
    try:
        assert first.url.startswith("http://127.0.0.1:")
        assert first.port != second.port
        assert first.token != second.token and len(first.token) >= 32
    finally:
        await first.close()
        await second.close()


async def test_close_cancels_parked_calls() -> None:
    calls: list[BridgeCall] = []
    bridge = ToolBridge(TOOLS, on_call=calls.append)
    await bridge.start()
    request = asyncio.ensure_future(
        _http(bridge, body=_rpc("tools/call", {"name": "echo", "arguments": {"text": "x"}}))
    )
    while not calls:
        await asyncio.sleep(0)

    await bridge.close()

    assert calls[0].future.cancelled()
    try:
        _, _, data = await request
    except (asyncio.IncompleteReadError, ConnectionError):
        data = b""
    assert b"data:" not in data  # the connection ended without an answer


def test_wire_names_are_safe_unique_and_reversible() -> None:
    long_a = "a" * 80
    long_b = "a" * 79 + "b"
    mapping = wire_tool_names(["ok_name", "has/slash", "has:slash", long_a, long_b])

    assert mapping["ok_name"] == "ok_name"
    assert sorted(mapping.values()) == sorted(["ok_name", "has/slash", "has:slash", long_a, long_b])
    assert len(mapping) == 5
    for wire in mapping:
        assert len("mcp__agentos__" + wire) <= 64
        assert all(c.isalnum() or c in "_-" for c in wire)


# -- a tool list that changes while the run is alive -------------------------

LATE = ToolDefinition(name="late", description="Loaded mid-turn.", input_schema=ToolInputSchema())
_CHANGED = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}


@pytest.fixture
async def notifying() -> Any:
    calls: list[BridgeCall] = []
    instance = ToolBridge(
        TOOLS,
        on_call=calls.append,
        keepalive_interval_s=60,
        notify_tool_changes=True,
        tool_refresh_wait_s=0.2,
    )
    instance.calls = calls  # type: ignore[attr-defined]
    await instance.start()
    yield instance
    await instance.close()


async def _open_call(bridge: ToolBridge) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Send a ``tools/call`` and return the open stream, parked."""
    reader, writer = await asyncio.open_connection("127.0.0.1", bridge.port)
    body = json.dumps(_rpc("tools/call", {"name": "echo", "arguments": {"text": "x"}})).encode()
    writer.write(
        (
            f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{bridge.port}\r\n"
            f"Authorization: Bearer {bridge.token}\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode()
        + body
    )
    await reader.readuntil(b"\r\n\r\n")
    while not bridge.calls:  # type: ignore[attr-defined]
        await asyncio.sleep(0)
    return reader, writer


async def _next_message(reader: asyncio.StreamReader) -> dict[str, Any]:
    event = (await reader.readuntil(b"\n\n")).decode()
    return json.loads(next(line for line in event.splitlines() if line.startswith("data:"))[5:])


async def test_only_a_bridge_that_notifies_says_so(bridge: ToolBridge, notifying: Any) -> None:
    for instance, expected in ((bridge, False), (notifying, True)):
        _, _, data = await _http(instance, body=_rpc("initialize"))
        assert json.loads(data)["result"]["capabilities"] == {"tools": {"listChanged": expected}}


async def test_a_changed_tool_list_is_read_before_the_answer(notifying: Any) -> None:
    """The answer sends the model on to its next step, which may call the tool
    that was just added: a CLI that still holds the old list refuses it."""
    reader, writer = await _open_call(notifying)
    (call,) = notifying.calls
    notifying.set_tools([*TOOLS, LATE])
    call.resolve(BridgeResult(content=[{"type": "text", "text": "loaded"}]))

    assert await _next_message(reader) == _CHANGED
    answer = asyncio.ensure_future(_next_message(reader))
    await asyncio.sleep(0.05)
    assert not answer.done()  # held until the CLI has read the list

    _, _, data = await _http(notifying, body=_rpc("tools/list"))
    assert [t["name"] for t in json.loads(data)["result"]["tools"]][-1] == "late"
    assert (await answer)["result"]["content"][0]["text"] == "loaded"
    writer.close()


async def test_a_cli_that_never_reads_the_list_still_gets_its_answers(notifying: Any) -> None:
    reader, writer = await _open_call(notifying)
    notifying.set_tools([*TOOLS, LATE])
    notifying.calls[0].resolve(BridgeResult(content=[{"type": "text", "text": "one"}]))

    assert await _next_message(reader) == _CHANGED
    assert (await _next_message(reader))["result"]["content"][0]["text"] == "one"
    writer.close()

    # The next answer is not held again for the same change.
    reader, writer = await _open_call(notifying)
    notifying.calls[1].resolve(BridgeResult(content=[{"type": "text", "text": "two"}]))
    assert (await _next_message(reader))["result"]["content"][0]["text"] == "two"
    writer.close()


@pytest.mark.parametrize("change", [True, False], ids=["silent-bridge", "same-list"])
async def test_no_notification_without_a_reason(
    bridge: ToolBridge, notifying: Any, change: bool
) -> None:
    instance = bridge if change else notifying
    reader, writer = await _open_call(instance)
    instance.set_tools([*TOOLS, LATE] if change else list(TOOLS))
    instance.calls[0].resolve(BridgeResult(content=[{"type": "text", "text": "plain"}]))

    assert (await _next_message(reader))["result"]["content"][0]["text"] == "plain"
    writer.close()
