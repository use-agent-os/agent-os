"""A minimal gateway client for the black-box suite: WebSocket RPC and HTTP.

It speaks only the documented wire protocol (``docs/http-api.md``): the
``connect.challenge`` → ``connect`` → ``hello-ok`` handshake, ``req``/``res``
frames matched by id, and ``event`` frames collected in arrival order.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from collections.abc import Callable
from typing import Any

import httpx
import websockets

PROTOCOL = 3
FRAME_TIMEOUT_S = 30.0

# The documented ``error.code`` set (docs/http-api.md, "Errors"): the eight
# categories, the long-standing codes kept for existing clients, and
# namespaced domain codes ``<namespace>.<reason>``.
CATEGORY_CODES = frozenset(
    {
        "INVALID_REQUEST",
        "UNAUTHORIZED",
        "FORBIDDEN",
        "NOT_FOUND",
        "METHOD_NOT_FOUND",
        "UNAVAILABLE",
        "RATE_LIMITED",
        "INTERNAL_ERROR",
    }
)
LEGACY_CODES = frozenset(
    {
        "NOT_LINKED",
        "NOT_PAIRED",
        "AGENT_TIMEOUT",
        "APPROVAL_NOT_FOUND",
        "QUEUE_FULL",
        "QUEUE_FULL_DIRTY",
        "GATEWAY_RESTARTING",
        "RESTART_UNSUPPORTED",
        "INVALID_PARAMS",
        "flush_unavailable",
    }
)


def is_documented_error_code(code: object) -> bool:
    if not isinstance(code, str) or not code:
        return False
    if code in CATEGORY_CODES or code in LEGACY_CODES or code.startswith("ACP_"):
        return True
    namespace, _, reason = code.rpartition(".")
    return bool(namespace) and bool(reason)


def connect_params(token: str | None, **overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "minProtocol": PROTOCOL,
        "maxProtocol": PROTOCOL,
        "clientKind": "control",
        "client": {"id": "agentos-blackbox", "version": "0", "platform": "test", "mode": "test"},
    }
    if token is not None:
        params["auth"] = {"token": token}
    params.update(overrides)
    return params


class WsClient:
    """One WebSocket connection. Use :func:`connect` to open it."""

    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.hello: dict[str, Any] = {}
        self.challenge: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self._ids = itertools.count(1)
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._event_signal = asyncio.Event()
        self._reader: asyncio.Task[None] | None = None
        self.closed_with: BaseException | None = None

    def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                frame = json.loads(raw)
                kind = frame.get("type")
                if kind == "res":
                    future = self._pending.pop(str(frame.get("id")), None)
                    if future is not None and not future.done():
                        future.set_result(frame)
                elif kind == "event":
                    self.events.append(frame)
                    self._event_signal.set()
        except websockets.ConnectionClosed as exc:
            self.closed_with = exc
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("socket closed before the answer"))
            self._event_signal.set()

    async def request(
        self, method: str, params: Any = None, *, timeout: float = FRAME_TIMEOUT_S
    ) -> dict[str, Any]:
        """Send one ``req`` and return its ``res`` frame (``ok`` true or false)."""
        req_id = f"bb-{next(self._ids)}"
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        frame: dict[str, Any] = {"type": "req", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = params
        await self.ws.send(json.dumps(frame))
        return await asyncio.wait_for(future, timeout)

    async def call(self, method: str, params: Any = None) -> Any:
        """The payload of a successful call; fails the test on an error frame."""
        res = await self.request(method, params)
        assert res.get("ok") is True, f"{method} failed: {res.get('error')}"
        return res.get("payload")

    async def wait_event(
        self, predicate: Callable[[dict[str, Any]], bool], *, timeout: float = FRAME_TIMEOUT_S
    ) -> dict[str, Any]:
        """The first collected event (past or future) matching ``predicate``."""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            for event in self.events:
                if predicate(event):
                    return event
            if self._reader is not None and self._reader.done():
                raise AssertionError(f"socket closed while waiting: {self.closed_with!r}")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                names = [e.get("event") for e in self.events]
                raise AssertionError(f"no matching event within {timeout}s; saw {names}")
            self._event_signal.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._event_signal.wait(), remaining)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close()
        if self._reader is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._reader, 5)


async def open_socket(url: str) -> Any:
    return await websockets.connect(url, proxy=None, max_size=None, open_timeout=FRAME_TIMEOUT_S)


async def recv_json(ws: Any, timeout: float = FRAME_TIMEOUT_S) -> dict[str, Any]:
    frame = json.loads(await asyncio.wait_for(ws.recv(), timeout))
    assert isinstance(frame, dict), frame
    return frame


async def raw_handshake(url: str, params: dict[str, Any]) -> tuple[Any, dict[str, Any], dict]:
    """Open a socket, read the challenge, send ``connect``; return the raw answer."""
    ws = await open_socket(url)
    challenge = await recv_json(ws)
    await ws.send(
        json.dumps({"type": "req", "id": "connect", "method": "connect", "params": params})
    )
    return ws, challenge, await recv_json(ws)


async def connect(url: str, token: str | None) -> WsClient:
    """A connected, authenticated client; fails the test if the handshake does."""
    ws, challenge, answer = await raw_handshake(url, connect_params(token))
    if answer.get("type") != "hello-ok":
        await ws.close()
        raise AssertionError(f"handshake refused: {answer}")
    client = WsClient(ws)
    client.challenge = challenge
    client.hello = answer
    client.start()
    return client


def http_client(base_url: str, token: str | None) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return httpx.AsyncClient(
        base_url=base_url, headers=headers, trust_env=False, timeout=FRAME_TIMEOUT_S
    )


async def http_rpc(
    http: httpx.AsyncClient, method: str, params: Any = None, req_id: str = "h1"
) -> tuple[int, dict[str, Any]]:
    body: dict[str, Any] = {"id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    res = await http.post("/api/v1/rpc", json=body)
    return res.status_code, res.json()
