"""Fixtures for the black-box gateway suite.

One gateway process and one stub model per pytest process, shared by every
test in this directory. Under xdist that is one gateway per worker that runs
a test from here (about two seconds of boot each), not one per run. Nothing
here imports ``agentos``: the suite sees the gateway only through its sockets.

The ``gateway`` fixture fails when the gateway tried to reach a non-loopback
host while booting or at any point before it stops, and it proves the net
guard is active in the process that serves the socket: that process reports
its pid, the guard logged ``armed`` for that pid, and a lookup of
:data:`bb_gateway.CANARY_HOST` asked of that process is refused and logged.
The frames of that proof are checked against the exported contract too.
``live_gateway`` attributes each later blocked attempt, unexpected stub
request or contract breach to the test that caused it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from bb_client import FRAME_PROBLEMS, connect
from bb_gateway import CANARY_HOST, TOKEN, Gateway, start_gateway, stop_gateway
from bb_stub_llm import StubModel, start_stub_model


@pytest.fixture(scope="session")
def stub_model() -> Iterator[StubModel]:
    stub = start_stub_model()
    try:
        yield stub
    finally:
        stub.close()


async def prove_guard_is_armed(gateway: Gateway) -> int:
    """The serving process's pid, after checking the guard refuses a lookup there."""
    client = await connect(gateway.ws_url, TOKEN)
    try:
        pid = (await client.call("gateway.status", {}))["pid"]
        probe = await client.call(
            "providers.probe",
            {
                "providerId": "openai",
                "apiKey": "bb-canary-key",
                "baseUrl": f"https://{CANARY_HOST}/v1",
                "model": "bb-canary",
            },
        )
    finally:
        await client.close()
    assert pid in gateway.armed_pids(), (
        f"the net guard never loaded in the gateway (pid {pid}); armed: {gateway.armed_pids()}"
    )
    assert probe["ok"] is False and "black-box net guard" in str(probe["error"]), probe
    canary = [line for line in gateway.blocked_connections(canary=True) if f"pid={pid} " in line]
    assert canary, f"no refused canary lookup logged for pid {pid}"
    return int(pid)


@pytest.fixture(scope="session")
def gateway(stub_model: StubModel) -> Iterator[Gateway]:
    running = start_gateway(stub_model.base_url)
    try:
        boot = running.blocked_connections()
        assert boot == [], f"the gateway tried to reach a non-loopback host while booting: {boot}"
        problems_before = len(FRAME_PROBLEMS)
        asyncio.run(prove_guard_is_armed(running))
        # Frames seen during the proof come before any test's baseline.
        problems = FRAME_PROBLEMS[problems_before:]
        assert problems == [], f"frames that break the exported contract: {problems}"
        yield running
        blocked = running.blocked_connections()
        assert blocked == [], f"the gateway tried to reach a non-loopback host: {blocked}"
    finally:
        stop_gateway(running)


@pytest.fixture
def live_gateway(gateway: Gateway, stub_model: StubModel) -> Iterator[Gateway]:
    """The shared gateway, checked to stay offline and on contract across one test."""
    gateway.assert_alive()
    blocked_before = len(gateway.blocked_connections())
    unexpected_before = len(stub_model.unexpected_requests())
    problems_before = len(FRAME_PROBLEMS)
    yield gateway
    gateway.assert_alive()
    blocked = gateway.blocked_connections()[blocked_before:]
    assert blocked == [], f"the gateway tried to reach a non-loopback host: {blocked}"
    unexpected = stub_model.unexpected_requests()[unexpected_before:]
    assert unexpected == [], f"the stub model got requests no test scripted: {unexpected}"
    problems = FRAME_PROBLEMS[problems_before:]
    assert problems == [], f"frames that break the exported contract: {problems}"
    peers = {request.peer for request in stub_model.snapshot()}
    assert peers <= {"127.0.0.1"}, f"stub model reached from {peers}"
