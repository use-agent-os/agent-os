"""Offline tests for the token-verdict experimental skill HTTP client."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "src/agentos/skills/exp/token-verdict/scripts/token_verdict.py"
)

TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
VERDICT_200 = {
    "grade": "A",
    "band": "SAFE",
    "score": 92,
    "reasons": ["contract verified", "no honeypot pattern"],
    "disclaimer": "Not financial advice.",
}


@pytest.fixture(scope="module")
def token_verdict() -> ModuleType:
    spec = importlib.util.spec_from_file_location("token_verdict_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["token_verdict_under_test"] = module
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    def __init__(
        self,
        *,
        status: int,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self._body = body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None


def _install_urlopen(
    monkeypatch: pytest.MonkeyPatch,
    token_verdict: ModuleType,
    *,
    status: int,
    body: dict[str, Any] | str,
    headers: dict[str, str] | None = None,
    capture: dict[str, Any] | None = None,
) -> None:
    payload = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body.encode()

    def fake_urlopen(req: Any, timeout: float = 30) -> _FakeResponse:
        if capture is not None:
            capture["url"] = req.full_url
            capture["headers"] = dict(req.header_items())
            capture["timeout"] = timeout
        return _FakeResponse(status=status, body=payload, headers=headers or {})

    monkeypatch.setattr(token_verdict.urllib.request, "urlopen", fake_urlopen)


def test_success_200_prints_verdict_json(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_urlopen(monkeypatch, token_verdict, status=200, body=VERDICT_200)

    assert token_verdict.main(["--token", TOKEN, "--chain", "base"]) == 0

    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["grade"] == "A"
    assert out["band"] == "SAFE"
    assert out["score"] == 92


def test_http_402_exits_2_and_surfaces_payment_headers(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = {"error": "payment_required", "amount": "0.01", "asset": "USDC", "network": "base"}
    headers = {
        "PAYMENT-REQUIRED": "base64-payment-terms",
        "X-PAYMENT-REQUIRED": "base64-alt",
    }
    _install_urlopen(monkeypatch, token_verdict, status=402, body=body, headers=headers)

    assert token_verdict.main([TOKEN]) == 2

    out = json.loads(capsys.readouterr().out)
    assert out["payment_required"] is True
    assert out["status"] == 402
    assert out["body"] == body
    assert out["payment_headers"]["PAYMENT-REQUIRED"] == "base64-payment-terms"
    assert out["payment_headers"]["X-PAYMENT-REQUIRED"] == "base64-alt"


def test_retry_sends_x_payment_header(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture: dict[str, Any] = {}
    _install_urlopen(
        monkeypatch,
        token_verdict,
        status=200,
        body=VERDICT_200,
        capture=capture,
    )

    payment = "paid-header-value"
    assert token_verdict.main(["--token", TOKEN, "--payment-header", payment]) == 0

    sent = {k.lower(): v for k, v in capture["headers"].items()}
    assert sent.get("x-payment") == payment


def test_env_payment_header(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture: dict[str, Any] = {}
    _install_urlopen(
        monkeypatch,
        token_verdict,
        status=200,
        body=VERDICT_200,
        capture=capture,
    )
    monkeypatch.setenv("TOKEN_VERDICT_PAYMENT", "from-env")

    assert token_verdict.main(["--token", TOKEN]) == 0

    sent = {k.lower(): v for k, v in capture["headers"].items()}
    assert sent.get("x-payment") == "from-env"


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--token", "0xshort", "--chain", "base"], "40 hexadecimal"),
        (["--token", TOKEN, "--chain", "solana"], "unsupported chain"),
        ([], "provide a token"),
    ],
)
def test_validation_errors(
    token_verdict: ModuleType,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    code = token_verdict.main(argv)
    err = capsys.readouterr().err
    assert code == 1
    assert message in err


def test_network_error(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import urllib.error

    def boom(*_a: Any, **_k: Any) -> None:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(token_verdict.urllib.request, "urlopen", boom)

    assert token_verdict.main(["--token", TOKEN]) == 1
    assert "network" in capsys.readouterr().err


def test_http_500(
    token_verdict: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import urllib.error

    def fake_urlopen(req: Any, timeout: float = 30) -> None:
        raise urllib.error.HTTPError(
            req.full_url,
            500,
            "Internal Server Error",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"server"}'),
        )

    monkeypatch.setattr(token_verdict.urllib.request, "urlopen", fake_urlopen)

    assert token_verdict.main(["--token", TOKEN]) == 1
    assert "HTTP 500" in capsys.readouterr().err
