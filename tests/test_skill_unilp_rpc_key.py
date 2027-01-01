"""The Uniswap skill's scripts keep the RPC URL's provider key out of what they print.

A provider's refusal may repeat the key, and the scripts printed the node's
words as they came: into the agent's tool output, the transcript and, for the
ratchet cron job, the job's log and the mandate's journal.
"""

from __future__ import annotations

import http.server
import importlib
import io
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

_SCRIPTS = (
    Path(__file__).resolve().parents[1] / "src/agentos/skills/bundled/senior-unilp-manager/scripts"
)
KEY = "dummy-key-0123456789"
WALLET = "0x" + "11" * 20


def _load(name: str) -> Any:
    sys.path.insert(0, str(_SCRIPTS))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(_SCRIPTS))


def _contract_answer(call_data: str) -> str:
    """What a contract returns, enough for a script to go on to its direct calls."""
    encode = _load("unilp.abi_codec").encode
    selector = call_data[:10]
    if selector == "0x6352211e":  # ownerOf
        return str(encode([{"type": "address"}], [WALLET]))
    if selector in ("0x95d89b41", "0x06fdde03"):  # symbol, name
        return str(encode([{"type": "string"}], ["TKN"]))
    return str(encode([{"type": "uint256"}] * 3, [6, 6, 6]))


@pytest.fixture
def node() -> Iterator[str]:
    """A node that answers multicalls and refuses the rest, naming the key and the URL."""
    rpc = _load("unilp.rpc")
    decode, encode = _load("unilp.abi_codec").decode, _load("unilp.abi_codec").encode

    class _Node(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def _one(self, call: dict[str, Any]) -> dict[str, Any]:
            if call["method"] == "eth_call":
                data = "0x" + call["params"][0]["data"][10:]
                rows = decode(rpc._AGG3_IN, data)[0]
                answers = [
                    {"success": True, "returnData": _contract_answer(row["callData"])}
                    for row in rows
                ]
                return {"id": call["id"], "result": encode(rpc._AGG3_OUT, [answers])}
            words = f"key {KEY} is not allowed at http://{self.headers['host']}{self.path}"
            return {"id": call["id"], "error": {"code": -32001, "message": words}}

        def do_POST(self) -> None:  # noqa: N802 - the base class names it
            sent = json.loads(self.rfile.read(int(self.headers["content-length"])))
            answer = [self._one(c) for c in sent] if isinstance(sent, list) else self._one(sent)
            body = json.dumps(answer).encode()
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


def _run(script: str, argv: list[str], url: str, home: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RPC_", "UNI", "AGENTOS_"))}
    env.update(
        RPC_BASE_URL=url,
        # A developer's own dotenv file is never read.
        UNILP_ENV=os.devnull,
        HOME=str(home),
        USERPROFILE=str(home),
        UNILP_STATE_DIR=str(home / "state"),
        UNILP_CACHE_DIR=str(home / "cache"),
        UNILP_DEBUG="1",  # the traceback is printed too
        PYTHONIOENCODING="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(_SCRIPTS / f"{script}.py"), *argv, "--chain", "base"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    return done.stdout + done.stderr


def _in_flight_mandate(home: Path) -> Path:
    folder = home / "state" / "ratchet" / "base"
    folder.mkdir(parents=True)
    immutable = {"signer": WALLET}
    ident = _load("unilp.journal").mandate_id(immutable)
    mandate = {
        "id": ident,
        "state": "FIRE_SENT",
        "lastSeq": 0,
        "tokenId": 5,
        "bounds": {"maxAttempts": 5},
        "immutable": immutable,
        "currentFire": {"tx": {"hash": "0x" + "22" * 32, "nonce": 1, "sentAtBlock": 1}},
    }
    (folder / f"{ident}.json").write_text(json.dumps(mandate), encoding="utf-8")
    return folder


@pytest.mark.parametrize("tail", [f"/v2/{KEY}", f"/v2?apikey={KEY}"], ids=["path", "query"])
@pytest.mark.parametrize(
    ("script", "argv", "method"),
    [
        ("lp_read", ["positions", "--owner", WALLET], "eth_blockNumber"),
        ("lp_write", ["approve", "--token", WALLET, "--from", WALLET], "eth_getBlockByNumber"),
        pytest.param(
            "ratchet",
            ["tick", "--all", "--from", WALLET, "--json"],
            "eth_getTransactionCount",
            marks=pytest.mark.skipif(os.name == "nt", reason="the journal needs fcntl"),
        ),
    ],
    ids=["lp_read", "lp_write", "ratchet"],
)
def test_a_refusal_is_printed_without_the_key(
    node: str, tmp_path: Path, script: str, argv: list[str], method: str, tail: str
) -> None:
    folder = _in_flight_mandate(tmp_path) if script == "ratchet" else None
    said = _run(script, argv, node + tail, tmp_path)
    assert f"{method}: key " in said  # the node was reached, and its reason is still told
    assert "is not allowed at " + node in said
    assert KEY not in said
    if folder is not None:
        kept = [p.read_text(encoding="utf-8") for p in folder.iterdir()]
        assert KEY not in "".join(kept)


def test_an_unusable_url_is_named_without_the_key(tmp_path: Path) -> None:
    said = _run(
        "lp_read", ["positions", "--owner", WALLET], f"http://127.0.0.1:9/a b/{KEY}", tmp_path
    )
    assert "control characters" in said
    assert KEY not in said


def _client(monkeypatch: pytest.MonkeyPatch, answer: Any, tail: str = f"/v2/{KEY}") -> Any:
    rpc = _load("unilp.rpc")

    class _Response(io.BytesIO):
        headers: dict[str, str] = {}

    def urlopen(request: Any, timeout: float | None = None) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return _Response(json.dumps(answer).encode())

    monkeypatch.setattr(rpc.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rpc.RpcClient, "_sleep_before_retry", lambda *args: None)
    return rpc.RpcClient(_load("unilp.chains").CHAINS["base"], f"https://rpc.example{tail}")


def test_a_refusal_in_an_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"error": {"code": -32001, "message": f"no {KEY}"}}).encode()
    refused = urllib.error.HTTPError("https://rpc.example", 403, "", None, io.BytesIO(body))  # type: ignore[arg-type]
    client = _client(monkeypatch, refused)
    with pytest.raises(_load("unilp.rpc").RpcError) as caught:
        client.block_number()
    assert str(caught.value) == "eth_blockNumber: no …"
    assert KEY not in repr(caught.value.raw)


def test_a_transport_error_stays_a_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, urllib.error.URLError(f"no route for {KEY}"))
    with pytest.raises(RuntimeError) as caught:
        client.block_number()
    assert "no route for …" in str(caught.value) and KEY not in str(caught.value)


