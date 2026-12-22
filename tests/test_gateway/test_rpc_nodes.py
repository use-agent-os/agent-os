"""Node metadata is a declaration, never an authorization."""

from typing import Any
from unittest.mock import Mock

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.protocol import ConnectParams
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError
from agentos.gateway.rpc_nodes import _node_describe, _node_list, declaration
from agentos.gateway.websocket import ConnectionRegistry, WsConnection


def _access(surface: ConnectionSurface, via: str | None = None) -> AccessContext:
    return AccessContext(surface=surface, admitted=True, credential_verified=True, operator_via=via)


async def test_live_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = ConnectionRegistry()
    monkeypatch.setattr("agentos.gateway.websocket.get_registry", lambda: registry)
    params = ConnectParams(
        clientKind="node",
        commands=["notify", "notify", "system.run"],
        caps=["clipboard"],
        permissions={"screen.capture": False},
        auth={"token": "private"},
    )
    node = WsConnection(
        conn_id="n",
        ws=Mock(),
        access=_access(ConnectionSurface.NODE),
        node_declaration=declaration(params),
    )
    registry.register(node)
    owner = RpcContext(conn_id="o", access=_access(ConnectionSurface.CONTROL, "desktop"))
    registry.register(WsConnection(conn_id="o", ws=Mock(), access=owner.access))
    info = await _node_describe({"id": "n"}, owner)
    assert info == {
        "id": "n",
        "connectedAt": node.connected_at,
        "caps": ["clipboard"],
        "commands": ["notify", "system.run"],
        "permissions": {"screen.capture": False},
    }
    assert await _node_list({}, owner) == {"nodes": [info]}
    for access in (node.access, _access(ConnectionSurface.CONTROL)):
        with pytest.raises(RpcHandlerError, match="operator"):
            await _node_list({}, RpcContext(conn_id="x", access=access))
    registry.unregister("n")
    assert await _node_list({}, owner) == {"nodes": []}
    with pytest.raises(RpcHandlerError, match="connected"):
        await _node_describe({"id": "n"}, owner)


@pytest.mark.parametrize(
    "fields", [{"commands": ["x"] * 65}, {"caps": ["a" * 65]}, {"permissions": {"x\ny": True}}]
)
def test_invalid_declaration(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="Invalid node"):
        declaration(ConnectParams(**fields))
