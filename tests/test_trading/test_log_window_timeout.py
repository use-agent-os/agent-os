"""A wide ``eth_getLogs`` window gets more patience than an ordinary call (#3978).

On real Base history a few 100,000-block windows ran into the client's 10 s
timeout; each cost the timeout and one halving. The widest windows now wait
longer for their answer. Everything else keeps the timeout it had: a narrow
window, the halved retry, the head, the balances. A timeout is still a
transport error, so a wide window that times out anyway halves as before.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
import pytest

from agentos.trading.chains import BASE, MULTICALL3, ROBINHOOD
from agentos.trading.evm import (
    READ_LANE_TIMEOUT_S,
    WIDE_LOG_TIMEOUT_S,
    WIDE_LOG_WINDOW_BLOCKS,
    EvmClient,
    EvmTransportError,
)
from tests.test_trading.fakes import OTHER, USDC, WALLET, WETH, FakeChain, approval_log

RPC = "https://paid.rpc.test/dummy-key-0123456789"
PUBLIC = "https://public.rpc.test/"
ORDINARY_S = 10.0  # EvmClient's default timeout
HEAD = 400_000


@dataclass
class Node:
    """A fake node that notes the read timeout each request was sent with."""

    chain: FakeChain
    #: eth_getLogs windows wider than this never answer in time.
    slow_above: int | None = None
    #: (method, blocks in the window or 0, read timeout, host), one per JSON-RPC call.
    sent: list[tuple[str, int, float, str]] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        read_timeout = float(request.extensions["timeout"]["read"])
        host = request.url.host
        for item in payload if isinstance(payload, list) else [payload]:
            blocks = 0
            if item["method"] == "eth_getLogs":
                flt = item["params"][0]
                blocks = int(flt["toBlock"], 16) - int(flt["fromBlock"], 16) + 1
            self.sent.append((item["method"], blocks, read_timeout, host))
            if self.slow_above is not None and blocks > self.slow_above:
                raise httpx.ReadTimeout("timed out", request=request)
        return self.chain.handle(request)

    def logs(self) -> list[tuple[int, float]]:
        """(blocks, read timeout) of every eth_getLogs sent, the timed-out ones included."""
        return [(blocks, t) for method, blocks, t, _ in self.sent if method == "eth_getLogs"]

    def others(self) -> set[float]:
        """The read timeouts of every call to the RPC that is not an eth_getLogs."""
        return {
            t
            for method, _, t, host in self.sent
            if method != "eth_getLogs" and host == "paid.rpc.test"
        }


@pytest.fixture
def node() -> Node:
    chain = FakeChain(chain_id=BASE.chain_id, block=HEAD)
    chain.tokens[USDC] = ("USDC", "USD Coin", 6)
    chain.tokens[WETH] = ("WETH", "Wrapped Ether", 18)
    chain.set_erc20(USDC, WALLET, 5)
    for block in (10, 60_000, 199_999):
        chain.add_transfer(token=USDC, sender=OTHER, recipient=WALLET, amount=block, block=block)
    chain.logs.append(
        approval_log(
            tx_hash="0x" + "ab" * 32,
            log_index=0,
            block=150_000,
            token=USDC,
            owner=WALLET,
            spender=OTHER,
            amount=1,
        )
    )
    return Node(chain)


@pytest.fixture
async def http(node: Node) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(node.handle)) as client:
        yield client


@pytest.fixture
def evm(http: httpx.AsyncClient) -> EvmClient:
    return EvmClient(RPC, http=http, max_log_span=BASE.max_log_span)


def test_the_wide_timeout_covers_the_measured_spans() -> None:
    """Base sweeps and scans at 100k, the span that timed out; a halved window is ordinary."""
    assert WIDE_LOG_TIMEOUT_S > ORDINARY_S
    assert BASE.transfer_log_span > WIDE_LOG_WINDOW_BLOCKS
    assert BASE.approval_log_span > WIDE_LOG_WINDOW_BLOCKS
    assert BASE.transfer_log_span // 2 <= WIDE_LOG_WINDOW_BLOCKS
    # Robinhood's spans were never seen timing out: they keep the ordinary timeout.
    assert ROBINHOOD.transfer_log_span <= WIDE_LOG_WINDOW_BLOCKS
    assert ROBINHOOD.approval_log_span <= WIDE_LOG_WINDOW_BLOCKS


class TestWideWindow:
    async def test_a_transfer_sweep_window_waits_longer(self, evm: EvmClient, node: Node) -> None:
        span = BASE.transfer_log_span
        logs = await evm.transfer_logs(WALLET, from_block=1, to_block=2 * span, max_span=span)
        assert [t.amount for t in logs] == [10, 60_000, 199_999]
        # Two windows, incoming and outgoing each: the same four calls as before.
        assert node.logs() == [(span, WIDE_LOG_TIMEOUT_S)] * 4

    async def test_an_allowance_scan_window_waits_longer(self, evm: EvmClient, node: Node) -> None:
        span = BASE.approval_log_span
        logs = await evm.approval_logs(WALLET, from_block=100_001, to_block=200_000, max_span=span)
        assert [(a.token, a.block_number) for a in logs] == [(USDC, 150_000)]
        assert node.logs() == [(span, WIDE_LOG_TIMEOUT_S)]

    async def test_a_plain_get_logs_is_sized_by_its_own_range(
        self, evm: EvmClient, node: Node
    ) -> None:
        topics = ["0x" + "00" * 32]
        await evm.get_logs(from_block=1, to_block=WIDE_LOG_WINDOW_BLOCKS + 1, topics=topics)
        await evm.get_logs(from_block=1, to_block=WIDE_LOG_WINDOW_BLOCKS, topics=topics)
        assert node.logs() == [
            (WIDE_LOG_WINDOW_BLOCKS + 1, WIDE_LOG_TIMEOUT_S),
            (WIDE_LOG_WINDOW_BLOCKS, ORDINARY_S),
        ]

    async def test_a_client_with_more_patience_keeps_it(
        self, http: httpx.AsyncClient, node: Node
    ) -> None:
        patient = EvmClient(RPC, http=http, timeout=WIDE_LOG_TIMEOUT_S + 15)
        await patient.transfer_logs(WALLET, from_block=1, to_block=100_000, max_span=100_000)
        await patient.block_number()
        assert {t for _, _, t, _ in node.sent} == {WIDE_LOG_TIMEOUT_S + 15}


class TestEverythingElse:
    @pytest.mark.parametrize(
        "span",
        [BASE.max_log_span, ROBINHOOD.transfer_log_span, ROBINHOOD.approval_log_span],
        ids=["node-span", "robinhood-sweep", "robinhood-scan"],
    )
    async def test_a_narrower_window_keeps_the_ordinary_timeout(
        self, evm: EvmClient, node: Node, span: int
    ) -> None:
        await evm.transfer_logs(WALLET, from_block=1, to_block=span, max_span=span)
        await evm.approval_logs(WALLET, from_block=1, to_block=span, max_span=span)
        assert node.logs() == [(span, ORDINARY_S)] * 3

    async def test_the_steady_pass_window_keeps_the_ordinary_timeout(
        self, evm: EvmClient, node: Node
    ) -> None:
        """No ``max_span``: the node's own span, as every steady pass asks."""
        await evm.transfer_logs(WALLET, from_block=HEAD - 200, to_block=HEAD)
        assert node.logs() == [(201, ORDINARY_S)] * 2

    async def test_calls_that_are_not_logs_keep_the_ordinary_timeout(
        self, evm: EvmClient, node: Node
    ) -> None:
        await evm.block_number()
        await evm.get_balance(WALLET)
        await evm.erc20_balance_of(USDC, WALLET)
        await evm.erc20_balances(WALLET, [USDC, WETH])
        await evm.batch([("eth_blockNumber", []), ("eth_chainId", [])])
        # A wide window in between changes nothing for the calls after it.
        await evm.transfer_logs(WALLET, from_block=1, to_block=100_000, max_span=100_000)
        await evm.block_number()
        assert await evm.erc20_balances(WALLET, [USDC]) == {USDC: 5}
        assert node.others() == {ORDINARY_S}

    async def test_the_read_lane_keeps_its_short_timeout(
        self, http: httpx.AsyncClient, node: Node
    ) -> None:
        client = EvmClient(RPC, http=http, multicall3=MULTICALL3, read_url=PUBLIC)
        assert await client.erc20_balances(WALLET, [USDC, WETH]) == {USDC: 5, WETH: 0}
        assert [(t, host) for _, _, t, host in node.sent] == [
            (READ_LANE_TIMEOUT_S, "public.rpc.test")
        ]


