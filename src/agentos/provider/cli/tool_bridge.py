"""Loopback MCP server that hands a CLI's tool calls to the AgentOS engine.

The CLI is started with its own tools off and this server as its only MCP
server. A ``tools/call`` request is not executed here: it is parked as a
:class:`BridgeCall` until the engine, which ran the tool through its normal
dispatch (policy, approvals, hooks, transcript), supplies the result. The
request is then answered on the connection it arrived on, so a result can
only ever reach the call that asked for it.

Transport is MCP streamable HTTP, served by a small asyncio HTTP/1.1 handler:
``POST`` carries one JSON-RPC message; plain requests are answered with JSON,
``tools/call`` with a one-message SSE stream that sends keepalive comments
while the call is parked (an approval can outlast an HTTP client's idle
timeout).

The engine can add tools while a run is alive (``tool_search`` loads a deferred
one). A CLI reads the tool list once, at start, so the bridge tells it: the
answer to the call that changed the list is preceded on its stream by
``notifications/tools/list_changed``, and held until the CLI has read the list
again. Without that the model is told the tool is loaded and the CLI then
refuses the call as unknown. Only for a CLI that acts on the notification
(``notify_tool_changes``).

The server binds ``127.0.0.1`` on a random port and accepts only
requests carrying the per-run bearer token and a loopback ``Host``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.provider.types import ToolDefinition

from ._util import as_dict

_log = structlog.get_logger("agentos.provider.cli.tool_bridge")

SERVER_NAME = "agentos"
MCP_PATH = "/mcp"
DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
KEEPALIVE_INTERVAL_S = 15.0
# How long an answer waits for the CLI to read a changed tool list, and how
# long after that for it to take the list in. A CLI that never asks gets the
# answer anyway.
TOOL_REFRESH_WAIT_S = 5.0
_TOOL_REFRESH_GRACE_S = 0.1
_TOOLS_CHANGED_EVENT = (
    b"event: message\ndata: "
    + json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}).encode()
    + b"\n\n"
)
_MAX_HEADER_BYTES = 64 * 1024
_HEADER_TIMEOUT_S = 30.0
_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
# ``mcp__agentos__<name>`` must fit a 64-character model tool name.
_MAX_WIRE_NAME = 48
_WIRE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")
# Request ``_meta`` keys a CLI uses to name the model tool call it is serving.
_NATIVE_ID_META_KEYS = ("claudecode/toolUseId", "tool_use_id", "toolUseId", "call_id")


@dataclass
class BridgeResult:
    """A tool result as MCP content blocks."""

    content: list[dict[str, Any]]
    is_error: bool = False


@dataclass
class BridgeCall:
    """One parked ``tools/call`` request."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    future: asyncio.Future[BridgeResult] = field(repr=False)
    native_id: str = ""

    def resolve(self, result: BridgeResult) -> bool:
        """Answer the call; False when it was already answered or abandoned."""
        if self.future.done():
            return False
        self.future.set_result(result)
        return True


def error_result(message: str) -> BridgeResult:
    return BridgeResult(content=[{"type": "text", "text": message}], is_error=True)


def wire_tool_names(names: list[str]) -> dict[str, str]:
    """Map each wire-safe MCP tool name to the AgentOS tool name it stands for.

    Names already made of ``[A-Za-z0-9_-]`` and short enough pass through
    unchanged; others are sanitized and, on a collision, numbered.
    """
    mapping: dict[str, str] = {}
    for name in names:
        wire = _WIRE_NAME_RE.sub("_", name)[:_MAX_WIRE_NAME] or "tool"
        candidate, n = wire, 1
        while candidate in mapping and mapping[candidate] != name:
            n += 1
            suffix = f"_{n}"
            candidate = wire[: _MAX_WIRE_NAME - len(suffix)] + suffix
        mapping[candidate] = name
    return mapping


