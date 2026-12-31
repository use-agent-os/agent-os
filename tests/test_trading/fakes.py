"""Offline doubles for every network dependency of ``agentos.trading``.

One ``httpx.MockTransport`` routes by host: JSON-RPC nodes, the AgentOS
Aggregator, the Uniswap Trading API, DexScreener, CoinGecko and
GeckoTerminal. Tests configure the fakes and assert on what was requested.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx

from agentos.trading.aggregator import ALLOWANCE_HOLDER
from agentos.trading.aggregator import NATIVE_SENTINEL as AGG_NATIVE
from agentos.trading.chains import MULTICALL3
from agentos.trading.evm import (
    APPROVAL_TOPIC,
    SEL_AGGREGATE3,
    SEL_ALLOWANCE,
    SEL_APPROVE,
    SEL_BALANCE_OF,
    SEL_DECIMALS,
    SEL_NAME,
    SEL_SYMBOL,
    SEL_TRANSFER,
    TRANSFER_TOPIC,
    pad_address,
    pad_uint,
)

WALLET = "0x1111111111111111111111111111111111111111"
OTHER = "0x2222222222222222222222222222222222222222"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
WETH = "0x4200000000000000000000000000000000000006"
AAPL = "0xaaaa000000000000000000000000000000000001"
#: Uniswap's Trading API proxy — where its swaps are sent in the no-Permit2 flow.
ROUTER = "0x0000000085e102724e78ecd2f45dc9ca239affad"
#: The Universal Router pinned for Base (``uniswap.UNIVERSAL_ROUTERS``).
UNIVERSAL_ROUTER = "0x6ff5693b99212da76ad316178a184ab56d299b43"
#: Every contract a fake node should treat as "a swap landed here".
SWAP_TARGETS: frozenset[str] = frozenset({ROUTER, UNIVERSAL_ROUTER, ALLOWANCE_HOLDER})


def approve_calldata(spender: str, amount: int) -> str:
    """``approve(spender, amount)`` as the Trading API's check_approval returns it."""
    return SEL_APPROVE + pad_address(spender) + pad_uint(amount)


def _enc_uint(value: int) -> str:
    return "0x" + format(value, "x").rjust(64, "0")


