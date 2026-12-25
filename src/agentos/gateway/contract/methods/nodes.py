"""Contract for the operator's node inventory, its approvals and invoking a command."""

from typing import Any, Literal

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class NodeId(WireModel):
    id: str


class NodeApproval(WireModel):
    """What the operator approved for a node's device. A record: it grants nothing."""

    state: Literal["none", "pending", "approved", "rejected", "locked"]
    commands: list[str]
    caps: list[str]
    permissions: dict[str, bool]
    scope: Literal["pairing", "write", "admin"] | None
    decidedAt: int | None  # noqa: N815 - wire name


class OnlineNode(NodeId):
    connectedAt: int  # noqa: N815 - wire name
    caps: list[str]
    commands: list[str]
    permissions: dict[str, bool]
    deviceId: str | None  # noqa: N815 - wire name
    approval: NodeApproval


class NodeList(WireModel):
    nodes: list[OnlineNode]


class NodeApproveParams(NodeId):
    dangerous: list[str] | None = None


class NodeDeviceId(WireModel):
    deviceId: str  # noqa: N815 - wire name


class RecordedApproval(NodeDeviceId):
    state: Literal["approved", "rejected"]
    commands: list[str]
    caps: list[str]
    permissions: dict[str, bool]
    scope: Literal["pairing", "write", "admin"] | None
    decidedAt: int  # noqa: N815 - wire name


class RecordedApprovals(WireModel):
    approvals: list[RecordedApproval]


class NodeApprovalRemoved(WireModel):
    removed: bool


class NodeInvokeParams(NodeId):
    command: str
    params: dict[str, Any] | None = None
    timeoutMs: int | None = None  # noqa: N815 - wire name


class NodeInvokeError(WireModel):
    """What a node said went wrong. The node's own words: data, not a gateway code."""

    code: str
    message: str


class NodeInvokeResult(NodeId):
    """A node's answer. ``result`` and ``error`` are the node's, passed on unread."""

    command: str
    ok: bool
    result: Any = None
    error: NodeInvokeError | None = None
    durationMs: int  # noqa: N815 - wire name


class NodeInvokeRequest(WireModel):
    """Payload of the ``node.invoke.request`` event the gateway sends a node."""

    invokeId: str  # noqa: N815 - wire name
    command: str
    params: dict[str, Any]
    timeoutMs: int  # noqa: N815 - wire name


class NodeInvokeAnswer(WireModel):
    """What a node sends back for one ``node.invoke.request``."""

    invokeId: str  # noqa: N815 - wire name
    ok: bool
    result: Any = None
    error: NodeInvokeError | None = None


class NodeInvokeAccepted(WireModel):
    accepted: bool


SPECS = {
    "node.list": MethodSpec(params=NoParams, result=NodeList),
    "node.describe": MethodSpec(params=NodeId, result=OnlineNode),
    "node.pair.list": MethodSpec(params=NoParams, result=RecordedApprovals),
    "node.pair.approve": MethodSpec(params=NodeApproveParams, result=OnlineNode),
    "node.pair.reject": MethodSpec(params=NodeId, result=OnlineNode),
    "node.pair.remove": MethodSpec(params=NodeDeviceId, result=NodeApprovalRemoved),
    "node.invoke": MethodSpec(params=NodeInvokeParams, result=NodeInvokeResult),
    "node.invoke.result": MethodSpec(params=NodeInvokeAnswer, result=NodeInvokeAccepted),
}
PENDING: frozenset[str] = frozenset()
