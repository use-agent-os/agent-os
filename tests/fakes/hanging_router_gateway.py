"""Run ``agentos gateway run`` with a Pilot Router that hangs until released.

A launcher for the black-box suite's ``bb_gateway.start_gateway``: ``python
hanging_router_gateway.py <control-file> gateway run ...``. It lives here, not
in ``tests/blackbox``, because it runs inside the gateway and imports
``agentos``, which nothing in that directory may. It changes one thing and then runs the CLI
module exactly as ``python -m agentos.cli.main`` does: the Pilot strategy's
``classify`` first blocks its thread on a :class:`threading.Event`, the way
a model load or an ONNX inference that never returns would, and only then
classifies for real. Everything around it is the gateway's own: the turn
pipeline, the router step, its timeout and the runner that gives each step
a thread.

The test steers it over a loopback HTTP server whose port is written to
``<control-file>``:

- ``GET /state``: the runner's stuck count and its cap, the live router
  threads, and how many ``classify`` calls started and finished;
- ``POST /release``: let the blocked calls go, and every later one through.

A released event also bounds the damage of a test that dies: nothing waits
longer than :data:`HANG_LIMIT_S`.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HANG_LIMIT_S = 600.0

_released = threading.Event()
_lock = threading.Lock()
_counts = {"classify_started": 0, "classify_finished": 0}


def _hang_the_pilot_router() -> None:
    from agentos.agentos_router.pilot.strategy import PilotStrategy

    classify = PilotStrategy.classify

    async def hanging_classify(self: Any, *args: Any, **kwargs: Any) -> Any:
        with _lock:
            _counts["classify_started"] += 1
        # Synchronous on purpose: the step's event loop cannot cancel this,
        # so the thread lives on after the turn's timeout gave up on it.
        _released.wait(HANG_LIMIT_S)
        try:
            return await classify(self, *args, **kwargs)
        finally:
            with _lock:
                _counts["classify_finished"] += 1

    PilotStrategy.classify = hanging_classify  # type: ignore[method-assign]


def _state() -> dict[str, Any]:
    from agentos.engine.router_step_runner import DEFAULT_MAX_STUCK_STEPS, router_step_runner

    threads = threading.enumerate()
    with _lock:
        counts = dict(_counts)
    return {
        "stuck_steps": router_step_runner().stuck_steps,
        "max_stuck_steps": DEFAULT_MAX_STUCK_STEPS,
        "router_threads": sum(1 for thread in threads if thread.name == "agentos-router"),
        "threads": len(threads),
        "released": _released.is_set(),
        **counts,
    }


class _Control(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None

    def _json(self, payload: Any) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self._json(_state())

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/release":
            _released.set()
        self._json(_state())


def _serve_control(control_file: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Control)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="bb-router-hang", daemon=True).start()
    control_file.write_text(str(server.server_address[1]), encoding="ascii")


def main() -> None:
    control_file = Path(sys.argv[1])
    _hang_the_pilot_router()
    _serve_control(control_file)
    sys.argv = [sys.argv[0], *sys.argv[2:]]
    # ``python -m`` puts the working directory first on the path, a script
    # its own directory: keep this suite's modules out of the gateway.
    sys.path[0] = os.getcwd()
    runpy.run_module("agentos.cli.main", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
