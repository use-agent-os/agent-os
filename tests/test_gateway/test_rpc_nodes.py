"""Node metadata is a declaration, never an authorization; an approval is a record."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.devices import get_device_registry
from agentos.gateway.node_approvals import NodeApprovals
from agentos.gateway.protocol import ConnectParams
from agentos.gateway.rpc import get_dispatcher
from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError
from agentos.gateway.rpc_nodes import _node_describe, _node_list, declaration
from agentos.gateway.websocket import ConnectionRegistry, WsConnection

_NO_APPROVAL = {
    "state": "none",
    "commands": [],
    "caps": [],
    "permissions": {},
    "scope": None,
    "decidedAt": None,
}


def _access(surface: ConnectionSurface, via: str | None = None, **more: Any) -> AccessContext:
    return AccessContext(
        surface=surface, admitted=True, credential_verified=True, operator_via=via, **more
    )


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
        "deviceId": None,
        "approval": _NO_APPROVAL,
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


# ── Approving what a node declared ───────────────────────────────────────────


class _Devices:
    """The paired devices, as far as the handlers ask: who stands, and how."""

    def __init__(self) -> None:
        self.standings: dict[str, str] = {"dev-1": "verified", "dev-2": "verified"}

    def standing(self, device_id: Any) -> str | None:
        return self.standings.get(device_id)


class _Gateway:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.registry = ConnectionRegistry()
        self.devices = _Devices()
        self.key: bytes | None = b"s" * 32
        self.path = tmp_path / "wallets" / "node-approvals.json"
        self.approvals = self.restart()
        monkeypatch.setattr("agentos.gateway.websocket.get_registry", lambda: self.registry)
        # The handlers and the dispatcher both ask the one registry who stands.
        monkeypatch.setattr(get_device_registry(), "standing", self.devices.standing)
        monkeypatch.setattr("agentos.gateway.rpc_nodes.get_node_approvals", lambda: self.approvals)
        self.owner = RpcContext(conn_id="o", access=_access(ConnectionSurface.CONTROL, "desktop"))
        self.registry.register(WsConnection(conn_id="o", ws=Mock(), access=self.owner.access))

    def restart(self) -> NodeApprovals:
        self.approvals = NodeApprovals(path=self.path, seal_key=lambda: self.key)
        return self.approvals

    def node(
        self,
        conn_id: str,
        commands: list[str],
        *,
        device_id: str | None = "dev-1",
        signed: bool = True,
        caps: list[str] | None = None,
        permissions: dict[str, bool] | None = None,
        **more: Any,
    ) -> WsConnection:
        params = ConnectParams(
            clientKind="node", commands=commands, caps=caps or [], permissions=permissions or {}
        )
        conn = WsConnection(
            conn_id=conn_id,
            ws=Mock(),
            access=_access(
                ConnectionSurface.NODE, device_id=device_id, device_signed=signed, **more
            ),
            node_declaration=declaration(params),
        )
        self.registry.register(conn)
        return conn

    async def call(self, method: str, params: dict[str, Any], ctx: RpcContext | None = None) -> Any:
        """Through the dispatcher, so the contract and the device classes are checked too."""
        res = await get_dispatcher().dispatch("1", method, params, ctx or self.owner)
        if not res.ok:
            assert res.error is not None
            raise RpcHandlerError(res.error.code, res.error.message)
        return res.payload

    async def approval(self, conn_id: str) -> dict[str, Any]:
        described = await self.call("node.describe", {"id": conn_id})
        assert [n for n in (await self.call("node.list", {}))["nodes"] if n["id"] == conn_id] == [
            described
        ]
        return dict(described["approval"])


@pytest.fixture
def gw(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Gateway:
    return _Gateway(monkeypatch, tmp_path)


async def test_a_blanket_approval_leaves_dangerous_commands_out(gw: _Gateway) -> None:
    gw.node(
        "n",
        ["notify", "open", "system.run", "camera.snap", "screen.capture"],
        caps=["clipboard"],
        permissions={"screen.capture": True},
    )
    described = await gw.call("node.describe", {"id": "n"})
    assert described["deviceId"] == "dev-1" and described["approval"] == _NO_APPROVAL

    after = await gw.call("node.pair.approve", {"id": "n"})
    approval = after["approval"]
    # What was not named is not approved, so the node still waits for it.
    assert approval["state"] == "pending"
    assert approval["commands"] == ["notify", "open"]
    assert approval["caps"] == ["clipboard"]
    assert approval["permissions"] == {"screen.capture": True}
    assert approval["scope"] == "write"
    assert isinstance(approval["decidedAt"], int)
    assert after["commands"] == ["camera.snap", "notify", "open", "screen.capture", "system.run"]
    assert await gw.approval("n") == approval

    named = await gw.call(
        "node.pair.approve", {"id": "n", "dangerous": ["camera.snap", "screen.capture"]}
    )
    assert named["approval"]["state"] == "pending" and named["approval"]["scope"] == "write"
    assert named["approval"]["commands"] == ["camera.snap", "notify", "open", "screen.capture"]

    everything = await gw.call(
        "node.pair.approve",
        {"id": "n", "dangerous": ["camera.snap", "screen.capture", "system.run"]},
    )
    assert everything["approval"]["state"] == "approved"
    assert everything["approval"]["scope"] == "admin"
    assert everything["approval"]["commands"] == everything["commands"]

    # Approving again without the names takes them back: an approval is
    # exactly what the call that made it named.
    again = await gw.call("node.pair.approve", {"id": "n"})
    assert again["approval"]["commands"] == ["notify", "open"]

    listed = await gw.call("node.pair.list", {})
    assert listed == {
        "approvals": [
            {
                "deviceId": "dev-1",
                "state": "approved",
                "commands": ["notify", "open"],
                "caps": ["clipboard"],
                "permissions": {"screen.capture": True},
                "scope": "write",
                "decidedAt": again["approval"]["decidedAt"],
            }
        ]
    }


@pytest.mark.parametrize(
    ("commands", "scope"), [([], "pairing"), (["notify"], "write"), (["System.Run"], "write")]
)
async def test_scope_follows_what_was_approved(
    gw: _Gateway, commands: list[str], scope: str
) -> None:
    gw.node("n", commands)
    approval = (await gw.call("node.pair.approve", {"id": "n"}))["approval"]
    # ``System.Run`` is ``system.run`` however it is spelled: left out of a
    # blanket approval, so nothing is approved and the tier stays at pairing.
    if commands == ["System.Run"]:
        assert (approval["state"], approval["commands"], approval["scope"]) == (
            "pending",
            [],
            "pairing",
        )
        named = await gw.call("node.pair.approve", {"id": "n", "dangerous": ["System.Run"]})
        assert named["approval"]["scope"] == "admin" and named["approval"]["state"] == "approved"
        return
    assert (approval["state"], approval["commands"], approval["scope"]) == (
        "approved",
        commands,
        scope,
    )


@pytest.mark.parametrize(
    "dangerous",
    [
        ["notify"],  # not a dangerous command: a blanket approval covers it
        ["camera.snap"],  # dangerous, and not declared
        ["SYSTEM.RUN"],  # not the name the node declared
        "system.run",
        [7],
        ["system.run"] * 65,
    ],
)
async def test_only_declared_dangerous_commands_can_be_named(gw: _Gateway, dangerous: Any) -> None:
    gw.node("n", ["notify", "system.run"])
    with pytest.raises(RpcHandlerError) as refused:
        await gw.call("node.pair.approve", {"id": "n", "dangerous": dangerous})
    assert refused.value.code in {"node.pair.invalid", "INVALID_REQUEST"}
    assert await gw.approval("n") == _NO_APPROVAL


async def test_a_node_cannot_widen_its_own_approval(gw: _Gateway) -> None:
    gw.node("first", ["notify"], caps=["clipboard"], permissions={"mic": False})
    approved = (await gw.call("node.pair.approve", {"id": "first"}))["approval"]
    assert approved["state"] == "approved"
    gw.registry.unregister("first")

    # The same device comes back declaring more of each kind, one at a time.
    for conn_id, wider in (
        ("more-commands", {"commands": ["notify", "open"]}),
        ("a-dangerous-one", {"commands": ["notify", "system.run"]}),
        ("more-caps", {"caps": ["clipboard", "location"]}),
        ("a-new-permission", {"permissions": {"mic": False, "screen": False}}),
        ("a-permission-granted", {"permissions": {"mic": True}}),
    ):
        fields: dict[str, Any] = {
            "commands": ["notify"],
            "caps": ["clipboard"],
            "permissions": {"mic": False},
            **wider,
        }
        gw.node(conn_id, fields.pop("commands"), **fields)
        approval = await gw.approval(conn_id)
        assert approval == {**approved, "state": "pending"}, conn_id
        gw.registry.unregister(conn_id)

    # Declaring less than what was approved needs nothing new.
    gw.node("less", [])
    assert await gw.approval("less") == approved
    # Nothing a node declared was written anywhere.
    assert (await gw.call("node.pair.list", {}))["approvals"][0]["commands"] == ["notify"]
    assert gw.restart().get("dev-1") is not None
    assert await gw.approval("less") == approved


async def test_an_approval_needs_a_device_that_signed_the_connection(gw: _Gateway) -> None:
    gw.node("no-device", ["notify"], device_id=None, signed=False)
    gw.node("session-only", ["notify"], signed=False)
    gw.node("an-agent", ["notify"], agent=AgentBinding(via="process"))
    gw.devices.standings["dev-3"] = "provisional"
    gw.node("unchecked", ["notify"], device_id="dev-3")
    gw.node("revoked", ["notify"], device_id="dev-gone")
    for conn_id in ("no-device", "session-only", "an-agent", "unchecked", "revoked"):
        described = await gw.call("node.describe", {"id": conn_id})
        assert described["deviceId"] is None and described["approval"] == _NO_APPROVAL
        for method in ("node.pair.approve", "node.pair.reject"):
            with pytest.raises(RpcHandlerError) as refused:
                await gw.call(method, {"id": conn_id})
            assert refused.value.code == "node.identity_required", (conn_id, method)
    assert (await gw.call("node.pair.list", {})) == {"approvals": []}
    with pytest.raises(RpcHandlerError) as missing:
        await gw.call("node.pair.approve", {"id": "nobody"})
    assert missing.value.code == "node.unavailable"


async def test_an_approval_is_the_devices_not_the_connections(gw: _Gateway) -> None:
    gw.node("a", ["notify"])
    gw.node("b", ["notify"], device_id="dev-2")
    await gw.call("node.pair.approve", {"id": "a"})
    assert (await gw.approval("a"))["state"] == "approved"
    assert await gw.approval("b") == _NO_APPROVAL
    # The same device on another connection is the same node.
    gw.node("a-again", ["notify"])
    assert (await gw.approval("a-again"))["state"] == "approved"
    # An approval made for a device that has since stopped standing counts for nobody.
    del gw.devices.standings["dev-1"]
    assert await gw.approval("a") == _NO_APPROVAL


async def test_reject_and_remove(gw: _Gateway) -> None:
    gw.node("n", ["notify"])
    await gw.call("node.pair.approve", {"id": "n"})
    rejected = (await gw.call("node.pair.reject", {"id": "n"}))["approval"]
    assert rejected["state"] == "rejected"
    assert (rejected["commands"], rejected["caps"], rejected["scope"]) == ([], [], None)
    gw.restart()
    assert (await gw.approval("n"))["state"] == "rejected"
    assert await gw.call("node.pair.remove", {"deviceId": "dev-1"}) == {"removed": True}
    assert await gw.call("node.pair.remove", {"deviceId": "dev-1"}) == {"removed": False}
    assert await gw.approval("n") == _NO_APPROVAL
    with pytest.raises(RpcHandlerError):
        await gw.call("node.pair.remove", {})


async def test_only_the_operator_decides(gw: _Gateway) -> None:
    node = gw.node("n", ["notify"])
    callers = {
        "the node": node.access,
        "an agent": _access(ConnectionSurface.CONTROL, agent=AgentBinding(via="token")),
        "nobody proved": _access(ConnectionSurface.CONTROL),
        # A paired device elsewhere reads and takes away, and does not approve.
        "a device": _access(ConnectionSurface.CONTROL, "device", device_id="dev-2"),
        "a browser": _access(ConnectionSurface.CONTROL, "device_session", device_id="dev-2"),
        # The gateway token from another machine, and an operator file or a
        # console proof that did not come from this one, do not approve either.
        "a remote token": _access(ConnectionSurface.CONTROL, "remote", local=False),
        "a carried file": _access(ConnectionSurface.CONTROL, "file", local=False),
        "a carried proof": _access(ConnectionSurface.CONTROL, "proof"),
    }
    reads = {"a device", "a browser", "a remote token", "a carried file", "a carried proof"}
    for who, access in callers.items():
        ctx = RpcContext(conn_id="x", access=access)
        with pytest.raises(RpcHandlerError):
            await gw.call("node.pair.approve", {"id": "n"}, ctx)
        assert gw.approvals.get("dev-1") is None, who
        if who in reads:
            continue
        for method, params in (
            ("node.pair.list", {}),
            ("node.pair.reject", {"id": "n"}),
            ("node.pair.remove", {"deviceId": "dev-1"}),
        ):
            with pytest.raises(RpcHandlerError):
                await gw.call(method, params, ctx)
    for via in ("device", "device_session"):
        table = DEVICE_METHOD_CLASSES[via]
        assert table["node.pair.approve"] == "refused"
        for method in ("node.pair.list", "node.pair.reject", "node.pair.remove"):
            assert table[method] == "session"
    device = RpcContext(conn_id="x", access=callers["a device"])
    rejected = await gw.call("node.pair.reject", {"id": "n"}, device)
    assert rejected["approval"]["state"] == "rejected"
    for via in ("file", "proof"):
        here = RpcContext(conn_id="x", access=_access(ConnectionSurface.CONTROL, via, local=True))
        approved = await gw.call("node.pair.approve", {"id": "n"}, here)
        assert approved["approval"]["state"] == "approved"


async def test_nothing_counts_while_the_vault_is_locked(gw: _Gateway) -> None:
    gw.node("n", ["notify"])
    await gw.call("node.pair.approve", {"id": "n"})
    gw.key = None
    gw.restart()
    assert await gw.approval("n") == {**_NO_APPROVAL, "state": "locked"}
    for method, params in (
        ("node.pair.approve", {"id": "n"}),
        ("node.pair.reject", {"id": "n"}),
        ("node.pair.remove", {"deviceId": "dev-1"}),
        ("node.pair.list", {}),
    ):
        with pytest.raises(RpcHandlerError) as locked:
            await gw.call(method, params)
        assert locked.value.code == "node.pair.locked", method
    gw.key = b"s" * 32
    assert (await gw.approval("n"))["state"] == "approved"


async def test_an_approval_that_was_not_saved_is_reported(gw: _Gateway) -> None:
    gw.path.parent.parent.joinpath("wallets").write_text("not a directory", encoding="utf-8")
    gw.node("n", ["notify"])
    with pytest.raises(RpcHandlerError) as failed:
        await gw.call("node.pair.approve", {"id": "n"})
    assert failed.value.code == "node.pair.not_persisted"
    assert await gw.approval("n") == _NO_APPROVAL
