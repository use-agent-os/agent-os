"""Signed requests: a paired device signs the commands that release money or a key.

Runs through the real dispatcher and trading service (the ``stack`` fixture
of ``test_rpc_trading``) with the process-wide device registry holding one
paired key. The device's connection is a context whose ``operator_via`` is
``device``, as the WebSocket handshake would have made it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from agentos.gateway import signed_requests as signing
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, DevicesConfig, GatewayConfig
from agentos.gateway.config_commit import require_signature_to_stop_requiring_devices
from agentos.gateway.devices import get_device_registry
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.signed_requests import (
    CHALLENGE_TTL_MS,
    MAX_SAFE_INTEGER,
    SECRET_PARAMS,
    ChallengeStore,
    SignedRequestError,
    check_unambiguous,
    request_message,
    strict_json_object,
)
from agentos.trading.service import TradingService, set_trading_service
from agentos.trading.vault import Vault
from tests.test_gateway.test_rpc_trading import (  # noqa: F401
    PASSWORD,
    _agent_ctx,
    call,
    ctx,
    stack,
)
from tests.test_trading.fakes import USDC, WETH, fake_sign_tx

DCA = {"chainId": 8453, "token": "WETH", "usdPerRun": 10, "capUsd": 300, "everySeconds": 86400}
_SEAL = b"s" * 32


class _Key:
    def __init__(self) -> None:
        self._key = ECC.generate(curve="P-256")
        self.public = self._key.public_key().export_key(format="raw")

    def sign(self, message: bytes) -> str:
        signature = DSS.new(self._key, "fips-186-3", encoding="binary").sign(SHA256.new(message))
        return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000_000

    def __call__(self) -> int:
        return self.now


class Device:
    """One paired device: its key, its id, and the context of its connection."""

    def __init__(self, stack: dict[str, Any], tmp_path: Path, clock: _Clock) -> None:  # noqa: F811
        self.registry = get_device_registry()
        self.registry.reset()
        self.registry.configure(path=tmp_path / "devices" / "devices.json", seal_key=lambda: _SEAL)
        self.key = _Key()
        self.id = self.registry.add(label="laptop", pubkey=self.key.public).device_id
        self.clock = clock
        self.ctx = self.context(stack)

    def context(self, stack: dict[str, Any], device_id: str | None = None) -> RpcContext:  # noqa: F811
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="device",
            device_id=device_id or self.id,
            device_signed=True,
            private_transport=True,
        )
        return RpcContext(conn_id="device-conn", access=access, config=stack["config"])

    def envelope(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        text: str | None = None,
        secrets: dict[str, Any] | None = None,
        key: _Key | None = None,
        claims: dict[str, Any] | None = None,
        omit: tuple[str, ...] = (),
        sign_text: bool = True,
    ) -> dict[str, Any]:
        """A signed request: ``text`` overrides the params' JSON, ``claims`` the statement."""
        nonce, expires_at = signing.get_challenge_store().mint(self.id, method)
        body = text if text is not None else json.dumps(params or {}, separators=(",", ":"))
        salt = os.urandom(signing.SECRETS_SALT_BYTES)
        claimed = {
            "gatewayId": self.registry.gateway_id(),
            "deviceId": self.id,
            "method": method,
            "paramsHash": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "secretsHash": signing.secrets_hash(salt, secrets or {}),
            "nonce": nonce,
            "expiresAt": expires_at,
            **(claims or {}),
        }
        for name in omit:
            del claimed[name]
        statement = json.dumps(claimed, separators=(",", ":"))
        signed: dict[str, Any] = {
            "params": body,
            "statement": statement,
            # sign_text=False: a statement that is not UTF-8 has no bytes to sign.
            "signature": (key or self.key).sign(request_message(statement if sign_text else "")),
            "secretsSalt": _b64url(salt),
        }
        if secrets is not None:
            signed["secrets"] = secrets
        return {"signed": signed}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(signing, "_challenges", ChallengeStore(clock_ms=clock))
    return clock


@pytest.fixture
def device(stack: dict[str, Any], tmp_path: Path, clock: _Clock) -> Iterator[Device]:  # noqa: F811
    device = Device(stack, tmp_path, clock)
    yield device
    device.registry.reset()


async def _funded(ctx: RpcContext, stack: dict[str, Any]) -> str:  # noqa: F811
    await call("wallet.setup", {"password": PASSWORD}, ctx)
    address = (await call("wallet.create", {"label": "Main"}, ctx)).payload["wallet"]["address"]
    stack["base"].set_native(address, 10**18)
    stack["base"].set_erc20(USDC, address, 1_000 * 10**6)
    return str(address)


