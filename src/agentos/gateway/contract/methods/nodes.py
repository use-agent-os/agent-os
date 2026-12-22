"""Contract for the operator's node inventory."""

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class NodeId(WireModel):
    id: str


class OnlineNode(NodeId):
    connectedAt: int  # noqa: N815 - wire name
    caps: list[str]
    commands: list[str]
    permissions: dict[str, bool]


class NodeList(WireModel):
    nodes: list[OnlineNode]


SPECS = {
    "node.list": MethodSpec(params=NoParams, result=NodeList),
    "node.describe": MethodSpec(params=NodeId, result=OnlineNode),
}
PENDING: frozenset[str] = frozenset()
