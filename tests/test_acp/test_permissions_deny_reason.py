"""A coding harness's denied permission prompt carries the denial's reason.

ACP has no field for why a prompt was rejected: the bridge reads the denial
off the approval row, and the client sends it in the response's ``_meta`` in
the fixed wording ``Denied by <role>: "<reason>"``. It is never a prompt to the
harness, and an approval or a denial without a reason carries nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from acp.schema import PermissionOption, ToolCallUpdate
from acp_perm_helpers import make_queue, next_pending, perm_request

from agentos.acp.client import AgentOSAcpClient
from agentos.acp.permissions import ACP_APPROVAL_NAMESPACE, ApprovalQueuePermissionBridge
from agentos.acp.types import PermissionRequest
from agentos.application.approval_denial import denial_record
from agentos.gateway.config import AcpConfig

OPTIONS = [
    PermissionOption(option_id="a1", name="Allow", kind="allow_once"),
    PermissionOption(option_id="r1", name="Reject", kind="reject_once"),
]


async def test_the_bridge_reads_the_reason_off_a_denied_row(tmp_path) -> None:
    queue = make_queue(tmp_path)
    bridge = ApprovalQueuePermissionBridge(AcpConfig(permission_mode="approve-reads"), queue=queue)
    seen: set[str] = set()

    request = perm_request(tool_kind="edit", title="Edit a.py")
    task = asyncio.create_task(bridge.decide(request))
    row = await next_pending(queue, ACP_APPROVAL_NAMESPACE, seen=seen)
    queue.resolve(row["id"], False, denial=denial_record("coordinator", "use the\nfixture"))
    assert await task == "reject_once"
    assert request.denial == 'Denied by coordinator: "use the fixture"'

    plain = perm_request(tool_kind="edit", title="Edit b.py")
    task = asyncio.create_task(bridge.decide(plain))
    row = await next_pending(queue, ACP_APPROVAL_NAMESPACE, seen=seen)
    queue.resolve(row["id"], False)
    assert await task == "reject_once"
    assert plain.denial is None
    queue.close()


class _Bridge:
    def __init__(self, decision: str, denial: str | None) -> None:
        self.decision = decision
        self.denial = denial

    async def decide(self, request: PermissionRequest) -> Any:
        request.denial = self.denial
        return self.decision


def _client(bridge: _Bridge) -> AgentOSAcpClient:
    return AgentOSAcpClient(
        agent_id="claude", cwd="/w", session_key="agent:main:acp:1", permission_bridge=bridge
    )


async def test_the_rejection_carries_the_reason_in_meta() -> None:
    client = _client(_Bridge("reject_once", "Denied by owner: not on main"))
    events: list[Any] = []
    client.attach(events.append)
    resp = await client.request_permission("s1", ToolCallUpdate(tool_call_id="t1"), OPTIONS)
    assert resp.outcome.option_id == "r1"
    assert resp.field_meta == {"agentos": {"denial": "Denied by owner: not on main"}}
    wire = resp.model_dump(by_alias=True, exclude_none=True)
    assert wire["_meta"] == {"agentos": {"denial": "Denied by owner: not on main"}}
    assert events[-1].raw["denial"] == "Denied by owner: not on main"


async def test_an_approval_or_a_bare_denial_carries_nothing() -> None:
    allowed = await _client(_Bridge("allow_once", "Denied by owner: stale")).request_permission(
        "s1", ToolCallUpdate(tool_call_id="t1"), OPTIONS
    )
    assert allowed.outcome.option_id == "a1" and allowed.field_meta is None
    bare = await _client(_Bridge("reject_once", None)).request_permission(
        "s1", ToolCallUpdate(tool_call_id="t1"), OPTIONS
    )
    assert bare.outcome.option_id == "r1" and bare.field_meta is None
