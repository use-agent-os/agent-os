"""A scripted OpenAI-compatible model server for the black-box suite.

Stdlib only: ``http.server`` on a thread, bound to ``127.0.0.1``. It answers
``POST /v1/chat/completions`` (SSE when ``stream`` is true, a JSON body
otherwise) and ``GET /v1/models``; any other path gets an empty JSON object,
so a pricing or catalog lookup pointed here costs nothing. The reply is
chosen by a marker ``[[bb:<name>]]`` in the last user message; a message
without a known marker gets :data:`DEFAULT_REPLY`. Every request is
recorded with the peer address so a test can prove all traffic was
loopback.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_REPLY: tuple[str, ...] = ("ok",)
_MARKER = re.compile(r"\[\[bb:([A-Za-z0-9_-]+)\]\]")


@dataclass
class RecordedRequest:
    method: str
    path: str
    peer: str
    body: Any


@dataclass
class StubModel:
    """The running stub: its base URL, the scripts and what it received."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    scripts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    requests: list[RecordedRequest] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def script(self, marker: str, *chunks: str) -> str:
        """Answer a last user message containing ``[[bb:<marker>]]`` with ``chunks``."""
        self.scripts[marker] = chunks
        return f"[[bb:{marker}]]"

    def completions(self) -> list[RecordedRequest]:
        with self.lock:
            return [r for r in self.requests if r.path.endswith("/chat/completions")]

    def snapshot(self) -> list[RecordedRequest]:
        with self.lock:
            return list(self.requests)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def last_user_text(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    for message in reversed(body.get("messages") or []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return ""


def _chunk(model: str, delta: dict[str, Any], finish: str | None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-bb",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


_USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}


def _make_handler(stub: StubModel) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

        def _record(self, body: Any) -> None:
            with stub.lock:
                stub.requests.append(
                    RecordedRequest(self.command, self.path, self.client_address[0], body)
                )

        def _json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._record(None)
            if self.path.rstrip("/").endswith("/models"):
                self._json(200, {"object": "list", "data": [{"id": "stub-model"}]})
            else:
                self._json(200, {})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = None
            self._record(body)
            if not self.path.endswith("/chat/completions"):
                self._json(200, {})
                return
            match = _MARKER.search(last_user_text(body))
            chunks = stub.scripts.get(match.group(1), DEFAULT_REPLY) if match else DEFAULT_REPLY
            model = str((body or {}).get("model") or "stub-model")
            if not (isinstance(body, dict) and body.get("stream")):
                self._json(
                    200,
                    {
                        "id": "chatcmpl-bb",
                        "object": "chat.completion",
                        "created": 0,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "".join(chunks)},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": _USAGE,
                    },
                )
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            events = [_chunk(model, {"role": "assistant", "content": ""}, None)]
            events += [_chunk(model, {"content": text}, None) for text in chunks]
            events.append(_chunk(model, {}, "stop"))
            events.append({**_chunk(model, {}, None), "choices": [], "usage": _USAGE})
            for event in events:
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True

    return Handler


def start_stub_model() -> StubModel:
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="bb-stub-model", daemon=True)
    stub = StubModel(server=server, thread=thread)
    server.RequestHandlerClass = _make_handler(stub)
    thread.start()
    return stub