def test_the_errors_of_a_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, [{"id": 0, "error": f"no {KEY}"}, {"id": 1, "result": KEY}])
    refused, answered = client.batch([{"method": "a"}, {"method": "b"}])
    assert refused == {"error": "no …"}
    assert answered == KEY  # what the chain says is left as it is


def test_a_revert_keeps_its_code_and_data(monkeypatch: pytest.MonkeyPatch) -> None:
    error = {"code": 3, "message": f"execution reverted ({KEY})", "data": "0x08c379a0"}
    client = _client(monkeypatch, {"id": 1, "error": error})
    with pytest.raises(_load("unilp.rpc").RpcError) as caught:
        client.call(WALLET, "0x")
    assert (caught.value.code, caught.value.data, caught.value.answered) == (3, "0x08c379a0", True)
    assert str(caught.value) == "eth_call: execution reverted (…)"


def test_a_percent_encoded_key_and_a_short_path(monkeypatch: pytest.MonkeyPatch) -> None:
    scrub = _load("unilp.chains").scrub_rpc_url
    url = "https://user:pass-word-1@rpc.example/v2/dummy%2Dkey%2D99?x=1"
    assert scrub("dummy%2Dkey%2D99 dummy-key-99 pass-word-1 /v2 x=1", url) == "… … … /v2 x=1"
    assert scrub(f"at {url}", url) == "at https://rpc.example"