def _enc_string(text: str) -> str:
    raw = text.encode()
    body = (
        (32).to_bytes(32, "big")
        + len(raw).to_bytes(32, "big")
        + raw.ljust((len(raw) + 31) // 32 * 32, b"\x00")
    )
    return "0x" + body.hex()


def transfer_log(
    *,
    tx_hash: str,
    log_index: int,
    block: int,
    token: str,
    sender: str,
    recipient: str,
    amount: int,
) -> dict[str, Any]:
    return {
        "address": token,
        "topics": [TRANSFER_TOPIC, "0x" + pad_address(sender), "0x" + pad_address(recipient)],
        "data": _enc_uint(amount),
        "blockNumber": hex(block),
        "transactionHash": tx_hash,
        "logIndex": hex(log_index),
    }


def approval_log(
    *,
    tx_hash: str,
    log_index: int,
    block: int,
    token: str,
    owner: str,
    spender: str,
    amount: int,
) -> dict[str, Any]:
    return {
        "address": token,
        "topics": [APPROVAL_TOPIC, "0x" + pad_address(owner), "0x" + pad_address(spender)],
        "data": _enc_uint(amount),
        "blockNumber": hex(block),
        "transactionHash": tx_hash,
        "logIndex": hex(log_index),
    }


@dataclass
class FakeChain:
    chain_id: int
    block: int = 1_000
    native: dict[str, int] = field(default_factory=dict)
    erc20: dict[str, dict[str, int]] = field(default_factory=dict)
    tokens: dict[str, tuple[str, str, int]] = field(default_factory=dict)
    logs: list[dict[str, Any]] = field(default_factory=list)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: ``eth_getTransactionByHash`` answers, keyed by lowercase hash.
    transactions: dict[str, dict[str, Any]] = field(default_factory=dict)
    nonces: dict[str, int] = field(default_factory=dict)
    sent: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    # Raise a JSON-RPC error for eth_getLogs spans wider than this (forces chunk halving).
    max_log_span: int | None = None
    on_send: Callable[[str], str] | None = None
    #: ``"token:owner:spender" -> amount``, as ``approve`` leaves it.
    allowances: dict[str, int] = field(default_factory=dict)
    #: Answer eth_getBalance per (address, block) instead of from ``native``.
    #: Lets a test play a load-balanced node whose "latest" is a block behind.
    balance_at: Callable[[str, str], int] | None = None
    batch_supported: bool = True
    block_timestamps: dict[int, int] = field(default_factory=dict)
    fee_history: bool = True
    #: What ``eth_feeHistory`` reports: the latest base fee, and one 50th
    #: percentile reward per block (the engine takes their median).
    base_fee: int = 10**8
    fee_rewards: list[int] = field(default_factory=lambda: [10**6])
    revert_calls: bool = False
    # Tokens whose ``balanceOf`` the node refuses (per-item batch failure).
    fail_balance_of: set[str] = field(default_factory=set)
    #: Tokens whose own contract reverts ``balanceOf``, on a node that is fine.
    revert_balance_of: set[str] = field(default_factory=set)
    #: Tokens whose symbol, name and decimals the node fails to read (it is busy).
    fail_metadata: set[str] = field(default_factory=set)
    #: Whether Multicall3 is deployed; without it a call to its address answers ``0x``.
    multicall_deployed: bool = True
    #: Tokens whose ``balanceOf`` answers no data at all, as a call to no contract does.
    answers_empty: set[str] = field(default_factory=set)
    # JSON-RPC methods that fail outright (a node outage for that method).
    fail_methods: set[str] = field(default_factory=set)
    #: Receipts as the sealed block has them, keyed by lowercase hash: until
    #: the head is past the receipt's block, ``receipts`` answers instead
    #: (Base's flashblock preconfirmation, whose ``l1Fee`` is provisional).
    sealed: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Blocks the head moves on every ``eth_blockNumber`` (0 = a still chain).
    head_step: int = 0
    _seq: int = 0

    def set_native(self, address: str, wei: int) -> None:
        self.native[address.lower()] = wei

    def set_erc20(self, token: str, address: str, raw: int) -> None:
        self.erc20.setdefault(token.lower(), {})[address.lower()] = raw

    @staticmethod
    def _allowance_key(token: str, owner: str, spender: str) -> str:
        return f"{token.lower()}:{owner.lower()}:{spender.lower()}"

    def set_allowance(self, token: str, owner: str, spender: str, amount: int) -> None:
        self.allowances[self._allowance_key(token, owner, spender)] = amount

    def get_allowance(self, token: str, owner: str, spender: str) -> int:
        return self.allowances.get(self._allowance_key(token, owner, spender), 0)

    def apply_approve(self, owner: str, tx: dict[str, Any]) -> bool:
        """Record what an ``approve(spender, amount)`` calldata grants."""
        data = str(tx.get("data") or "")
        if not data.startswith(SEL_APPROVE) or len(data) < 138:
            return False
        self.set_allowance(
            str(tx.get("to") or ""), owner, "0x" + data[10:74][-40:], int(data[74:138], 16)
        )
        return True

    def apply_transfer(self, sender: str, tx: dict[str, Any]) -> tuple[str, int] | None:
        """Move what a ``transfer(to, amount)`` calldata says; ``(recipient, amount)`` or None."""
        data = str(tx.get("data") or "")
        if not data.startswith(SEL_TRANSFER) or len(data) < 138:
            return None
        token = str(tx.get("to") or "").lower()
        recipient = "0x" + data[10:74][-40:]
        amount = int(data[74:138], 16)
        self.set_erc20(token, sender, self.get_erc20(token, sender) - amount)
        self.set_erc20(token, recipient, self.get_erc20(token, recipient) + amount)
        return recipient, amount

    def record_transaction(self, tx_hash: str, tx: dict[str, Any]) -> None:
        """Remember a signed tx so ``eth_getTransactionByHash`` can answer for it."""
        self.transactions[tx_hash.lower()] = {
            "hash": tx_hash,
            "from": str(tx.get("from") or ""),
            "to": str(tx.get("to") or ""),
            "input": str(tx.get("data") or "0x"),
            "value": hex(int(tx.get("value") or 0)),
            "nonce": hex(int(tx.get("nonce") or 0)),
        }

    def get_erc20(self, token: str, address: str) -> int:
        return self.erc20.get(token.lower(), {}).get(address.lower(), 0)

    def add_transfer(
        self,
        *,
        token: str,
        sender: str,
        recipient: str,
        amount: int,
        block: int | None = None,
        tx_hash: str | None = None,
        log_index: int = 0,
    ) -> str:
        self._seq += 1
        tx_hash = tx_hash or ("0x" + format(self._seq, "x").rjust(64, "0"))
        block = block if block is not None else self.block
        self.logs.append(
            transfer_log(
                tx_hash=tx_hash,
                log_index=log_index,
                block=block,
                token=token.lower(),
                sender=sender.lower(),
                recipient=recipient.lower(),
                amount=amount,
            )
        )
        return tx_hash

    def _error(self, req_id: Any, message: str, code: int = -32000) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def handle_one(self, req: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(req)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or []
        try:
            result = self._dispatch(str(method), params)
        except _RpcFailError as exc:
            return self._error(req_id, str(exc), exc.code)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _dispatch(self, method: str, params: list[Any]) -> Any:
        if method in self.fail_methods:
            raise _RpcFailError("node unavailable", -32603)
        if method == "eth_chainId":
            return hex(self.chain_id)
        if method == "eth_blockNumber":
            self.block += self.head_step
            return hex(self.block)
        if method == "eth_getBalance":
            address = str(params[0]).lower()
            block = str(params[1]) if len(params) > 1 else "latest"
            if self.balance_at is not None:
                return hex(self.balance_at(address, block))
            return hex(self.native.get(address, 0))
        if method == "eth_getBlockByNumber":
            number = int(str(params[0]), 16) if str(params[0]).startswith("0x") else self.block
            ts = self.block_timestamps.get(number, 1_700_000_000 + number * 2)
            return {"number": hex(number), "timestamp": hex(ts)}
        if method == "eth_call":
            return self._eth_call(params[0])
        if method == "eth_getLogs":
            return self._get_logs(params[0])
        if method == "eth_getTransactionCount":
            return hex(self.nonces.get(str(params[0]).lower(), 0))
        if method == "eth_estimateGas":
            if self.revert_calls:
                raise _RpcFailError("execution reverted")
            return hex(150_000)
        if method == "eth_feeHistory":
            if not self.fee_history:
                raise _RpcFailError("method not supported", -32601)
            return {
                "baseFeePerGas": [hex(self.base_fee)] * (len(self.fee_rewards) + 1),
                "reward": [[hex(r)] for r in self.fee_rewards],
            }
        if method == "eth_gasPrice":
            return hex(2 * self.base_fee)
        if method == "eth_sendRawTransaction":
            raw = str(params[0])
            self.sent.append(raw)
            if self.on_send is not None:
                return self.on_send(raw)
            self._seq += 1
            return "0x" + format(0xABC000 + self._seq, "x").rjust(64, "0")
        if method == "eth_getTransactionReceipt":
            key = str(params[0]).lower()
            final = self.sealed.get(key)
            if final is not None and self.block > int(str(final["blockNumber"]), 16):
                return final
            return self.receipts.get(key)
        if method == "eth_getTransactionByHash":
            return self.transactions.get(str(params[0]).lower())
        if method == "eth_getCode":
            # A node reports bytecode only where a contract actually is. The
            # fake has to as well, or nothing can test "not on this chain".
            address = str(params[0]).lower()
            known = address in self.tokens or address in self.erc20 or address in self.native
            return "0x6000" if known else "0x"
        raise _RpcFailError(f"unknown method {method}", -32601)

    def _eth_call(self, tx: dict[str, Any]) -> str:
        if self.revert_calls and tx.get("from"):
            raise _RpcFailError("execution reverted")
        to = str(tx.get("to") or "").lower()
        data = str(tx.get("data") or "")
        selector = data[:10]
        if selector == SEL_AGGREGATE3 and to == MULTICALL3.lower():
            return self._aggregate3(data) if self.multicall_deployed else "0x"
        if selector == SEL_BALANCE_OF:
            if to in {t.lower() for t in self.fail_balance_of}:
                raise _RpcFailError("execution timeout", -32000)
            if to in {t.lower() for t in self.revert_balance_of}:
                raise _RpcFailError("execution reverted", 3)
            if to in {t.lower() for t in self.answers_empty}:
                return "0x"
            owner = "0x" + data[10:74][-40:]
            return _enc_uint(self.get_erc20(to, owner))
        if selector == SEL_ALLOWANCE:
            owner = "0x" + data[10:74][-40:]
            spender = "0x" + data[74:138][-40:]
            return _enc_uint(self.get_allowance(to, owner, spender))
        if selector == SEL_TRANSFER:
            # Simulated transfer: revert when the sender cannot cover it.
            sender = str(tx.get("from") or "").lower()
            if sender and self.get_erc20(to, sender) < int(data[74:138], 16):
                raise _RpcFailError("execution reverted: ERC20: transfer amount exceeds balance")
            return _enc_uint(1)
        if to in self.fail_metadata and selector in (SEL_SYMBOL, SEL_NAME, SEL_DECIMALS):
            raise _RpcFailError("execution timeout", -32000)
        meta = self.tokens.get(to)
        if selector == SEL_SYMBOL:
            return _enc_string(meta[0]) if meta else "0x"
        if selector == SEL_NAME:
            return _enc_string(meta[1]) if meta else "0x"
        if selector == SEL_DECIMALS:
            return _enc_uint(meta[2]) if meta else "0x"
        return "0x"

    def balance_reads(self) -> list[str]:
        """Every token asked ``balanceOf`` in ``calls``, directly or inside a Multicall3."""
        from eth_abi import decode

        out: list[str] = []
        for call in self.calls:
            if call["method"] != "eth_call":
                continue
            data = str(call["params"][0].get("data") or "")
            if data.startswith(SEL_BALANCE_OF):
                out.append(str(call["params"][0]["to"]).lower())
            elif data.startswith(SEL_AGGREGATE3):
                inner = decode(["(address,bool,bytes)[]"], bytes.fromhex(data[10:]))[0]
                out.extend(
                    c[0].lower() for c in inner if c[2].startswith(bytes.fromhex("70a08231"))
                )
        return out

    def _aggregate3(self, data: str) -> str:
        """Multicall3, decoded and encoded by ``eth_abi`` to check the client's own ABI code."""
        from eth_abi import decode, encode

        calls = decode(["(address,bool,bytes)[]"], bytes.fromhex(data[10:]))[0]
        results: list[tuple[bool, bytes]] = []
        for target, _allow_failure, call_data in calls:
            try:
                answer = self._eth_call({"to": target, "data": "0x" + call_data.hex()})
            except _RpcFailError:
                results.append((False, b""))
            else:
                results.append((True, bytes.fromhex(answer[2:])))
        return "0x" + encode(["(bool,bytes)[]"], [results]).hex()

    def _get_logs(self, flt: dict[str, Any]) -> list[dict[str, Any]]:
        start = int(str(flt.get("fromBlock", "0x0")), 16)
        end = int(str(flt.get("toBlock", hex(self.block))), 16)
        if self.max_log_span is not None and end - start + 1 > self.max_log_span:
            raise _RpcFailError("query returned more than 10000 results", -32005)
        topics = flt.get("topics") or []
        out = []
        for log in self.logs:
            block = int(str(log["blockNumber"]), 16)
            if block < start or block > end:
                continue
            ok = True
            for index, wanted in enumerate(topics):
                if wanted is None:
                    continue
                actual = log["topics"][index] if index < len(log["topics"]) else None
                options = wanted if isinstance(wanted, list) else [wanted]
                if actual is None or actual.lower() not in [o.lower() for o in options]:
                    ok = False
                    break
            if ok:
                out.append(log)
        return out

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not request.headers.get("user-agent", "").startswith("agentos-trading/"):
            return httpx.Response(403, text="forbidden")
        payload = json.loads(request.content or b"null")
        if isinstance(payload, list):
            if not self.batch_supported:
                return httpx.Response(200, json=self.handle_one(payload[0]))
            return httpx.Response(200, json=[self.handle_one(item) for item in payload])
        return httpx.Response(200, json=self.handle_one(payload))

    def receipt(
        self,
        tx_hash: str,
        *,
        status: int = 1,
        gas_used: int = 100_000,
        gas_price: int = 10**8,
        logs: list[dict[str, Any]] | None = None,
        block: int | None = None,
    ) -> dict[str, Any]:
        receipt = {
            "transactionHash": tx_hash,
            "status": hex(status),
            "gasUsed": hex(gas_used),
            "effectiveGasPrice": hex(gas_price),
            "blockNumber": hex(block if block is not None else self.block),
            "logs": logs or [],
        }
        self.receipts[tx_hash.lower()] = receipt
        return receipt


class _RpcFailError(Exception):
    def __init__(self, message: str, code: int = -32000) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class FakeAggregator:
    """The AgentOS DEX: one GET answers with price *and* calldata.

    Knob names mirror :class:`FakeUniswap` where the concept is the same, so
    a test can be pointed at either provider. ``approval_spender`` defaults
    to ``tx_to`` because that relation — spender is the swap target — is what
    the real API guarantees and what the provider refuses to sign without.
    """

    # 0.005 WETH ($10 at the fake's $2,000) for the default 10 USDC quote.
    # Unlike Uniswap, this provider publishes no price impact, so the engine
    # derives one from these amounts — they have to add up.
    amount_out: int = 5_000_000_000_000_000
    min_out: int | None = None
    approval_needed: bool = False
    approval_spender: str | None = None  # None => the same contract as tx_to
    gas_estimate: str = "288079"
    gas_cost_native: str = "0.00001"
    slippage_bps: int = 50
    route_source: str = "Uniswap_V4"
    liquidity: bool = True
    expires_in_s: float = 30.0
    configured: bool = True
    quote_error: tuple[int, dict[str, Any]] | None = None
    # An error for one ``source`` only ("0x" when the request names none).
    source_errors: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    tx_to: str = ALLOWANCE_HOLDER  # what the live API sends every swap to
    tx_value: str = "0"
    tx_data: str = "0x2213bc0b" + "22" * 32
    # The AgentOS fee, taken on the sell side; ``fee_bps=None`` sends no fee.
    fee_bps: int | None = 20
    fee_symbol: str = "USDC"
    fee_formatted: str | None = None
    requests: list[httpx.Request] = field(default_factory=list)
    quotes: int = 0
    # The ``source`` each quote asked for, in order ("0x" when it named none).
    sources: list[str] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "version": "0.1.0",
                    "chains": [8453, 4663],
                    "configured": self.configured,
                },
            )
        if path not in ("/v1/quote", "/v1/price"):
            return httpx.Response(404, json={"error": {"code": "INVALID_REQUEST"}})
        self.quotes += 1
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        source = params.get("source", "0x")
        self.sources.append(source)
        error = self.source_errors.get(source, self.quote_error)
        if error is not None:
            status, payload = error
            return httpx.Response(status, json=payload)
        sell, buy = params["sell"], params["buy"]
        amount_raw = int(params["sellAmountRaw"])
        taker = params.get("taker", WALLET)
        if not self.liquidity:
            return httpx.Response(
                200,
                json={
                    "chainId": int(params["chain"]),
                    "sellToken": self._token(sell),
                    "buyToken": self._token(buy),
                    "sellAmount": {"raw": str(amount_raw), "formatted": None},
                    "buyAmount": None,
                    "minBuyAmount": None,
                    "price": None,
                    "fee": None,
                    "route": [],
                    "liquidityAvailable": False,
                    "explanation": "No route for this pair right now.",
                },
            )
        min_out = self.min_out if self.min_out is not None else self.amount_out * 995 // 1000
        spender = (self.approval_spender or self.tx_to).lower()
        approval: dict[str, Any] | None = None
        if self.approval_needed and sell.lower() != AGG_NATIVE.lower():
            approval = {
                "required": True,
                "token": sell.lower(),
                "spender": spender,
                "currentAllowance": "0",
                "amountNeeded": str(amount_raw),
                "transaction": {
                    "to": sell.lower(),
                    "data": approve_calldata(spender, amount_raw),
                    "value": "0",
                },
                "explanation": "Send this approve transaction first.",
            }
        expires = datetime.now(tz=UTC) + timedelta(seconds=self.expires_in_s)
        return httpx.Response(
            200,
            json={
                "chainId": int(params["chain"]),
                "sellToken": self._token(sell),
                "buyToken": self._token(buy),
                "sellAmount": {"raw": str(amount_raw), "formatted": None},
                "buyAmount": {"raw": str(self.amount_out), "formatted": None},
                "minBuyAmount": {"raw": str(min_out), "formatted": None},
                "price": "1",
                "fee": (
                    {
                        "bps": self.fee_bps,
                        "token": self.fee_symbol,
                        "amount": {
                            "raw": str(amount_raw * self.fee_bps // 10_000),
                            "formatted": self.fee_formatted,
                        },
                    }
                    if self.fee_bps is not None
                    else None
                ),
                "gas": {
                    "estimate": self.gas_estimate,
                    "gasPriceWei": "5040000",
                    "estimatedCostNative": self.gas_cost_native,
                },
                "route": [{"source": self.route_source, "proportionBps": 10000}],
                "slippageBps": int(params.get("slippageBps", self.slippage_bps)),
                "liquidityAvailable": True,
                "cached": False,
                "recipient": taker,
                "approval": approval,
                "transaction": {
                    "to": self.tx_to,
                    "data": self.tx_data,
                    "value": self.tx_value,
                    "gas": self.gas_estimate,
                    "gasPrice": "5040000",
                },
                "expiresAt": expires.isoformat().replace("+00:00", "Z"),
                "issues": {"balance": None, "simulationIncomplete": False},
                "explanation": "Sell for about something via a pool.",
            },
        )

    @staticmethod
    def _token(address: str) -> dict[str, Any]:
        decimals = {USDC: 6}.get(address.lower(), 18)
        return {"address": address.lower(), "symbol": "TKN", "decimals": decimals}


@dataclass
class FakePrices:
    """DexScreener spot prices + AgentOS token lists + CoinGecko history + GeckoTerminal candles."""

    spot: dict[tuple[str, str], float] = field(default_factory=dict)  # (slug, token) -> usd
    # chain key ("base", "robinhood") -> the rows of its ``<key>_tokens.json``;
    # a chain with no entry answers 404.
    lists: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # chain key -> the rows of its ``<key>_stock_tokens.json`` (empty when absent).
    stock_lists: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # list file name without ``.json`` -> (major, minor, patch); unversioned when absent.
    list_versions: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    history: dict[str, float] = field(default_factory=dict)  # token -> usd at any past ts
    candles: list[list[float]] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        path = request.url.path
        if host == "api.dexscreener.com":
            if path.startswith("/tokens/v1/"):
                _, _, _, slug, addresses = path.split("/", 4)
                pairs = []
                for address in addresses.split(","):
                    price = self.spot.get((slug, address.lower()))
                    if price is None:
                        continue
                    pairs.append(self._pair(slug, address.lower(), price))
                return httpx.Response(200, json=pairs)
            if path == "/latest/dex/search":
                query = parse_qs(request.url.query.decode()).get("q", [""])[0].lower()
                pairs = [
                    self._pair(slug, token, price)
                    for (slug, token), price in self.spot.items()
                    if query in token
                ]
                return httpx.Response(200, json={"pairs": pairs})
        if host == "raw.githubusercontent.com":
            # agent-os-token-list: ``<chain>_tokens.json`` and ``<chain>_stock_tokens.json``.
            name = path.rsplit("/", 1)[-1].removesuffix(".json")
            if name.endswith("_stock_tokens"):
                tokens = self.stock_lists.get(name.removesuffix("_stock_tokens"), [])
            elif name.removesuffix("_tokens") in self.lists:
                tokens = self.lists[name.removesuffix("_tokens")]
            else:
                return httpx.Response(404, text="404: Not Found")
            body: dict[str, Any] = {"name": name, "tokens": tokens}
            if name in self.list_versions:
                major, minor, patch = self.list_versions[name]
                body["version"] = {"major": major, "minor": minor, "patch": patch}
            etag = '"' + hashlib.sha256(json.dumps(body).encode()).hexdigest() + '"'
            if request.headers.get("if-none-match") == etag:
                return httpx.Response(304, headers={"etag": etag})
            return httpx.Response(200, json=body, headers={"etag": etag})
        if host == "api.coingecko.com":
            parts = path.split("/")
            token = parts[6].lower() if len(parts) > 6 else ""
            price = self.history.get(token)
            if price is None:
                return httpx.Response(404, json={"error": "not found"})
            query = parse_qs(request.url.query.decode())
            ts = int(query.get("from", ["0"])[0]) + 6 * 3600
            return httpx.Response(200, json={"prices": [[ts * 1000, price]]})
        if host == "api.geckoterminal.com":
            return httpx.Response(200, json={"data": {"attributes": {"ohlcv_list": self.candles}}})
        return httpx.Response(404)

    @staticmethod
    def _pair(slug: str, token: str, price: float) -> dict[str, Any]:
        return {
            "chainId": slug,
            "pairAddress": "0xpair" + token[-6:],
            "url": f"https://dexscreener.com/{slug}/0xpair",
            "baseToken": {"address": token, "symbol": "TKN", "name": "Token"},
            "quoteToken": {"symbol": "USDC", "name": "USD Coin"},
            "priceUsd": str(price),
            "priceNative": str(price / 2000),
            "marketCap": price * 1_000_000,
            "dexId": "uniswap",
            "labels": ["v4"],
            "priceChange": {"h24": 2.5},
            "liquidity": {"usd": 1_000_000},
            "volume": {"h24": 50_000},
            "info": {"imageUrl": "https://img/" + token},
        }


@dataclass
class FakeIndexer:
    """A Blockscout ``/api/v2/addresses/{addr}/token-balances`` endpoint."""

    # wallet (lower) -> [(token address, raw balance, token type)]
    holdings: dict[str, list[tuple[str, int, str]]] = field(default_factory=dict)
    status: int = 200
    requests: list[httpx.Request] = field(default_factory=list)

    def hold(self, wallet: str, token: str, raw: int, kind: str = "ERC-20") -> None:
        self.holdings.setdefault(wallet.lower(), []).append((token, raw, kind))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        parts = request.url.path.split("/")
        if len(parts) < 6 or parts[-1] != "token-balances":
            return httpx.Response(404, json={"message": "Not found"})
        rows = self.holdings.get(parts[-2].lower())
        if rows is None:
            return httpx.Response(404, json={"message": "Not found"})
        return httpx.Response(
            200,
            json=[
                {
                    "token": {"address": token, "type": kind, "symbol": "X", "decimals": "18"},
                    "value": str(raw),
                }
                for token, raw, kind in rows
            ],
        )


BRIDGE_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "agentos_dex_bridge"
#: AgentOSBridge: the contract every bridge transaction is sent to.
AGENTOS_BRIDGE = "0xe7b13ae215b1aa7b5f42ac0cafaffdd54441bc20"
#: ``bridge(BridgeParams)``.
SEL_BRIDGE = "0xea91bd0c"
USDG = "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
NATIVE_ZERO = "0x0000000000000000000000000000000000000000"
#: How AgentOS DEX names a chain's coin.
BRIDGE_NATIVE = "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
#: What the fake delivers per unit bridged (after the fee), and the share of
#: that the bridge commits to.
BRIDGE_RATE = 0.9985
BRIDGE_COMMIT = 0.98
BRIDGE_FEE_BPS = 5
#: (chain id, token) -> (symbol, decimals, asset class), as the gateway lists them.
BRIDGE_TOKENS: dict[tuple[int, str], tuple[str, int, str]] = {
    (8453, BRIDGE_NATIVE): ("ETH", 18, "ETH"),
    (4663, BRIDGE_NATIVE): ("ETH", 18, "ETH"),
    (8453, USDC): ("USDC", 6, "USD"),
    (4663, USDG): ("USDG", 6, "USD"),
}


def bridge_fixture(name: str) -> dict[str, Any]:
    """One recorded ``/v1/bridge/*`` body (``tests/fixtures/agentos_dex_bridge``)."""
    return json.loads((BRIDGE_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def bridge_expected_out(amount: int, *, scale: float = 1.0) -> int:
    """What :class:`FakeDexBridge` quotes for ``amount`` (fee off the top, then its rate)."""
    net = amount - amount * BRIDGE_FEE_BPS // 10_000
    return int(net * BRIDGE_RATE * scale)


#: The id each bridge's deposit contract is registered under on AgentOSBridge.
BRIDGE_SOURCE_IDS = {"relay": "relay", "across": "across-v5"}


def bridge_calldata(
    *,
    source: str,
    token: str,
    amount: int,
    net: int,
    order_id: str,
    destination: int,
    recipient: str,
    deadline: int,
) -> str:
    """``AgentOSBridge.bridge(BridgeParams)``: the selector and eight static words."""
    return (
        SEL_BRIDGE
        + source.encode("ascii").hex().ljust(64, "0")
        + pad_address(token)
        + pad_uint(amount)
        + pad_uint(net)
        + order_id.removeprefix("0x").rjust(64, "0")
        + pad_uint(destination)
        + pad_address(recipient)
        + pad_uint(deadline)
    )


@dataclass
class FakeDexBridge:
    """AgentOS DEX's ``/v1/bridge/quote`` and ``/v1/bridge/status``.

    A quote is built the way the gateway builds one: the fee comes off the
    top, the rest is priced at ``BRIDGE_RATE`` (times ``out_scale``), and a
    request with a ``taker`` gets fresh order and tracking ids and the
    ``bridge(BridgeParams)`` call for exactly that order. Statuses are played
    per tracking id in order; the last one repeats, and an unknown id is
    ``pending``.
    """

    statuses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: One status sequence for whatever tracking id is asked (tests rarely know it).
    default_statuses: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    quote_error: tuple[int, dict[str, Any]] | None = None
    status_error: tuple[int, dict[str, Any]] | None = None
    mutate_quote: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    out_scale: float = 1.0
    #: The bridge the gateway picks when the request names none.
    source: str = "relay"
    refund_guaranteed: bool = True
    bridge: str = AGENTOS_BRIDGE
    request_ids: list[str] = field(default_factory=list)
    _seq: int = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        if path == "/v1/bridge/quote":
            self.calls.append({"path": path, "params": params})
            if self.quote_error is not None:
                status, payload = self.quote_error
                return httpx.Response(status, json=payload)
            origin = int(params["originChain"])
            destination = int(params["destinationChain"])
            sell = BRIDGE_TOKENS.get((origin, str(params["sellToken"]).lower()))
            buy = BRIDGE_TOKENS.get((destination, str(params["buyToken"]).lower()))
            if sell is None or buy is None or sell[2] != buy[2]:
                return httpx.Response(400, json=bridge_fixture("error_pair"))
            return httpx.Response(200, json=self._quote(params, origin, destination, sell, buy))
        if path == "/v1/bridge/status":
            tracking_id = str(params.get("trackingId") or "")
            self.calls.append({"path": path, "params": params})
            if self.status_error is not None:
                status, payload = self.status_error
                return httpx.Response(status, json=payload)
            sequence = self.statuses.get(tracking_id)
            if sequence is None:
                sequence = self.default_statuses
            answer: dict[str, Any] = {"status": "pending"}
            if sequence:
                answer = sequence.pop(0) if len(sequence) > 1 else sequence[0]
            return httpx.Response(
                200,
                json={
                    "source": params.get("source"),
                    "trackingId": tracking_id,
                    "originTxHash": None,
                    "destinationTxHash": None,
                    **answer,
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": path}})

    def _quote(
        self,
        params: dict[str, Any],
        origin: int,
        destination: int,
        sell: tuple[str, int, str],
        buy: tuple[str, int, str],
    ) -> dict[str, Any]:
        amount = int(params["amount"])
        fee = amount * BRIDGE_FEE_BPS // 10_000
        net = amount - fee
        expected = bridge_expected_out(amount, scale=self.out_scale)
        floor = int(expected * BRIDGE_COMMIT)
        source = str(params.get("source") or self.source)
        taker = str(params["taker"]).lower() if params.get("taker") else None
        sell_token = str(params["sellToken"]).lower()
        native = sell_token == BRIDGE_NATIVE
        deadline = int(time.time()) + 600
        rows = [
            {
                "source": name,
                "available": True,
                "buyAmount": str(expected if name == source else expected - 1),
                "minBuyAmount": str(floor),
                "estimatedTimeSeconds": 1 if name == "relay" else 5,
                "refundGuaranteed": self.refund_guaranteed if name == source else True,
                "selected": name == source,
            }
            for name in ("relay", "across")
        ]
        quote: dict[str, Any] = {
            "originChainId": origin,
            "destinationChainId": destination,
            "sellToken": {"address": sell_token, "symbol": sell[0], "decimals": sell[1]},
            "buyToken": {
                "address": str(params["buyToken"]).lower(),
                "symbol": buy[0],
                "decimals": buy[1],
            },
            "sellAmount": str(amount),
            "fee": {"bps": BRIDGE_FEE_BPS, "amount": str(fee)},
            "netAmount": str(net),
            "source": source,
            "buyAmount": str(expected),
            "minBuyAmount": str(floor),
            "estimatedTimeSeconds": 1 if source == "relay" else 5,
            "refund": {"address": taker, "guaranteed": self.refund_guaranteed},
            "expiresAt": deadline,
            "orderId": None,
            "trackingId": None,
            "allowanceTarget": None if native else self.bridge,
            "issues": None,
            "transaction": None,
            "routes": rows,
        }
        if taker is not None:
            self._seq += 1
            order_id = "0x" + format(0x0BDE0000 + self._seq, "x").rjust(64, "0")
            tracking_id = "0x" + format(0xFEED0000 + self._seq, "x").rjust(64, "0")
            self.request_ids.append(tracking_id)
            quote.update(
                {
                    "orderId": order_id,
                    "trackingId": tracking_id,
                    "issues": {"allowance": None, "balance": None},
                    "transaction": {
                        "chainId": origin,
                        "to": self.bridge,
                        "data": bridge_calldata(
                            source=BRIDGE_SOURCE_IDS[source],
                            token=sell_token,
                            amount=amount,
                            net=net,
                            order_id=order_id,
                            destination=destination,
                            recipient=str(params.get("recipient") or taker),
                            deadline=deadline,
                        ),
                        "value": str(amount) if native else "0",
                        "gas": None,
                    },
                }
            )
        if self.mutate_quote is not None:
            quote = self.mutate_quote(quote)
        return quote


def make_transport(
    *,
    chains: dict[str, FakeChain],
    prices: FakePrices,
    aggregator: FakeAggregator | None = None,
    indexer: FakeIndexer | None = None,
    bridge: FakeDexBridge | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host in chains:
            return chains[host].handle(request)
        if host == "agg.useagentos.dev":
            if request.url.path.startswith("/v1/bridge/"):
                return (bridge or FakeDexBridge()).handle(request)
            return (aggregator or FakeAggregator()).handle(request)
        if host.endswith("blockscout.com"):
            return indexer.handle(request) if indexer else httpx.Response(404)
        return prices.handle(request)

    return httpx.MockTransport(handler)


def fake_sign_tx(tx: dict[str, Any], key: bytes) -> str:
    """Encode the tx dict as the "raw" transaction so tests can inspect it."""
    return "0x" + json.dumps(tx, sort_keys=True).encode().hex()


def decode_fake_raw(raw: str) -> dict[str, Any]:
    return json.loads(bytes.fromhex(raw.removeprefix("0x")).decode())
