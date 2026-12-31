"""The pools.fun and stocks skills keep the RPC URL's provider key out of what they print.

A provider's refusal may repeat the key or the whole URL, and both skills printed
its words as they came; the stocks reader also named the URL in every result.
"""

from __future__ import annotations

import http.server
import importlib
import json
import os
import subprocess
import sys
import threading
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

_SKILLS = Path(__file__).resolve().parents[1] / "src/agentos/skills/bundled"
_POOLS = _SKILLS / "poolsdotfun-token-launcher/scripts"
_STOCKS = _SKILLS / "robinhood-chain-stocks/scripts/chain_stocks.py"
KEY = "dummy-key-0123456789"
WALLET = "0x" + "11" * 20


@pytest.fixture
def node() -> Iterator[str]:
    """A node that refuses every call and names the key and the URL."""

    class _Node(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def do_POST(self) -> None:  # noqa: N802 - the base class names it
            sent = json.loads(self.rfile.read(int(self.headers["content-length"])))
            words = f"key {KEY} is not allowed at http://{self.headers['host']}{self.path}"
            error = {"code": -32001, "message": words}
            many = isinstance(sent, list)
            answers = [{"id": c["id"], "error": error} for c in (sent if many else [sent])]
            body = json.dumps(answers if many else answers[0]).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Node)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


def _run(script: Path, argv: list[str], home: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("POOLSFUN_", "AGENTOS_"))}
    env.update(
        # A developer's own dotenv file is never read.
        POOLSFUN_ENV=os.devnull,
        HOME=str(home),
        USERPROFILE=str(home),
        POOLSFUN_DEBUG="1",  # the traceback is printed too
        PYTHONIOENCODING="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(script), *argv],
        env=env,
        cwd=home,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    return done.stdout + done.stderr


@pytest.mark.parametrize("tail", [f"/v2/{KEY}", f"/v2?apikey={KEY}"], ids=["path", "query"])
@pytest.mark.parametrize(
    ("script", "argv"),
    [
        ("pools_read.py", ["preflight"]),
        ("pools_write.py", ["collect", WALLET, "--from", WALLET]),
    ],
)
def test_pools_print_a_refusal_without_the_key(
    node: str, tmp_path: Path, script: str, argv: list[str], tail: str
) -> None:
    said = _run(_POOLS / script, [*argv, "--rpc", node + tail], tmp_path)
    assert f"is not allowed at {node}" in said  # the node was reached, and its reason is told
    assert KEY not in said


@pytest.mark.parametrize("tail", [f"/v2/{KEY}", f"/v2?apikey={KEY}"], ids=["path", "query"])
def test_stocks_name_the_node_without_the_key(node: str, tmp_path: Path, tail: str) -> None:
    argv = ["--address", WALLET, "--no-price", "--no-cards", "--rpc-url", node + tail]
    said = _run(_STOCKS, argv, tmp_path)
    assert KEY not in said
    result = json.loads(said)
    assert result["rpcUrl"] == node
    assert f"is not allowed at {node}" in result["token"]["readErrors"]["symbol"]
    assert result["token"]["isStockToken"] is None  # still a node fault, not a verdict


def test_stocks_survive_a_url_that_cannot_be_used(tmp_path: Path) -> None:
    url = f"http://127.0.0.1:9/a b/{KEY}"
    argv = ["--address", WALLET, "--no-price", "--no-cards", "--rpc-url", url]
    said = _run(_STOCKS, argv, tmp_path)
    assert KEY not in said
    assert "control characters" in json.loads(said)["token"]["readErrors"]["symbol"]


@pytest.mark.parametrize("port", ["99999", "abc"])
def test_stocks_refuse_a_port_that_is_none(tmp_path: Path, port: str) -> None:
    url = f"http://127.0.0.1:{port}/v2/{KEY}"
    said = _run(_STOCKS, ["--address", WALLET, "--rpc-url", url], tmp_path)
    assert json.loads(said) == {
        "error": "invalid rpc-url: invalid port in the URL: must be 0 to 65535"
    }


def _pools_client(monkeypatch: pytest.MonkeyPatch, answer: Any) -> Any:
    monkeypatch.syspath_prepend(str(_POOLS))
    rpc = importlib.import_module("poolsfun.rpc")
    client = rpc.RpcClient(rpc_url=f"https://rpc.example/v2/{KEY}")

    def send(*_args: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(client, "_send", send)
    return client


def test_pools_errors_of_a_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = [{"id": 0, "error": f"no {KEY}"}, {"id": 1, "result": KEY}]
    client = _pools_client(monkeypatch, answer)
    refused, answered = client.batch([{"method": "a"}, {"method": "b"}])
    assert refused == {"error": "no …"}
    assert answered == KEY  # what the chain says is left as it is


def test_pools_revert_keeps_its_code_and_data(monkeypatch: pytest.MonkeyPatch) -> None:
    error = {"code": 3, "message": f"execution reverted ({KEY})", "data": "0x08c379a0"}
    client = _pools_client(monkeypatch, {"id": 1, "error": error})
    with pytest.raises(RuntimeError) as caught:
        client.call(WALLET, "0x")
    found: Any = caught.value
    assert (found.code, found.data, found.answered) == (3, "0x08c379a0", True)
    assert str(found) == "eth_call: execution reverted (…)"


def test_pools_transport_error_stays_a_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = RuntimeError(f"eth_blockNumber: {urllib.error.URLError(f'no route for {KEY}')}")
    with pytest.raises(RuntimeError) as caught:
        _pools_client(monkeypatch, failed).block_number()
    assert "no route for …" in str(caught.value) and KEY not in str(caught.value)
