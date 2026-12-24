"""Contract for the operator's node inventory and the approvals recorded for it."""

from typing import Literal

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


SPECS = {
    "node.list": MethodSpec(params=NoParams, result=NodeList),
    "node.describe": MethodSpec(params=NodeId, result=OnlineNode),
    "node.pair.list": MethodSpec(params=NoParams, result=RecordedApprovals),
    "node.pair.approve": MethodSpec(params=NodeApproveParams, result=OnlineNode),
    "node.pair.reject": MethodSpec(params=NodeId, result=OnlineNode),
    "node.pair.remove": MethodSpec(params=NodeDeviceId, result=NodeApprovalRemoved),
}
PENDING: frozenset[str] = frozenset()