class ToolBridge:
    """One run's MCP endpoint. ``on_call`` fires for every parked call."""

    def __init__(
        self,
        tools: list[ToolDefinition] | None,
        *,
        on_call: Callable[[BridgeCall], None],
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        keepalive_interval_s: float = KEEPALIVE_INTERVAL_S,
        notify_tool_changes: bool = False,
        tool_refresh_wait_s: float = TOOL_REFRESH_WAIT_S,
    ) -> None:
        self._on_call = on_call
        self._notify_tool_changes = notify_tool_changes
        self._tool_refresh_wait_s = tool_refresh_wait_s
        # Set while the CLI's copy of the tool list is the current one.
        self._tools_read = asyncio.Event()
        self._tools_read.set()
        self._max_body_bytes = max_body_bytes
        self._keepalive_interval_s = keepalive_interval_s
        self.token = secrets.token_urlsafe(32)
        self._server: asyncio.Server | None = None
        self._port = 0
        self._tools: dict[str, ToolDefinition] = {}
        self._wire_to_name: dict[str, str] = {}
        self._handlers: set[asyncio.Task[None]] = set()
        self._closed = False
        self.set_tools(tools)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._serve_connection, host="127.0.0.1", port=0, limit=_MAX_HEADER_BYTES
        )
        self._port = int(self._server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        self._closed = True
        if self._server is not None:
            self._server.close()
        for task in list(self._handlers):
            task.cancel()
        for task in list(self._handlers):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._server is not None:
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    @property
    def port(self) -> int:
        return self._port

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}{MCP_PATH}"

    def set_tools(self, tools: list[ToolDefinition] | None) -> None:
        """Replace the tools this bridge lists and accepts calls for."""
        by_name = {tool.name: tool for tool in tools or []}
        if self._server is not None and by_name != self._tools:
            self._tools_read.clear()
        self._wire_to_name = wire_tool_names(list(by_name))
        self._tools = by_name

    def tool_name_for(self, wire_name: str) -> str | None:
        """The AgentOS tool a wire name stands for."""
        return self._wire_to_name.get(wire_name)

    # -- HTTP --------------------------------------------------------------

    async def _serve_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        try:
            while not self._closed:
                keep_open = await self._serve_request(reader, writer)
                if not keep_open:
                    break
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad connection must not kill the bridge
            _log.debug("cli_bridge.connection_failed", error=str(exc))
        finally:
            if task is not None:
                self._handlers.discard(task)
            with contextlib.suppress(Exception):
                writer.close()

    async def _serve_request(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEADER_TIMEOUT_S)
        except asyncio.LimitOverrunError:
            await self._respond(writer, 431, {"error": "headers too large"}, close=True)
            return False
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            await self._respond(writer, 400, {"error": "bad request line"}, close=True)
            return False
        method, target, _version = parts
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()

        refusal = self._refusal(target, headers)
        if refusal is not None:
            await self._respond(writer, refusal[0], {"error": refusal[1]}, close=True)
            return False
        if method == "DELETE":
            await self._respond(writer, 200, {})
            return True
        if method != "POST":
            await self._respond(writer, 405, {"error": "method not allowed"}, allow="POST")
            return True
        if "chunked" in headers.get("transfer-encoding", "").lower():
            await self._respond(writer, 411, {"error": "content-length required"}, close=True)
            return False
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            length = -1
        if length < 0:
            await self._respond(writer, 400, {"error": "bad content-length"}, close=True)
            return False
        if length > self._max_body_bytes:
            await self._respond(writer, 413, {"error": "request body too large"}, close=True)
            return False
        body = await reader.readexactly(length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            await self._respond(writer, 400, _rpc_error(None, -32700, "parse error"))
            return True

        if isinstance(payload, list):
            # JSON-RPC batch: answer the plain requests; a batched tool call
            # is refused rather than parked.
            replies = [r for r in (self._plain_reply(m, batch=True) for m in payload) if r]
            if replies:
                await self._respond(writer, 200, replies)
            else:
                await self._respond(writer, 202, None)
            return True
        if not isinstance(payload, dict):
            await self._respond(writer, 400, _rpc_error(None, -32600, "invalid request"))
            return True
        if payload.get("method") == "tools/call" and "id" in payload:
            await self._serve_tool_call(payload, reader, writer)
            return False
        reply = self._plain_reply(payload)
        if reply is None:
            await self._respond(writer, 202, None)
        else:
            await self._respond(writer, 200, reply)
        return True

    def _refusal(self, target: str, headers: dict[str, str]) -> tuple[int, str] | None:
        host = headers.get("host", "")
        if host not in {f"127.0.0.1:{self._port}", f"localhost:{self._port}"}:
            return 403, "forbidden host"
        if "origin" in headers:
            # No CLI sends Origin; a browser page does.
            return 403, "forbidden origin"
        auth = headers.get("authorization", "")
        scheme, _, presented = auth.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            presented.strip().encode(), self.token.encode()
        ):
            return 401, "unauthorized"
        if target.split("?", 1)[0] != MCP_PATH:
            return 404, "not found"
        return None

    async def _respond(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        payload: Any,
        *,
        close: bool = False,
        allow: str = "",
    ) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        head = [f"HTTP/1.1 {status} {_REASONS.get(status, 'OK')}"]
        if body:
            head.append("Content-Type: application/json")
        head.append(f"Content-Length: {len(body)}")
        if allow:
            head.append(f"Allow: {allow}")
        if close:
            head.append("Connection: close")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
        await writer.drain()

    # -- JSON-RPC ----------------------------------------------------------

    def _plain_reply(self, message: Any, *, batch: bool = False) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _rpc_error(None, -32600, "invalid request")
        method = message.get("method")
        if "id" not in message or not isinstance(method, str):
            return None  # notification or a response: nothing to answer
        msg_id = message["id"]
        params = as_dict(message.get("params"))
        if method == "initialize":
            requested = str(params.get("protocolVersion") or "")
            version = requested if requested in _PROTOCOL_VERSIONS else _PROTOCOL_VERSIONS[0]
            return _rpc_result(
                msg_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": self._notify_tool_changes}},
                    "serverInfo": {"name": SERVER_NAME, "version": "1"},
                },
            )
        if method == "ping":
            return _rpc_result(msg_id, {})
        if method == "tools/list":
            self._tools_read.set()
            return _rpc_result(msg_id, {"tools": self._tool_listing()})
        if method == "tools/call" and batch:
            return _rpc_error(msg_id, -32600, "tools/call is not accepted in a batch")
        return _rpc_error(msg_id, -32601, f"method not found: {method}")

    def _tool_listing(self) -> list[dict[str, Any]]:
        listing = []
        for wire, name in self._wire_to_name.items():
            tool = self._tools[name]
            schema = tool.input_schema.model_dump(exclude_none=True)
            listing.append({"name": wire, "description": tool.description, "inputSchema": schema})
        return listing

    async def _serve_tool_call(
        self,
        message: dict[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        msg_id = message["id"]
        params = as_dict(message.get("params"))
        wire = str(params.get("name") or "")
        arguments = params.get("arguments")
        name = self._wire_to_name.get(wire)
        if name is None:
            result = error_result(f"Unknown tool: {wire}")
        elif arguments is not None and not isinstance(arguments, dict):
            result = error_result("Tool arguments must be a JSON object.")
        else:
            meta = as_dict(params.get("_meta"))
            native_id = next(
                (str(meta[k]) for k in _NATIVE_ID_META_KEYS if isinstance(meta.get(k), str)), ""
            )
            call = BridgeCall(
                call_id=f"cli_{secrets.token_hex(12)}",
                name=name,
                arguments=dict(arguments or {}),
                native_id=native_id,
                future=asyncio.get_running_loop().create_future(),
            )
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                b"Cache-Control: no-cache\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            self._on_call(call)
            answer = await self._await_result(call, reader, writer)
            if answer is None:
                return
            await self._refresh_tools(writer)
            payload = _rpc_result(
                msg_id, {"content": answer.content, "isError": bool(answer.is_error)}
            )
            writer.write(f"event: message\ndata: {json.dumps(payload)}\n\n".encode())
            await writer.drain()
            return
        await self._respond(
            writer,
            200,
            _rpc_result(msg_id, {"content": result.content, "isError": True}),
            close=True,
        )

    async def _refresh_tools(self, writer: asyncio.StreamWriter) -> None:
        """Have the CLI read a changed tool list before it hears the answer.

        The answer is what sends the model on to its next step, which may call
        the tool that was just added.
        """
        if not self._notify_tool_changes or self._tools_read.is_set():
            return
        writer.write(_TOOLS_CHANGED_EVENT)
        await writer.drain()
        try:
            await asyncio.wait_for(self._tools_read.wait(), self._tool_refresh_wait_s)
        except TimeoutError:
            _log.warning("cli_bridge.tool_list_not_refreshed", waited_s=self._tool_refresh_wait_s)
            # Do not hold every later answer for a CLI that does not ask.
            self._tools_read.set()
            return
        await asyncio.sleep(_TOOL_REFRESH_GRACE_S)

    async def _await_result(
        self,
        call: BridgeCall,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> BridgeResult | None:
        """Wait for the engine's result, keeping the stream alive meanwhile.

        Returns ``None`` when the client went away first; the call's future
        is then cancelled so nobody answers a dead connection.
        """
        hangup: asyncio.Future[bytes] = asyncio.ensure_future(reader.read(1))
        waiting: set[asyncio.Future[Any]] = {call.future, hangup}
        try:
            while True:
                done, _ = await asyncio.wait(
                    waiting,
                    timeout=self._keepalive_interval_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if call.future in done:
                    return call.future.result()
                if hangup in done:
                    call.future.cancel()
                    return None
                writer.write(b": keepalive\n\n")
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            call.future.cancel()
            raise
        finally:
            hangup.cancel()


_REASONS = {
    200: "OK",
    202: "Accepted",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    411: "Length Required",
    413: "Payload Too Large",
    431: "Request Header Fields Too Large",
}


def _rpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
