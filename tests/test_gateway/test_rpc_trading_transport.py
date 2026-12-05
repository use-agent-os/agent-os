"""Vault passwords and private keys are refused on a connection the network can read.

``AccessContext.private_transport`` is decided at admission
(``gateway.auth.transport_is_private``); the wallet RPCs that carry a secret
read it. ``wallet.exportBatch`` takes ``touchId`` in place of the password
only from the desktop app that started the gateway.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import websockets

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import (
    AccessContext,
    resolve_auth,
    resolve_http_auth,
    transport_is_private,
)
from agentos.gateway.config import AuthConfig, GatewayConfig, TlsConfig
from agentos.gateway.rpc import RpcContext
from tests.test_gateway.test_agent_surface_transport import _TOKEN, _gateway
from tests.test_gateway.test_rpc_trading import PASSWORD, call, stack  # noqa: F401

_LAN_PEER = "192.168.1.50"
_TAILNET_HOST = "100.101.102.103"
_KEY = "0x" + "11" * 32


def _config(**kwargs: Any) -> GatewayConfig:
    kwargs.setdefault("auth", AuthConfig(mode="token", token=_TOKEN))
    return GatewayConfig(**kwargs)


@pytest.mark.parametrize(
    ("config", "peer_ip", "server_host", "expected"),
    [
        # A local client, an SSH tunnel, or a proxy on this host (Tailscale Serve).
        (_config(host="0.0.0.0"), "127.0.0.1", "127.0.0.1", True),
        (_config(host="0.0.0.0"), "::1", "::1", True),
        # Plain HTTP across a LAN.
        (_config(host="0.0.0.0"), _LAN_PEER, "192.168.1.20", False),
        # The gateway's own TLS covers every peer.
        (
            _config(host="0.0.0.0", tls=TlsConfig(keyfile="k.pem", certfile="c.pem")),
            _LAN_PEER,
            "192.168.1.20",
            True,
        ),
        # Half a TLS config is no TLS.
        (_config(host="0.0.0.0", tls=TlsConfig(keyfile="k.pem")), _LAN_PEER, "192.168.1.20", False),
        # The declared reverse proxy.
        (
            _config(
                host="0.0.0.0", auth=AuthConfig(mode="trusted-proxy", trusted_proxy="10.0.0.5")
            ),
            "10.0.0.5",
            "10.0.0.9",
            True,
        ),
        (
            _config(
                host="0.0.0.0", auth=AuthConfig(mode="trusted-proxy", trusted_proxy="10.0.0.5")
            ),
            "10.0.0.6",
            "10.0.0.9",
            False,
        ),
        # The tailnet listener: the socket's local address is the bound tailnet IP.
        (_config(host=_TAILNET_HOST), "100.70.1.2", _TAILNET_HOST, True),
        # A peer inside 100.64.0.0/10 on another listener proves nothing.
        (_config(host="0.0.0.0"), "100.70.1.2", "192.168.1.20", False),
        (_config(host="0.0.0.0"), "100.70.1.2", _TAILNET_HOST, False),
        # A bound address outside the tailnet range is not a tailnet listener.
        (_config(host="192.168.1.20"), _LAN_PEER, "192.168.1.20", False),
        # A peer that could not be established earns nothing by itself.
        (_config(host="0.0.0.0"), None, "192.168.1.20", False),
        (_config(host="0.0.0.0"), None, None, False),
    ],
)
def test_transport_is_private(
    config: GatewayConfig, peer_ip: str | None, server_host: str | None, expected: bool
) -> None:
    assert transport_is_private(config, peer_ip=peer_ip, server_host=server_host) is expected


def _ctx(
    stack: dict[str, Any],  # noqa: F811
    *,
    private: bool | None,
    operator_via: str | None = "remote",
) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=operator_via,
        private_transport=private,
    )
    return RpcContext(conn_id="transport-conn", access=access, config=stack["config"])


#: Every wallet RPC whose request or answer carries a vault password or a key.
_SECRET_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("wallet.setup", {"password": PASSWORD}),
    ("wallet.unlock", {"password": PASSWORD}),
    ("wallet.setUnlockMode", {"mode": "manual", "password": PASSWORD}),
    ("wallet.changePassword", {"password": PASSWORD, "newPassword": PASSWORD + "!"}),
    ("wallet.import", {"privateKey": _KEY}),
    ("wallet.importBatch", {"privateKeys": [_KEY]}),
    ("wallet.export", {"address": "0x" + "00" * 20, "password": PASSWORD}),
    ("wallet.exportBatch", {"batchId": "b", "password": PASSWORD}),
    ("wallet.remove", {"address": "0x" + "00" * 20, "password": PASSWORD}),
    ("wallet.removeBatch", {"addresses": ["0x" + "00" * 20], "password": PASSWORD}),
]


class TestSecretsNeedAPrivateTransport:
    @pytest.mark.parametrize(("method", "params"), _SECRET_CALLS)
    async def test_refused_in_the_clear(
        self,
        stack: dict[str, Any],  # noqa: F811
        method: str,
        params: dict[str, Any],
    ) -> None:
        res = await call(method, params, _ctx(stack, private=False))
        assert res.ok is False
        assert res.error.code == "wallet.insecure_transport"
        # Nothing ran: the vault was never set up by the refused wallet.setup.
        assert stack["service"].vault.initialized is False

    @pytest.mark.parametrize("private", [True, None])
    async def test_private_and_in_process_contexts_pass(
        self,
        stack: dict[str, Any],  # noqa: F811
        private: bool | None,
    ) -> None:
        ctx = _ctx(stack, private=private)
        assert (await call("wallet.setup", {"password": PASSWORD}, ctx)).ok
        created = await call("wallet.create", {}, ctx)
        address = created.payload["wallet"]["address"]
        exported = await call(
            "wallet.export", {"address": address, "password": PASSWORD, "format": "privateKey"}, ctx
        )
        assert exported.ok, exported.error

    async def test_commands_without_a_secret_are_unaffected(
        self,
        stack: dict[str, Any],  # noqa: F811
    ) -> None:
        assert (await call("wallet.setup", {"password": PASSWORD}, _ctx(stack, private=True))).ok
        clear = _ctx(stack, private=False)
        for method, params in [
            ("wallet.status", {}),
            ("wallet.list", {}),
            ("wallet.create", {"label": "A"}),
            ("wallet.createBatch", {"count": 2}),
            ("wallet.lock", {}),
        ]:
            res = await call(method, params, clear)
            assert res.ok, (method, res.error)

    async def test_an_agent_is_told_it_is_the_operators_action_first(
        self,
        stack: dict[str, Any],  # noqa: F811
    ) -> None:
        from agentos.gateway.agent_surface import AgentBinding

        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            agent=AgentBinding(via="unbound"),
            private_transport=False,
        )
        ctx = RpcContext(conn_id="agent-conn", access=access, config=stack["config"])
        res = await call("wallet.unlock", {"password": PASSWORD}, ctx)
        assert res.error.code == "trading.operator_required"


class TestExportBatchTouchId:
    async def _batch(self, stack: dict[str, Any]) -> str:  # noqa: F811
        ctx = _ctx(stack, private=True)
        assert (await call("wallet.setup", {"password": PASSWORD}, ctx)).ok
        made = await call("wallet.createBatch", {"count": 2}, ctx)
        return str(made.payload["batchId"])

    @pytest.mark.parametrize("operator_via", ["remote", "file", "proof", None])
    async def test_touch_id_is_refused_from_every_other_operator(
        self,
        stack: dict[str, Any],  # noqa: F811
        operator_via: str | None,
    ) -> None:
        batch = await self._batch(stack)
        ctx = _ctx(stack, private=True, operator_via=operator_via)
        res = await call("wallet.exportBatch", {"batchId": batch, "touchId": True}, ctx)
        assert res.ok is False and res.error.code == "wallet.password_required"
        # The password still works for them.
        with_password = await call(
            "wallet.exportBatch", {"batchId": batch, "password": PASSWORD}, ctx
        )
        assert with_password.ok and len(with_password.payload["wallets"]) == 2

    async def test_touch_id_stands_in_for_the_spawning_desktop(
        self,
        stack: dict[str, Any],  # noqa: F811
    ) -> None:
        batch = await self._batch(stack)
        ctx = _ctx(stack, private=True, operator_via="desktop")
        res = await call("wallet.exportBatch", {"batchId": batch, "touchId": True}, ctx)
        assert res.ok and len(res.payload["wallets"]) == 2


class TestAdmissionDecidesIt:
    """``resolve_auth`` decides it for every admission path; ``None`` is in-process only."""

    @pytest.mark.parametrize(
        "config",
        [
            _config(host="0.0.0.0"),
            GatewayConfig(auth=AuthConfig(mode="none")),
            _config(
                host="0.0.0.0", auth=AuthConfig(mode="trusted-proxy", trusted_proxy="127.0.0.1")
            ),
        ],
    )
    def test_every_auth_mode_records_an_answer(self, config: GatewayConfig) -> None:
        access = resolve_auth(
            config,
            {"token": _TOKEN},
            "control",
            peer_ip="127.0.0.1",
            transport=("127.0.0.1", "127.0.0.1"),
        )
        assert access is not None and access.private_transport is True
        # A peer that could not be established is an answer too: not private.
        unknown = resolve_auth(
            config, {"token": _TOKEN}, "control", peer_ip="127.0.0.1", transport=(None, None)
        )
        assert unknown is not None and unknown.private_transport is False

    def test_only_an_in_process_caller_leaves_it_undecided(self) -> None:
        access = resolve_auth(_config(), {"token": _TOKEN}, "control", peer_ip=None, transport=None)
        assert access is not None and access.private_transport is None

    def test_http_request(self) -> None:
        from starlette.requests import Request

        def request(client: tuple[str, int], server: tuple[str, int]) -> Request:
            return Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/v1/rpc",
                    "headers": [(b"authorization", f"Bearer {_TOKEN}".encode())],
                    "client": client,
                    "server": server,
                }
            )

        config = _config(host="0.0.0.0")
        lan = resolve_http_auth(config, request((_LAN_PEER, 50000), ("192.168.1.20", 18791)))
        assert lan is not None and lan.private_transport is False
        local = resolve_http_auth(config, request(("127.0.0.1", 50000), ("127.0.0.1", 18791)))
        assert local is not None and local.private_transport is True

    async def test_websocket_handshake_sees_the_socket_not_the_headers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tailscale Serve: a loopback peer that forwards a remote client's headers.

        The transport peer comes from the gateway's protocol class
        (``TRANSPORT_PEER_EXTENSION``), so the forwarding headers neither
        hide the loopback hop nor let a remote claim one.
        """
        import agentos.gateway.auth as auth_module

        seen: list[tuple[str | None, str | None, bool]] = []
        real = auth_module.transport_is_private

        def spy(config: Any, *, peer_ip: str | None, server_host: str | None) -> bool:
            answer = real(config, peer_ip=peer_ip, server_host=server_host)
            seen.append((peer_ip, server_host, answer))
            return answer

        monkeypatch.setattr(auth_module, "transport_is_private", spy)
        serve_headers = {
            "X-Forwarded-For": "100.70.1.2",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "gateway.tailnet.ts.net",
        }
        for headers in ({}, serve_headers):
            async with _gateway() as url, websockets.connect(url, additional_headers=headers) as ws:
                await ws.recv()  # challenge
                params = {"minProtocol": 3, "maxProtocol": 3, "auth": {"token": _TOKEN}}
                await ws.send(
                    json.dumps({"type": "req", "id": "c", "method": "connect", "params": params})
                )
                assert json.loads(await ws.recv())["type"] == "hello-ok"
        assert seen == [("127.0.0.1", "127.0.0.1", True)] * 2