async def _proposed(ctx: RpcContext, stack: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """A DCA mandate an agent proposed: it waits for the owner."""
    await _funded(ctx, stack)
    res = await call("trading.dca.create", DCA, _agent_ctx(stack, "agent:trading:desk:1"))
    assert res.ok, res.error
    mandate = res.payload["mandate"]
    assert mandate["status"] == "awaiting_approval"
    return dict(mandate)


def _approvals(stack: dict[str, Any]) -> list[dict[str, Any]]:  # noqa: F811
    return list(stack["service"].ledger.list_approvals())


# ── The dispatcher asks for the signature ────────────────────────────────────


async def test_an_agents_proposal_is_not_approved_from_a_device_without_a_signature(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    res = await call("trading.dca.approve", params, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_required"
    got = await call("trading.dca.get", {"mandateId": mandate["id"]}, ctx)
    assert got.payload["mandate"]["status"] == "awaiting_approval"
    assert _approvals(stack) == []


async def test_a_signed_approval_starts_the_mandate_and_leaves_one_audit_row(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    approval = mandate["approval"]
    # The digest is the hash of the text shown beside it, byte for byte.
    assert hashlib.sha256(approval["canonical"].encode("ascii")).hexdigest() == approval["digest"]
    params = {"mandateId": mandate["id"], "approvalDigest": approval["digest"]}
    request = device.envelope("trading.dca.approve", params)
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok, res.error
    assert res.payload["mandate"]["status"] == "active"

    (row,) = _approvals(stack)
    assert row["device_id"] == device.id
    assert row["method"] == "trading.dca.approve"
    assert (row["subject_kind"], row["subject_id"]) == ("mandate", mandate["id"])
    assert row["digest"] == approval["digest"]
    # The row can be checked against the device's public key later.
    assert row["statement"] == request["signed"]["statement"]
    assert row["signature"] == request["signed"]["signature"]


async def test_an_approved_mandate_still_stands_after_a_restart_with_no_approvals_table_read(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    tmp_path: Path,
) -> None:
    """The signer's authority is the seal, not the audit row: automation needs no client."""
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    res = await call(
        "trading.dca.approve", device.envelope("trading.dca.approve", params), device.ctx
    )
    assert res.ok, res.error
    old: TradingService = stack["service"]
    # The audit log is gone, and so is every device: nothing below may need them.
    with old.ledger._lock:
        old.ledger._conn.execute("DELETE FROM approvals")
        old.ledger._conn.commit()
    device.registry.reset()

    restarted = TradingService(
        stack["config"],
        vault=Vault(tmp_path / "wallets", kdf="pbkdf2", kdf_iterations=1000),
        ledger=old.ledger,
        prices=old.prices,
        http=old._http,
        sign_tx=fake_sign_tx,
        background=False,
    )
    set_trading_service(restarted)
    try:
        assert (await call("wallet.unlock", {"password": PASSWORD}, ctx)).ok
        got = await call("trading.dca.get", {"mandateId": mandate["id"]}, ctx)
        assert got.ok, got.error
        assert got.payload["mandate"]["status"] == "active"
        # Sealed terms verify under the restarted engine: its legs may be signed.
        await restarted._dca_require_sealed(mandate["id"])
    finally:
        set_trading_service(old)


async def test_a_signed_approval_must_name_the_digest_of_what_it_approves(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    for params in (
        {"mandateId": mandate["id"]},
        {"mandateId": mandate["id"], "approvalDigest": ""},
    ):
        res = await call(
            "trading.dca.approve", device.envelope("trading.dca.approve", params), device.ctx
        )
        assert res.ok is False and res.error.code == "device.signature_invalid"
        assert "approvalDigest" in res.error.message
    assert _approvals(stack) == []


async def test_a_signature_over_other_params_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    request = device.envelope("trading.dca.approve", {**params, "mandateId": "dca_other"})
    # The signed text is swapped for the one the attacker wants carried out.
    request["signed"]["params"] = json.dumps(params, separators=(",", ":"))
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    # Same params, re-serialized: other bytes, so another hash.
    request = device.envelope("trading.dca.approve", params)
    request["signed"]["params"] = json.dumps(params, indent=1)
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"


@pytest.mark.parametrize(
    "claims",
    [
        {"method": "trading.dca.resume"},
        {"deviceId": "0" * 16},
        {"gatewayId": "another-gateway"},
        {"paramsHash": "0" * 64},
        {"secretsHash": "0" * 64},
        {"secretsHash": None},
        {"nonce": "never-issued"},
        {"expiresAt": 1},
        {"expiresAt": "1800000000000"},
        {"extra": True},
    ],
)
async def test_a_statement_for_another_request_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    claims: dict[str, Any],
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    request = device.envelope("trading.dca.approve", params, claims=claims)
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"


async def test_a_signature_by_another_key_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    request = device.envelope("trading.dca.approve", params, key=_Key())
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    # A request that is not the device's does not use up a nonce it holds.
    request["signed"]["signature"] = device.key.sign(
        request_message(request["signed"]["statement"])
    )
    assert (await call("trading.dca.approve", request, device.ctx)).ok


async def test_a_nonce_is_spent_once_and_expires(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    late = device.envelope("trading.dca.approve", params)
    device.clock.now += CHALLENGE_TTL_MS
    res = await call("trading.dca.approve", late, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert "nonce" in res.error.message

    request = device.envelope("trading.dca.approve", params)
    assert (await call("trading.dca.approve", request, device.ctx)).ok
    # The captured request, sent again.
    replay = await call("trading.dca.approve", request, device.ctx)
    assert replay.ok is False and replay.error.code == "device.signature_invalid"
    assert len(_approvals(stack)) == 1


async def test_a_revoked_device_signs_nothing(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    request = device.envelope("trading.dca.approve", params)
    assert device.registry.revoke(device.id)
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.revoked"


async def test_the_local_operator_needs_no_signature(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    mandate = await _proposed(ctx, stack)
    params = {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]}
    res = await call("trading.dca.approve", params, ctx)
    assert res.ok, res.error
    assert _approvals(stack) == []


# ── Strict parsing ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        '{"mandateId":"dca_1","mandateId":"dca_2","approvalDigest":"d"}',
        '{"mandateId":"dca_1","approvalDigest":"d","opts":{"a":1,"a":2}}',
        '{"mandateId":"dca_1","approvalDigest":"d","n":9007199254740992}',
        '{"mandateId":"dca_1","approvalDigest":"d","n":-9007199254740992}',
        '{"mandateId":"dca_1","approvalDigest":"d","n":1e400}',
        '{"mandateId":"dca_1","approvalDigest":"d","n":NaN}',
        '["dca_1"]',
        "not json",
    ],
)
async def test_params_two_parsers_could_read_differently_are_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    text: str,
) -> None:
    request = device.envelope("trading.dca.approve", text=text)
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert _approvals(stack) == []


@pytest.mark.parametrize("where", ["params", "statement", "nonce"])
async def test_text_that_is_not_utf8_is_a_bad_signature_not_a_crash(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    where: str,
) -> None:
    """JSON can spell a lone surrogate; the frame parses, and nothing can have signed it."""
    lone = "\ud800"
    request = device.envelope("trading.dca.approve", {"mandateId": "dca_1", "approvalDigest": "d"})
    signed = request["signed"]
    if where == "params":
        signed["params"] = json.dumps({"mandateId": lone}, ensure_ascii=False)
    elif where == "statement":
        signed["statement"] = signed["statement"].replace("trading.dca.approve", lone)
    else:
        request = device.envelope(
            "trading.dca.approve",
            {"mandateId": "dca_1", "approvalDigest": "d"},
            claims={"nonce": lone},
            sign_text=False,
        )
    # The wire carries it as an escape; the gateway's parser makes the surrogate.
    request = json.loads(json.dumps(request))
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid", res.error
    assert _approvals(stack) == []


async def test_a_check_that_throws_is_a_refusal(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(signing, "verify_signed_request", boom)
    request = device.envelope("trading.dca.approve", {"mandateId": "dca_1", "approvalDigest": "d"})
    res = await call("trading.dca.approve", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert _approvals(stack) == []


def test_strict_json_object() -> None:
    assert strict_json_object('{"a":1,"b":{"c":[1.5,"x",null,true]}}') == {
        "a": 1,
        "b": {"c": [1.5, "x", None, True]},
    }
    assert strict_json_object(f'{{"n":{MAX_SAFE_INTEGER}}}') == {"n": MAX_SAFE_INTEGER}
    for bad in ('{"a":1,"a":1}', f'{{"n":{MAX_SAFE_INTEGER + 1}}}', '{"n":Infinity}', "[]", "1"):
        with pytest.raises(ValueError):
            strict_json_object(bad)


# ── What a signature must spell out ──────────────────────────────────────────


async def test_a_signed_trade_names_contracts_and_its_wallet(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    wallet = await _funded(ctx, stack)
    swap = {"chainId": 8453, "tokenIn": USDC, "tokenOut": WETH, "amountIn": "5", "wallet": wallet}
    for params in (
        {**swap, "tokenIn": "USDC"},  # the engine would pick the contract
        {**swap, "tokenOut": "WETH"},
        {**swap, "wallet": None},  # the engine would pick the wallet
        {k: v for k, v in swap.items() if k != "wallet"},
        {**swap, "wallet": "Main"},
    ):
        res = await call("trading.swap", device.envelope("trading.swap", params), device.ctx)
        assert res.ok is False, params
        assert res.error.code == "trading.signed_params_ambiguous", params
    assert _approvals(stack) == []


async def test_a_signed_send_names_the_wallet_it_reads(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    wallet = await _funded(ctx, stack)
    send = {"chainId": 8453, "token": USDC, "to": "0x" + "cd" * 20, "amount": "1"}
    # trading.send reads params.wallet only: "all" would leave it to the engine.
    for params in ({**send, "wallets": "all"}, {**send, "wallets": [wallet]}):
        res = await call("trading.send", device.envelope("trading.send", params), device.ctx)
        assert res.ok is False, params
        assert res.error.code == "trading.signed_params_ambiguous", params
    assert _approvals(stack) == []


WALLET = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20
POOL_ID = "0x" + "5e" * 32

#: What the web console signs for each trading write (features/trading).
_WEB_SHAPES: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "trading.swap",
        {"chainId": 8453, "wallets": [WALLET], "tokenIn": USDC, "tokenOut": WETH,
         "amountIn": "5", "quoteId": "q", "initiator": "manual"},
    ),
    (
        "trading.send",
        {"chainId": 8453, "wallet": WALLET, "token": USDC,
         "recipients": [{"to": OTHER, "amount": "1"}], "initiator": "manual"},
    ),
    (
        "trading.bridge.create",
        {"chainId": 8453, "toChainId": 46630, "token": USDC, "amount": "1", "wallet": WALLET,
         "minOutRaw": "990000", "initiator": "manual"},
    ),
    (
        "trading.dca.create",
        {"chainId": 8453, "token": WETH, "usdPerRun": 10, "everySeconds": 86400,
         "capUsd": 300, "wallet": WALLET},
    ),
    (
        "trading.trigger.create",
        {"chainId": 8453, "kind": "sell", "token": WETH, "direction": "below", "price": 1,
         "amountPct": 50, "wallet": WALLET},
    ),
    (
        "trading.bracket.create",
        {"chainId": 8453, "token": WETH, "takeProfit": 2, "stopLoss": 1, "amountPct": 100,
         "wallet": WALLET},
    ),
    (
        "trading.lp.add",
        {"chainId": 8453, "token": WETH, "quote": USDC, "feePct": "0.3", "usd": 50,
         "range": "pct:20", "wallet": WALLET, "initiator": "manual"},
    ),
    ("trading.lp.add", {"chainId": 8453, "toPosition": "7", "usd": 50, "wallet": WALLET}),
    # A deposit that pins its pool: the token it is laid out around, and the pool's id.
    (
        "trading.lp.add",
        {"chainId": 8453, "token": WETH, "poolId": POOL_ID, "usd": 50, "wallet": WALLET},
    ),
    (
        "trading.lp.add",
        {"chainId": 8453, "target": WETH, "quote": USDC, "feePct": "0.3", "poolId": POOL_ID,
         "usd": 50, "range": "pct:20", "wallet": WALLET},
    ),
    (
        "trading.lp.add",
        {"chainId": 8453, "toPosition": "7", "poolId": POOL_ID, "usd": 50, "wallet": WALLET},
    ),
    (
        "trading.allowances.revoke",
        {"chainId": 8453, "wallet": WALLET, "token": USDC, "spender": OTHER,
         "initiator": "manual"},
    ),
    ("trading.lp.collect", {"chainId": 8453, "tokenId": "7", "initiator": "manual"}),
    ("trading.bracket.fire", {"bracketId": "brk_1", "leg": "tp"}),
    ("trading.bracket.fire", {"bracketId": "brk_1", "leg": "sl"}),
    ("trading.lp.remove", {"chainId": 8453, "tokenId": "7", "pct": 50, "initiator": "manual"}),
)  # fmt: skip


@pytest.mark.parametrize(("method", "params"), _WEB_SHAPES)
def test_what_the_web_console_signs_is_unambiguous(method: str, params: dict[str, Any]) -> None:
    check_unambiguous(method, params)


def test_check_unambiguous() -> None:
    # Shares of a balance and every-wallet are terms, and they are in what was signed.
    check_unambiguous(
        "trading.swap", {"tokenIn": USDC, "tokenOut": WETH, "amountPct": 50, "wallet": WALLET}
    )
    check_unambiguous(
        "trading.swap", {"tokenIn": USDC, "tokenOut": WETH, "amountPct": 50, "wallets": "all"}
    )
    check_unambiguous("trading.unwrap", {"chainId": 8453, "wallet": WALLET})
    # A method with nothing to resolve is left alone.
    check_unambiguous("trading.dca.approve", {"mandateId": "dca_1"})
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous(
            "trading.send",
            {"token": USDC, "wallet": WALLET, "recipients": [{"to": "alice.eth", "amount": "1"}]},
        )
    assert err.value.code == "trading.signed_params_ambiguous"
    with pytest.raises(SignedRequestError):
        check_unambiguous("trading.send", {"token": USDC, "wallet": WALLET, "to": "alice.eth"})


@pytest.mark.parametrize(
    "method",
    [
        "trading.send",
        "trading.bridge.create",
        "trading.dca.create",
        "trading.trigger.create",
        "trading.bracket.create",
        "trading.lp.add",
        "trading.allowances.revoke",
        "trading.unwrap",
    ],
)
def test_wallets_does_not_name_the_wallet_where_it_is_not_read(method: str) -> None:
    for wallets in ("all", [WALLET]):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(method, {"token": USDC, "wallets": wallets})
        assert err.value.code == "trading.signed_params_ambiguous"
        # Not even beside the address it does read.
        with pytest.raises(SignedRequestError):
            check_unambiguous(method, {"token": USDC, "wallet": WALLET, "wallets": wallets})


def test_a_signed_top_up_may_leave_the_wallet_to_the_position() -> None:
    top_up = {"chainId": 8453, "toPosition": "7", "usd": 50}
    # The position's owner pays: there is no other wallet to pick.
    check_unambiguous("trading.lp.add", top_up)
    check_unambiguous("trading.lp.add", {**top_up, "wallet": None})
    # One that is named is still an address, and in the param that is read.
    for wallet in ({"wallet": "main"}, {"wallet": ""}, {"wallets": [WALLET]}, {"wallets": "all"}):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous("trading.lp.add", {**top_up, **wallet})
        assert err.value.code == "trading.signed_params_ambiguous"
    # A new position has no owner yet, and no other method takes a position.
    for method, position in (
        ("trading.lp.add", {}),
        ("trading.lp.add", {"toPosition": None}),
        ("trading.lp.add", {"toPosition": ""}),
        ("trading.unwrap", {"toPosition": "7"}),
        ("trading.send", {"toPosition": "7"}),
    ):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(method, {"chainId": 8453, "token": WETH, "usd": 50, **position})
        assert err.value.code == "trading.signed_params_ambiguous"


def test_a_signed_unwrap_names_its_wallet() -> None:
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous("trading.unwrap", {"chainId": 8453, "amount": "0.1"})
    assert err.value.code == "trading.signed_params_ambiguous"
    with pytest.raises(SignedRequestError):
        check_unambiguous("trading.unwrap", {"chainId": 8453, "wallet": "Main"})


@pytest.mark.parametrize(
    "wallets", ["primary", "All", WALLET, [], ["Main"], [WALLET, "Main"], [WALLET, None], None, 1]
)
def test_a_signed_swap_names_its_wallets_by_address(wallets: Any) -> None:
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous("trading.swap", {"tokenIn": USDC, "tokenOut": WETH, "wallets": wallets})
    assert err.value.code == "trading.signed_params_ambiguous"


def test_a_signed_swap_sends_wallet_or_wallets_not_both() -> None:
    # The handler reads wallets and ignores wallet: what was signed must not show two.
    swap = {"tokenIn": USDC, "tokenOut": WETH, "amountIn": "1"}
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous("trading.swap", {**swap, "wallet": WALLET, "wallets": [OTHER]})
    assert err.value.code == "trading.signed_params_ambiguous"
    check_unambiguous("trading.swap", {**swap, "wallets": [WALLET, OTHER]})


@pytest.mark.parametrize(
    ("method", "params"),
    [
        # Every handler reads chainId and ignores chain.
        ("trading.send", {"chainId": 8453, "chain": "robinhood", "token": USDC, "to": OTHER}),
        ("trading.swap", {"chainId": 8453, "chain": 1, "tokenIn": USDC, "tokenOut": WETH}),
        # A bridge reads toChainId and ignores toChain.
        ("trading.bridge.create", {"chainId": 8453, "toChainId": 46630, "toChain": "base",
                                   "token": USDC}),
        # A send reads recipients and ignores to.
        ("trading.send", {"chainId": 8453, "token": USDC, "to": OTHER,
                          "recipients": [{"to": WALLET, "amount": "1"}]}),
        # A deposit reads token, then target.
        ("trading.lp.add", {"chainId": 8453, "token": WETH, "target": USDC}),
        ("trading.lp.add", {"chainId": 8453, "token": WETH, "target": USDC, "poolId": POOL_ID}),
    ],
)  # fmt: skip
def test_two_spellings_of_one_term_are_refused(method: str, params: dict[str, Any]) -> None:
    signed = {"wallets": [WALLET]} if method == "trading.swap" else {"wallet": WALLET}
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous(method, {**params, **signed})
    assert err.value.code == "trading.signed_params_ambiguous"


@pytest.mark.parametrize(
    ("method", "params"),
    [
        # The handler reads chainId whenever the key is there, even empty.
        ("trading.send", {"chainId": None, "chain": 8453, "token": USDC, "to": OTHER}),
        ("trading.send", {"chainId": "", "chain": 8453, "token": USDC, "to": OTHER}),
        ("trading.bridge.create", {"chainId": 8453, "toChainId": None, "toChain": 46630,
                                   "token": USDC}),
    ],
)  # fmt: skip
def test_an_empty_spelling_beside_the_other_is_refused(method: str, params: dict[str, Any]) -> None:
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous(method, {**params, "wallet": WALLET})
    assert err.value.code == "trading.signed_params_ambiguous"


@pytest.mark.parametrize("wallets", [[WALLET, WALLET], [WALLET, WALLET.upper().replace("X", "x")]])
def test_a_signed_swap_names_each_wallet_once(wallets: list[str]) -> None:
    # The engine sells once per wallet; the sheet would count the repeat.
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous("trading.swap", {"tokenIn": USDC, "tokenOut": WETH, "wallets": wallets})
    assert err.value.code == "trading.signed_params_ambiguous"


def test_an_address_is_the_whole_value() -> None:
    for name, value in (
        ("wallet", WALLET + "\n"),
        ("token", USDC + "\n"),
        ("wallet", WALLET + " "),
    ):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous("trading.send", {"wallet": WALLET, "token": USDC, "to": OTHER,
                                               name: value})  # fmt: skip
        assert err.value.code == "trading.signed_params_ambiguous"


def test_a_signed_deposit_names_its_pool_by_address_under_any_spelling() -> None:
    for name in ("target", "poolId"):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(
                "trading.lp.add", {"chainId": 8453, name: "WETH/USDC", "wallet": WALLET}
            )
        assert err.value.code == "trading.signed_params_ambiguous"


@pytest.mark.parametrize(
    "pool_id",
    [
        "0x" + "ab" * 31,  # short
        "0x" + "ab" * 33,  # long
        "0x" + "zz" * 32,  # not hex
        "ab" * 32,  # no 0x
        "0X" + "ab" * 32,
        POOL_ID + "\n",
        " " + POOL_ID,
        WETH,  # an address is a token, not a pool
        "WETH/USDC",
        "",
        7,
        True,
        [POOL_ID],
        {"id": POOL_ID},
    ],
)
def test_a_signed_deposit_pins_its_pool_by_a_whole_pool_id(pool_id: Any) -> None:
    for beside in ({"token": WETH}, {"target": WETH}, {"toPosition": "7"}):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(
                "trading.lp.add",
                {"chainId": 8453, "poolId": pool_id, "usd": 5, "wallet": WALLET, **beside},
            )
        assert err.value.code == "trading.signed_params_ambiguous"


def test_a_signed_deposit_that_pins_a_pool_names_its_token_too() -> None:
    # Alone, the id is read as the target and the engine picks which of the
    # pool's two tokens the amounts and the range are of.
    for token in ({}, {"token": None}, {"token": None, "target": None}):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(
                "trading.lp.add",
                {"chainId": 8453, "poolId": POOL_ID, "usd": 5, "wallet": WALLET, **token},
            )
        assert err.value.code == "trading.signed_params_ambiguous"
        assert "params.token" in str(err.value)
    # A position has its pool already; a null id is no id.
    check_unambiguous(
        "trading.lp.add",
        {"chainId": 8453, "toPosition": 7, "poolId": POOL_ID, "usd": 5, "wallet": WALLET},
    )
    check_unambiguous(
        "trading.lp.add", {"chainId": 8453, "token": WETH, "poolId": None, "wallet": WALLET}
    )


def test_a_pool_id_names_nothing_but_a_deposits_pool() -> None:
    # Where a token or a counterparty is read, 32 bytes are still not an address.
    for name in ("token", "target", "quote"):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(
                "trading.lp.add", {"chainId": 8453, name: POOL_ID, "usd": 5, "wallet": WALLET}
            )
        assert err.value.code == "trading.signed_params_ambiguous"
    for method, params in (
        ("trading.send", {"token": POOL_ID, "to": OTHER}),
        ("trading.send", {"token": USDC, "to": POOL_ID}),
        ("trading.swap", {"tokenIn": POOL_ID, "tokenOut": WETH}),
        ("trading.bridge.create", {"token": POOL_ID}),
        ("trading.dca.create", {"token": WETH, "quote": POOL_ID}),
        ("trading.trigger.create", {"token": POOL_ID}),
        ("trading.bracket.create", {"token": POOL_ID}),
        ("trading.allowances.revoke", {"token": USDC, "spender": POOL_ID}),
    ):
        signed = {"wallets": [WALLET]} if method == "trading.swap" else {"wallet": WALLET}
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous(method, {"chainId": 8453, **params, **signed})
        assert err.value.code == "trading.signed_params_ambiguous", method


def test_a_signed_bridge_carries_no_recipient() -> None:
    # A bridge lands in the same wallet: a "to" would be a term nobody keeps.
    with pytest.raises(SignedRequestError) as err:
        check_unambiguous(
            "trading.bridge.create",
            {"chainId": 8453, "toChainId": 46630, "token": USDC, "wallet": WALLET, "to": OTHER},
        )
    assert err.value.code == "trading.signed_params_ambiguous"


# ── Secrets stay outside what is signed ──────────────────────────────────────


async def test_a_password_inside_the_signed_params_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    await _funded(ctx, stack)
    await call("wallet.lock", {}, ctx)
    request = device.envelope("wallet.unlock", {"password": PASSWORD})
    res = await call("wallet.unlock", request, device.ctx)
    assert res.ok is False and res.error.code == "device.secret_in_signed_params"
    assert (await call("wallet.status", {}, ctx)).payload["unlocked"] is False
    assert _approvals(stack) == []
    # At any depth: nested, it is hashed just the same.
    for nested in (
        {"options": {"password": PASSWORD}},
        {"wallets": [{"address": "0x" + "1" * 40, "privateKey": "0x" + "2" * 64}]},
    ):
        res = await call("wallet.unlock", device.envelope("wallet.unlock", nested), device.ctx)
        assert res.ok is False and res.error.code == "device.secret_in_signed_params", nested
    assert _approvals(stack) == []
    # And nothing but a password or key goes in the unsigned block.
    request = device.envelope("wallet.unlock", {}, secrets={"mandateId": "dca_1"})
    res = await call("wallet.unlock", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"


async def test_a_signed_unlock_leaves_no_trace_of_the_password(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _funded(ctx, stack)
    await call("wallet.lock", {}, ctx)
    request = device.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    with structlog.testing.capture_logs() as logs, caplog.at_level(0):
        res = await call("wallet.unlock", request, device.ctx)
    assert res.ok, res.error
    assert res.payload == {"unlocked": True}

    # What a guess could be tested against offline: the password itself, its
    # hash, and the hash of the params a careless client would have signed.
    framed = json.dumps({"password": PASSWORD}, separators=(",", ":"))
    forbidden = [
        PASSWORD,
        hashlib.sha256(PASSWORD.encode()).hexdigest(),
        hashlib.sha256(framed.encode()).hexdigest(),
    ]
    (row,) = _approvals(stack)
    assert row["method"] == "wallet.unlock"
    # What was signed is the empty params: the same hash for every password.
    assert row["digest"] == hashlib.sha256(b"{}").hexdigest()
    # The statement commits to the password under a salt that is kept nowhere.
    salt = request["signed"]["secretsSalt"]
    assert json.loads(row["statement"])["secretsHash"] == signing.secrets_hash(
        base64.urlsafe_b64decode(salt + "=" * (-len(salt) % 4)), {"password": PASSWORD}
    )
    forbidden += [salt, signing.secrets_hash(bytes(32), {"password": PASSWORD})]
    haystack = json.dumps(row) + repr(logs) + caplog.text
    for needle in forbidden:
        assert needle not in haystack
    assert "password" not in SECRET_PARAMS - {"password"} and "password" in SECRET_PARAMS


async def test_a_key_export_from_a_device_is_signed_with_the_password_beside_it(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    address = await _funded(ctx, stack)
    params = {"address": address, "format": "privateKey"}
    unsigned = await call("wallet.export", {**params, "password": PASSWORD}, device.ctx)
    assert unsigned.ok is False and unsigned.error.code == "device.signature_required"
    request = device.envelope("wallet.export", params, secrets={"password": PASSWORD})
    res = await call("wallet.export", request, device.ctx)
    assert res.ok, res.error
    (row,) = _approvals(stack)
    assert (row["subject_kind"], row["subject_id"]) == ("wallet", address)


# ── The secrets beside the signature ─────────────────────────────────────────


def _swapped(signed: dict[str, Any]) -> None:
    signed["secrets"]["newPassword"] = "a password nobody confirmed"


def _added(signed: dict[str, Any]) -> None:
    signed["secrets"]["privateKey"] = "0x" + "33" * 32


def _removed(signed: dict[str, Any]) -> None:
    del signed["secrets"]["newPassword"]


def _dropped(signed: dict[str, Any]) -> None:
    del signed["secrets"]


def _exchanged(signed: dict[str, Any]) -> None:
    held = signed["secrets"]
    held["password"], held["newPassword"] = held["newPassword"], held["password"]


def _resalted(signed: dict[str, Any]) -> None:
    # Another drawn salt: the binding refuses it, not the check on its form.
    signed["secretsSalt"] = _b64url(bytes(range(signing.SECRETS_SALT_BYTES)))


def _unsalted(signed: dict[str, Any]) -> None:
    del signed["secretsSalt"]


@pytest.mark.parametrize(
    "change", [_swapped, _added, _removed, _dropped, _exchanged, _resalted, _unsalted]
)
async def test_a_secret_changed_after_signing_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    change: Callable[[dict[str, Any]], None],
) -> None:
    """The statement commits to ``signed.secrets``: what relays the envelope cannot rewrite it."""
    await _funded(ctx, stack)
    secrets = {"password": PASSWORD, "newPassword": "the password the owner chose"}
    request = device.envelope("wallet.changePassword", {}, secrets=secrets)
    change(request["signed"])
    res = await call("wallet.changePassword", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid", change.__name__
    assert _approvals(stack) == []
    # The vault still opens with the password it had.
    await call("wallet.lock", {}, ctx)
    assert (await call("wallet.unlock", {"password": PASSWORD}, ctx)).ok


async def test_a_secret_cannot_be_added_to_a_request_signed_without_one(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    await _funded(ctx, stack)
    params = {"label": "Imported"}
    request = device.envelope("wallet.import", params)
    request["signed"]["secrets"] = {"privateKey": "0x" + "55" * 32}
    res = await call("wallet.import", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    # Nor an empty block's commitment pass for another empty-looking one.
    request = device.envelope("wallet.import", params, secrets={"privateKey": "0x" + "55" * 32})
    request["signed"]["secrets"] = {"privateKey": "0x" + "66" * 32}
    res = await call("wallet.import", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert _approvals(stack) == []


async def test_a_reordered_key_list_is_another_request(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    """A list's order is part of it; the order of names in the object is not."""
    await _funded(ctx, stack)
    keys = ["0x" + "55" * 32, "0x" + "66" * 32]
    request = device.envelope("wallet.importBatch", {}, secrets={"privateKeys": keys})
    request["signed"]["secrets"]["privateKeys"] = keys[::-1]
    res = await call("wallet.importBatch", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"

    secrets = {"password": PASSWORD, "newPassword": "the password the owner chose"}
    request = device.envelope("wallet.changePassword", {}, secrets=secrets)
    request["signed"]["secrets"] = dict(reversed(list(secrets.items())))
    res = await call("wallet.changePassword", request, device.ctx)
    assert res.ok, res.error


async def test_a_statement_without_secrets_hash_is_refused_with_a_word_on_why(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    """The form a client signed before ``secretsHash`` is not taken, from any device."""
    await _funded(ctx, stack)
    await call("wallet.lock", {}, ctx)
    request = device.envelope(
        "wallet.unlock", {}, secrets={"password": PASSWORD}, omit=("secretsHash",)
    )
    res = await call("wallet.unlock", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert "secretsHash" in res.error.message and "Update" in res.error.message
    # Without a salt either, as such a client sends it: told the same.
    request = device.envelope("wallet.unlock", {}, omit=("secretsHash",))
    del request["signed"]["secretsSalt"]
    res = await call("wallet.unlock", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert "secretsHash" in res.error.message and "Update" in res.error.message
    assert _approvals(stack) == []


@pytest.mark.parametrize("byte", [0, 0x5A, 0xFF])
async def test_a_salt_of_one_byte_repeated_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
    byte: int,
) -> None:
    """A constant salt would make the stored commitment a way to test guesses."""
    await _funded(ctx, stack)
    await call("wallet.lock", {}, ctx)
    salt = bytes([byte]) * signing.SECRETS_SALT_BYTES
    request = device.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    claims = json.loads(request["signed"]["statement"])
    # Committed under that salt and signed as such: only its form is wrong.
    claims["secretsHash"] = signing.secrets_hash(salt, {"password": PASSWORD})
    statement = json.dumps(claims, separators=(",", ":"))
    request["signed"]["statement"] = statement
    request["signed"]["signature"] = device.key.sign(request_message(statement))
    request["signed"]["secretsSalt"] = _b64url(salt)
    res = await call("wallet.unlock", request, device.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert "secretsSalt" in res.error.message
    assert _approvals(stack) == []
    # The same request under a drawn salt is taken.
    request = device.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    assert (await call("wallet.unlock", request, device.ctx)).ok


#: One commitment, built by hand: the TypeScript signer's tests assert the same
#: bytes and hash (``frontend/src/lib/secrets-commitment.test.ts``).
VECTOR_SALT = bytes(range(32))
VECTOR_SECRETS: dict[str, Any] = {
    "privateKeys": ["0xaa", "0xbb"],
    "password": "correct horse",
    "value": "caf\u00e9 \u2713",
}
VECTOR_HASH = "1a08dd6b06507420d44bfbe40b6cd2c0a9e0fa06627c11f52015c238745f4a45"
VECTOR_EMPTY_HASH = "1a7591118677f18dfad69181d778bd510b29704fcc4ad142a3c4b1546bb34494"


def test_the_secrets_commitment_is_a_fixed_encoding() -> None:
    def field(text: str) -> bytes:
        data = text.encode("utf-8")
        return len(data).to_bytes(4, "big") + data

    expected = (
        b"agentos/device-request-secrets/v1\x00"
        + VECTOR_SALT
        + (3).to_bytes(4, "big")
        + field("password")
        + b"\x00"
        + field("correct horse")
        + field("privateKeys")
        + b"\x01"
        + (2).to_bytes(4, "big")
        + field("0xaa")
        + field("0xbb")
        + field("value")
        + b"\x00"
        + field("caf\u00e9 \u2713")
    )
    assert signing.secrets_message(VECTOR_SALT, VECTOR_SECRETS) == expected
    assert signing.secrets_hash(VECTOR_SALT, VECTOR_SECRETS) == VECTOR_HASH
    assert signing.secrets_hash(VECTOR_SALT, {}) == VECTOR_EMPTY_HASH
    # A string is not the list of that one string, and the salt is in it.
    assert signing.secrets_hash(VECTOR_SALT, {"password": "x"}) != signing.secrets_hash(
        VECTOR_SALT, {"password": ["x"]}
    )
    assert signing.secrets_hash(bytes(32), VECTOR_SECRETS) != VECTOR_HASH
    with pytest.raises(SignedRequestError):
        signing.secrets_message(bytes(16), {})


def test_the_secrets_commitment_refuses_a_lone_surrogate() -> None:
    """No UTF-8 spells one; the TypeScript signer refuses the same values."""
    for lone in ("\ud800", "a\udc00", "\udbff\ud800"):
        for secrets in ({"password": lone}, {"privateKeys": ["0xaa", lone]}):
            with pytest.raises(SignedRequestError, match="not valid UTF-8"):
                signing.secrets_message(VECTOR_SALT, secrets)
    # U+FFFD typed as itself is text.
    signing.secrets_message(VECTOR_SALT, {"password": "\ufffd"})


# ── Challenges ───────────────────────────────────────────────────────────────


def test_a_challenge_belongs_to_one_device_and_one_method() -> None:
    clock = _Clock()
    store = ChallengeStore(clock_ms=clock)
    nonce, expires_at = store.mint("dev-a", "trading.dca.approve")
    assert expires_at == clock.now + CHALLENGE_TTL_MS
    assert store.spend(nonce, "dev-b", "trading.dca.approve", expires_at) is False
    assert store.spend(nonce, "dev-a", "trading.dca.resume", expires_at) is False
    assert store.spend(nonce, "dev-a", "trading.dca.approve", expires_at + 1) is False
    # None of those used it up.
    assert store.spend(nonce, "dev-a", "trading.dca.approve", expires_at) is True
    assert store.spend(nonce, "dev-a", "trading.dca.approve", expires_at) is False
    for bad in (None, "", 7, "x" * 200):
        assert store.spend(bad, "dev-a", "trading.dca.approve", expires_at) is False


def test_challenges_are_bounded_and_die_with_their_device() -> None:
    store = ChallengeStore(clock_ms=_Clock())
    minted = [store.mint("dev-a", "m") for _ in range(signing.MAX_CHALLENGES_PER_DEVICE + 3)]
    other = store.mint("dev-b", "m")
    # The oldest of a device's were dropped to make room; the newest work.
    assert store.spend(minted[0][0], "dev-a", "m", minted[0][1]) is False
    assert store.spend(minted[-1][0], "dev-a", "m", minted[-1][1]) is True
    store.forget_device("dev-a")
    assert store.spend(minted[-2][0], "dev-a", "m", minted[-2][1]) is False
    assert store.spend(other[0], "dev-b", "m", other[1]) is True


async def test_devices_challenge_is_for_a_paired_devices_connection(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    res = await call("devices.challenge", {"method": "trading.dca.approve"}, device.ctx)
    assert res.ok, res.error
    assert res.payload["gatewayId"] == device.registry.gateway_id()
    assert res.payload["deviceId"] == device.id
    assert res.payload["method"] == "trading.dca.approve"
    assert res.payload["expiresAt"] == device.clock.now + CHALLENGE_TTL_MS
    assert len(res.payload["nonce"]) >= 24
    # The statement form it takes, so a client can tell an older gateway.
    assert res.payload["statementVersion"] == signing.STATEMENT_VERSION == 2

    unknown = await call("devices.challenge", {"method": "no.such.method"}, device.ctx)
    assert unknown.ok is False and unknown.error.code == "INVALID_REQUEST"
    local = await call("devices.challenge", {"method": "trading.dca.approve"}, ctx)
    assert local.ok is False and local.error.code == "devices.proof_required"
    agent = await call(
        "devices.challenge", {"method": "trading.dca.approve"}, _agent_ctx(stack, "agent:x:y:1")
    )
    assert agent.ok is False


async def test_the_nonce_from_devices_challenge_signs_the_request(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    """The flow a client runs: ask for a nonce, build the statement from the answer, sign."""
    mandate = await _proposed(ctx, stack)
    method = "trading.dca.approve"
    challenge = (await call("devices.challenge", {"method": method}, device.ctx)).payload
    assert challenge["statementVersion"] == 2
    salt = os.urandom(signing.SECRETS_SALT_BYTES)
    text = json.dumps(
        {"mandateId": mandate["id"], "approvalDigest": mandate["approval"]["digest"]},
        separators=(",", ":"),
    )
    statement = json.dumps(
        {
            "gatewayId": challenge["gatewayId"],
            "deviceId": challenge["deviceId"],
            "method": method,
            "paramsHash": hashlib.sha256(text.encode()).hexdigest(),
            "secretsHash": signing.secrets_hash(salt, {}),
            "nonce": challenge["nonce"],
            "expiresAt": challenge["expiresAt"],
        }
    )
    signed = {
        "params": text,
        "statement": statement,
        "signature": device.key.sign(request_message(statement)),
        "secretsSalt": _b64url(salt),
    }
    res = await call(method, {"signed": signed}, device.ctx)
    assert res.ok, res.error


# ── Pairing and the mode ─────────────────────────────────────────────────────


async def test_a_device_pairs_another_one_only_with_a_signed_request(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    device: Device,
) -> None:
    await _funded(ctx, stack)
    unsigned = await call("devices.pair.mint", {"label": "phone"}, device.ctx)
    assert unsigned.ok is False and unsigned.error.code == "device.signature_required"
    request = device.envelope("devices.pair.mint", {"label": "phone"})
    res = await call("devices.pair.mint", request, device.ctx)
    assert res.ok, res.error
    assert len(res.payload["code"]) == 8
    (row,) = _approvals(stack)
    assert row["method"] == "devices.pair.mint"


def test_the_short_list_is_what_a_device_signs() -> None:
    table = DEVICE_METHOD_CLASSES["device"]
    assert table["devices.challenge"] == "session"
    assert table["devices.revoke"] == "session"
    for method in signing.DIGEST_REQUIRED:
        assert table[method] == "signed", method


def test_who_may_stop_requiring_devices() -> None:
    required = GatewayConfig(auth=AuthConfig(devices=DevicesConfig(mode="required")))
    off = GatewayConfig()

    def conn(via: str | None, signed: Any = None, local: bool | None = True) -> Any:
        return SimpleNamespace(access=SimpleNamespace(operator_via=via, local=local), signed=signed)

    def refused(caller: Any) -> str:
        with pytest.raises(RpcHandlerError) as err:
            require_signature_to_stop_requiring_devices(caller, required, off)
        return err.value.code

    # A paired device: only with a signed request.
    assert refused(conn("device")) == "device.signature_required"
    assert refused(conn("device_session")) == "device.signature_required"
    require_signature_to_stop_requiring_devices(conn("device", signed=object()), required, off)
    # The operator on the gateway's own machine: the app that spawned it, or
    # the operator file or a console proof from that machine itself.
    require_signature_to_stop_requiring_devices(conn("desktop", local=None), required, off)
    for via in ("file", "proof"):
        require_signature_to_stop_requiring_devices(conn(via), required, off)
        for local in (False, None):
            assert refused(conn(via, local=local)) == "devices.operator_required", (via, local)
    # A connection that proved no operator, wherever it is, and a kind of
    # proof nobody has listed here.
    for via in (None, "remote", "token"):
        assert refused(conn(via)) == "devices.operator_required", via
    assert refused(conn(None, signed=object())) == "devices.operator_required"
    # Every write that leaves the mode on, or turns it on, is nobody's business here.
    for via in ("device", None, "file"):
        require_signature_to_stop_requiring_devices(conn(via, local=False), required, required)
        require_signature_to_stop_requiring_devices(conn(via, local=False), off, required)
        require_signature_to_stop_requiring_devices(conn(via, local=False), off, off)
    # The gateway's own code has no connection to ask.
    require_signature_to_stop_requiring_devices(None, required, off)
    require_signature_to_stop_requiring_devices(SimpleNamespace(), required, off)


def test_a_request_signed_by_the_desktop_app_verifies() -> None:
    """A vector from ``node:crypto``, as ``desktop/src/main/device-key.ts`` signs a request:
    the statement is ``JSON.stringify`` output, the signature ``r || s``."""
    from agentos.gateway.devices import verify_p256

    pubkey = base64.urlsafe_b64decode(
        "BOljYIHOTLsVHVrzcyUlX_0OwEr0IZKdmTyqAlLLNHiJcR1t9_fa1nUgG_u1XWy1q_cT_HnBlheHGsUuBXn1FTU="
    )
    params = (
        '{"mandateId":"dca_interop","approvalDigest":'
        '"abababababababababababababababababababababababababababababababab"}'
    )
    statement = (
        '{"gatewayId":"gw-interop","deviceId":"80c98d8ca6417d91","method":"trading.dca.approve",'
        '"paramsHash":"ba4bfe55624685661890e01287312c04a621e4635575a47590f3094fc73ad822",'
        '"nonce":"nonce-interop","expiresAt":1900000000000}'
    )
    signature = base64.urlsafe_b64decode(
        "X7KOiB1zE1VWgirctUsXAHf9DP4o2YqVReYT0F0wAhKRdc_pclALzCNn4pspZKJzL2kCdcSX-KyjVeeQA8JK2w=="
    )
    assert verify_p256(pubkey, request_message(statement), signature)
    assert not verify_p256(pubkey, request_message(statement + " "), signature)
    claims = signing.strict_json_object(statement)
    assert claims["paramsHash"] == hashlib.sha256(params.encode("utf-8")).hexdigest()
    assert claims["deviceId"] == hashlib.sha256(pubkey).hexdigest()[:16]
    assert signing.strict_json_object(params)["mandateId"] == "dca_interop"


def test_the_desktop_app_signs_up_front_exactly_what_a_device_must_sign() -> None:
    """``DEVICE_SIGNED_METHODS`` (desktop) is the gateway's ``signed`` class, name for name."""
    import re

    source = (
        Path(__file__).parents[2] / "desktop/src/renderer/src/lib/signed-request.ts"
    ).read_text(encoding="utf-8")
    block = re.search(r"DEVICE_SIGNED_METHODS[^=]*= new Set\(\[(.*?)\]\)", source, re.S)
    assert block is not None
    desktop = set(re.findall(r"'([^']+)'", block.group(1)))
    gateway = {m for m, c in DEVICE_METHOD_CLASSES["device"].items() if c == "signed"}
    assert desktop == gateway
    secrets = re.search(r"SECRET_PARAMS = \[(.*?)\]", source, re.S)
    assert secrets is not None
    assert set(re.findall(r"'([^']+)'", secrets.group(1))) == set(signing.SECRET_PARAMS)


def test_a_signed_bracket_fire_names_its_leg() -> None:
    # Without one the engine fires the leg nearest the price at that moment.
    for leg in ({}, {"leg": None}):
        with pytest.raises(SignedRequestError) as err:
            check_unambiguous("trading.bracket.fire", {"bracketId": "brk_1", **leg})
        assert err.value.code == "trading.signed_params_ambiguous"
        assert "params.leg" in str(err.value)
