"""A minimal gateway client for the black-box suite: WebSocket RPC and HTTP.

It speaks only the documented wire protocol (``docs/http-api.md``): the
``connect.challenge`` → ``connect`` → ``hello-ok`` handshake, ``req``/``res``
frames matched by id, and ``event`` frames collected in arrival order.

Every frame received is checked against its exported envelope schema
(:mod:`bb_contract`), and every error against the declared code sets; what
breaks them goes to :data:`FRAME_PROBLEMS`, which the ``live_gateway``
fixture asserts is empty after each test. :meth:`WsClient.call` also checks
a result against the method's exported result schema.

``on_frame(direction, frame)`` sees every frame of a connection in order,
handshake included, with ``direction`` ``"send"`` or ``"recv"``. It is off
unless given, and is the hook a record/replay harness attaches to.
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
from bb_contract import CONTRACT, frame_errors, schema_errors

PROTOCOL = 3
FRAME_TIMEOUT_S = 30.0

FrameHook = Callable[[str, dict[str, Any]], None]
# ``<method or frame>: <problem>`` for every received frame that breaks the
# exported contract; checked by the ``live_gateway`` fixture.
FRAME_PROBLEMS: list[str] = []


def check_frame(frame: dict[str, Any], label: str) -> None:
    FRAME_PROBLEMS.extend(f"{label}: {problem}" for problem in frame_errors(frame))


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

    def __init__(self, ws: Any, on_frame: FrameHook | None = None) -> None:
        self.ws = ws
        self.on_frame = on_frame
        self.hello: dict[str, Any] = {}
        self.challenge: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self._ids = itertools.count(1)
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._methods: dict[str, str] = {}
        self._event_signal = asyncio.Event()
        self._reader: asyncio.Task[None] | None = None
        self.closed_with: BaseException | None = None

    def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                frame = json.loads(raw)
                if self.on_frame is not None:
                    self.on_frame("recv", frame)
                kind = frame.get("type")
                method = self._methods.pop(str(frame.get("id")), "") if kind == "res" else ""
                check_frame(frame, method or str(frame.get("event") or kind))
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
        self._methods[req_id] = method
        if self.on_frame is not None:
            self.on_frame("send", frame)
        await self.ws.send(json.dumps(frame))
        return await asyncio.wait_for(future, timeout)

    async def call(self, method: str, params: Any = None) -> Any:
        """The payload of a successful call, checked against its exported result schema.

        Fails the test on an error frame or a payload that breaks the schema.
        """
        res = await self.request(method, params)
        assert res.get("ok") is True, f"{method} failed: {res.get('error')}"
        payload = res.get("payload")
        errors = schema_errors(CONTRACT.result_schema(method), payload)
        assert errors == [], f"{method} result breaks its exported schema: {errors}"
        return payload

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


async def recv_json(
    ws: Any, timeout: float = FRAME_TIMEOUT_S, on_frame: FrameHook | None = None
) -> dict[str, Any]:
    frame = json.loads(await asyncio.wait_for(ws.recv(), timeout))
    assert isinstance(frame, dict), frame
    if on_frame is not None:
        on_frame("recv", frame)
    return frame


async def raw_handshake(
    url: str, params: dict[str, Any], *, on_frame: FrameHook | None = None
) -> tuple[Any, dict[str, Any], dict]:
    """Open a socket, read the challenge, send ``connect``; return the raw answer."""
    ws = await open_socket(url)
    challenge = await recv_json(ws, on_frame=on_frame)
    check_frame(challenge, "connect.challenge")
    request = {"type": "req", "id": "connect", "method": "connect", "params": params}
    if on_frame is not None:
        on_frame("send", request)
    await ws.send(json.dumps(request))
    answer = await recv_json(ws, on_frame=on_frame)
    check_frame(answer, "connect")
    return ws, challenge, answer


async def connect(url: str, token: str | None, *, on_frame: FrameHook | None = None) -> WsClient:
    """A connected, authenticated client; fails the test if the handshake does."""
    ws, challenge, answer = await raw_handshake(url, connect_params(token), on_frame=on_frame)
    if answer.get("type") != "hello-ok":
        await ws.close()
        raise AssertionError(f"handshake refused: {answer}")
    client = WsClient(ws, on_frame)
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
