"""Fixtures for the black-box gateway suite.

One gateway process and one stub model per pytest process (per xdist
worker), shared by every test in this directory. Nothing here imports
``agentos``: the suite sees the gateway only through its sockets.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from bb_gateway import Gateway, start_gateway, stop_gateway
from bb_stub_llm import StubModel, start_stub_model


@pytest.fixture(scope="session")
def stub_model() -> Iterator[StubModel]:
    stub = start_stub_model()
    try:
        yield stub
    finally:
        stub.close()


@pytest.fixture(scope="session")
def gateway(stub_model: StubModel) -> Iterator[Gateway]:
    running = start_gateway(stub_model.base_url)
    try:
        yield running
    finally:
        stop_gateway(running)


@pytest.fixture
def live_gateway(gateway: Gateway, stub_model: StubModel) -> Iterator[Gateway]:
    """The shared gateway, checked to stay offline across the test that uses it."""
    gateway.assert_alive()
    blocked_before = len(gateway.blocked_connections())
    yield gateway
    gateway.assert_alive()
    blocked = gateway.blocked_connections()[blocked_before:]
    assert blocked == [], f"the gateway tried to reach a non-loopback host: {blocked}"
    peers = {request.peer for request in stub_model.snapshot()}
    assert peers <= {"127.0.0.1"}, f"stub model reached from {peers}"
