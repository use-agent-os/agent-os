"""The LP cards' own RPC client keeps the provider key out of what it reports.

The cards read through the skill library's client, not ``EvmClient``, and their
warnings are part of a successful answer, which the gateway does not scrub.
"""

from __future__ import annotations

import asyncio
import email.message
import io
import json
import urllib.error
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.trading import lp, lp_book
from agentos.trading.chains import BASE, ROBINHOOD
from agentos.trading.ledger import Ledger
from agentos.trading.service import TradingError

from .lp_world import WALLET, empty_world, env_for

KEY = "dummy-key-0123456789"
URLS = [f"https://rpc.example/v2/{KEY}", f"https://rpc.example/v2?apikey={KEY}"]
WORDS = f"key {KEY} is not allowed"
HIDDEN = "key … is not allowed"

Answer = Callable[[Any], Any]


def _refused(payload: Any) -> Any:
    body = json.dumps({"error": {"code": -32001, "message": WORDS}}).encode()
    raise urllib.error.HTTPError(
        "https://rpc.example", 403, "Forbidden", email.message.Message(), io.BytesIO(body)
    )


def _answered(payload: Any) -> Any:
    error = {"code": -32001, "message": WORDS}
    if isinstance(payload, list):
        return [{"id": call["id"], "error": error} for call in payload]
    return {"id": payload["id"], "error": error}


def _bare(payload: Any) -> Any:
    if isinstance(payload, list):
        return [{"id": call["id"], "error": WORDS} for call in payload]
    return {"id": payload["id"], "error": WORDS}


def _unreachable(payload: Any) -> Any:
    raise urllib.error.URLError(WORDS)


def _broken(payload: Any) -> Any:
    raise ConnectionResetError(WORDS)


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The provider: ``node.answer`` maps a JSON-RPC payload to its response."""
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    state = SimpleNamespace(answer=_refused)
    rpc = lp.unilp().rpc

    class _Response(io.BytesIO):
        headers: dict[str, str] = {}

    def urlopen(request: Any, timeout: float | None = None) -> _Response:
        return _Response(json.dumps(state.answer(json.loads(request.data))).encode())

    monkeypatch.setattr(rpc.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rpc.RpcClient, "_sleep_before_retry", lambda *args: None)
    return state


class _Service:
    def __init__(self, url: str, ledger: Ledger | None = None) -> None:
        self.config = SimpleNamespace(rpc_urls={"base": url})
        record = SimpleNamespace(address=WALLET, label="Main", created_block={}, imported=True)
        self.vault = SimpleNamespace(initialized=True, list=lambda: [record])
        self.ledger = ledger
        self.lp_book = lp_book.LpBook(self)  # type: ignore[arg-type]

    def chains(self) -> list[Any]:
        return [BASE]

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        return None


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("answer", [_refused, _answered, _bare, _unreachable, _broken])
async def test_every_kind_of_client_error(node: SimpleNamespace, url: str, answer: Answer) -> None:
    node.answer = answer
    env = lp._engine_env(_Service(url), BASE, asyncio.get_running_loop())  # type: ignore[arg-type]
    with pytest.raises(Exception) as caught:
        env.client.block_number()
    assert HIDDEN in str(caught.value)
    assert KEY not in repr(caught.value) + repr(getattr(caught.value, "raw", ""))


@pytest.mark.parametrize("answer", [_answered, _bare])
async def test_a_batch_entrys_error(node: SimpleNamespace, answer: Answer) -> None:
    node.answer = answer
    env = lp._engine_env(_Service(URLS[0]), BASE, asyncio.get_running_loop())  # type: ignore[arg-type]
    (entry,) = env.client.batch([{"method": "eth_getLogs", "params": [{}]}])
    assert HIDDEN in str(entry["error"]) and KEY not in str(entry)


async def test_a_node_error_keeps_its_type_code_and_data(node: SimpleNamespace) -> None:
    error = {"code": 3, "message": f"execution reverted ({KEY})", "data": "0x08c379a0"}
    node.answer = lambda payload: {"id": payload["id"], "error": error}
    env = lp._engine_env(_Service(URLS[0]), BASE, asyncio.get_running_loop())  # type: ignore[arg-type]
    with pytest.raises(env.lib.rpc.RpcError) as caught:
        env.client.call(WALLET, "0x")
    assert (caught.value.code, caught.value.data, caught.value.answered) == (3, "0x08c379a0", True)
    assert str(caught.value) == "eth_call: execution reverted (…)"


@pytest.mark.parametrize("url", URLS)
async def test_positions_warning_of_a_failed_chain(
    node: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    real = lp._engine_env

    def env(service: Any, spec: Any, loop: Any) -> lp.ChainEnv:
        # Robinhood Chain answers, so the read as a whole succeeds.
        return env_for(empty_world(ROBINHOOD)) if spec is ROBINHOOD else real(service, spec, loop)

    monkeypatch.setattr(lp, "_engine_env", env)
    with capture_logs() as logs:
        card = await lp.lp_positions(_Service(url), wallets=[WALLET])  # type: ignore[arg-type]
    (warning,) = [w for w in card["warnings"] if w.startswith("Base could not be read")]
    assert HIDDEN in warning
    assert KEY not in json.dumps(card) + repr(logs)


@pytest.mark.parametrize("url", URLS)
async def test_position_error(node: SimpleNamespace, url: str) -> None:
    with pytest.raises(TradingError) as caught:
        await lp.lp_position(_Service(url), chain=BASE, token_id=1)  # type: ignore[arg-type]
    assert HIDDEN in str(caught.value) and KEY not in str(caught.value)


@pytest.mark.parametrize("url", URLS)
async def test_book_warning_and_log_of_a_failed_chain(
    node: SimpleNamespace, tmp_path: Path, url: str
) -> None:
    service = _Service(url, Ledger(tmp_path / "trading.sqlite"))
    with capture_logs() as logs:
        await service.lp_book.read()
        assert service.lp_book._task is not None
        await service.lp_book._task
        book = await service.lp_book.read()
    await service.lp_book.stop()
    (warning,) = [w for w in book["warnings"] if w.startswith("Base could not be refreshed")]
    assert HIDDEN in warning
    assert any(entry["event"] == "trading.lp_book_chain_failed" for entry in logs)
    assert KEY not in json.dumps(book) + repr(logs)