class TestATimeoutStillHalves:
    async def test_a_wide_window_that_times_out_is_halved_and_the_sweep_completes(
        self, evm: EvmClient, node: Node
    ) -> None:
        node.slow_above = 50_000
        logs = await evm.transfer_logs(WALLET, from_block=1, to_block=200_000, max_span=100_000)
        assert [t.amount for t in logs] == [10, 60_000, 199_999]
        # One try at the wide span with the long timeout, then 50k windows (two
        # calls each) on the ordinary one: the span stays halved, as it always did.
        assert node.logs() == [(100_000, WIDE_LOG_TIMEOUT_S), *[(50_000, ORDINARY_S)] * 8]

    async def test_an_allowance_window_that_times_out_is_halved_too(
        self, evm: EvmClient, node: Node
    ) -> None:
        node.slow_above = 50_000
        logs = await evm.approval_logs(
            WALLET, from_block=100_001, to_block=200_000, max_span=100_000
        )
        assert [a.block_number for a in logs] == [150_000]
        assert node.logs() == [(100_000, WIDE_LOG_TIMEOUT_S), *[(50_000, ORDINARY_S)] * 2]

    async def test_an_outage_costs_one_long_wait_then_ordinary_ones(
        self, evm: EvmClient, node: Node
    ) -> None:
        """Nothing answers: halved down to the node's span, then raised, as before."""
        node.slow_above = 0
        with pytest.raises(EvmTransportError) as outage:
            await evm.transfer_logs(WALLET, from_block=1, to_block=100_000, max_span=100_000)
        assert outage.value.status is None
        assert "dummy-key" not in str(outage.value)
        tried = node.logs()
        spans = [100_000, 50_000, 25_000, 12_500, 6_250, 3_125, 2_000]
        assert [blocks for blocks, _ in tried] == spans
        assert [t for _, t in tried] == [WIDE_LOG_TIMEOUT_S, *[ORDINARY_S] * 6]
