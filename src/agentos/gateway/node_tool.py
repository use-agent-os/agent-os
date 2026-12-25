"""The node registry as the agent's ``node`` tool is given it.

The tool (``agentos.tools.builtin.node_tool``) holds no gateway state and runs no
check of its own that could stand in for the gateway's: it calls this, and
this calls :func:`agentos.gateway.node_invoke.invoke_node`, the one way a node
command is run. The agent is never the operator on the gateway's own machine,
so every call is made with ``local_operator=False`` and a dangerous command
(``node_approvals.is_dangerous``) is refused there whatever the tool let
through.

Nothing here reads a caller: which turns may use the tool at all is decided
before it gets this far (``tools.builtin.node_tool.node_tool_offered``).
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.node_approvals import is_dangerous
from agentos.gateway.node_invoke import invoke_node, invoke_refusal, online_nodes
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.tools.builtin.node_tool import NodeRefusedError


class AgentNodes:
    """What an agent's turn may see of the nodes, and the one thing it may ask of them."""

    def dangerous(self, command: str) -> bool:
        return is_dangerous(command)

    def nodes(self) -> list[dict[str, Any]]:
        """The connected nodes: an id, and for each declared command why it would be refused.

        Nothing a node's device holds (its id, its keys, the approval record)
        and nothing the peer wrote about itself beyond the names it declared.
        """
        return [
            {
                "id": conn.conn_id,
                "commands": [
                    {
                        "name": name,
                        "refusal": (invoke_refusal(conn, name, local_operator=False) or (None,))[0],
                    }
                    for name in conn.node_declaration["commands"]
                ],
            }
            for conn in online_nodes().values()
        ]

    async def invoke(
        self, node_id: Any, command: Any, params: Any, timeout_ms: Any
    ) -> dict[str, Any]:
        try:
            return await invoke_node(
                node_id, command, params, timeout_ms=timeout_ms, local_operator=False
            )
        except RpcHandlerError as exc:
            raise NodeRefusedError(str(exc.code)) from exc
