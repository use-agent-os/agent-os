"""``sessions_send(mode=...)``, ``sessions_cancel`` and ``subagents steer``.

One session driving the turn that runs on another: joining it, stopping it
for a message of its own, stopping it, taking a queued message back. A real
``TaskRuntime``, session manager and reply router; the turns are scripted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.engine.steering import steering_for
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_subagent_route_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.session_messaging import envelope, replies
from agentos.session_messaging.outbox import AWAITING, DROPPED, PENDING, DurableOutbox
from agentos.tools.authority import authority_from_context
from agentos.tools.builtin import agents as agents_tool
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.policy_config import _TOOL_GROUPS
from agentos.tools.registry import get_default_registry
from agentos.tools.types import SafeToolError, ToolContext, ToolError, current_tool_context

PARENT = "agent:main:webchat:parent"
CHILD = "agent:main:subagent:child"
STRANGER = "agent:other:webchat:stranger"


class _Ledger:
    def __init__(self) -> None:
        self.records: dict[str, AgentTaskRecord] = {}

    async def create_agent_task(self, record: AgentTaskRecord) -> None:
        self.records[record.task_id] = record

    async def get_agent_task(self, task_id: str) -> Any:
        return self.records.get(task_id)

    async def list_agent_tasks(self, **_: Any) -> list[Any]:
        return list(self.records.values())

    async def update_agent_task(self, task_id: str, **fields: Any) -> None:
        record = self.records.get(task_id)
        if record is not None:
            for key, value in fields.items():
                setattr(record, key, value)


class Gateway:
    def __init__(self, storage: SessionStorage, manager: SessionManager) -> None:
        self.storage = storage
        self.manager = manager
        self.ledger = _Ledger()
        self.ledger.records["t-parent"] = AgentTaskRecord(
            task_id="t-parent", session_key=PARENT, agent_id="main", source_kind="web"
        )
        self.ran: list[Any] = []
        self.answers: dict[str, str] = {}
        self.hold: dict[str, asyncio.Event] = {}
        self.started: dict[str, asyncio.Event] = {}
        self.check = asyncio.Event()
        self.took: list[Any] = []
        self.steerable = True
        self.runtime = TaskRuntime(storage=self.ledger, turn_handler=self._turn, cancel_grace_s=0.0)
        self.outbox = DurableOutbox(storage, replies.KIND)
        self.router = replies.ReplyRouter(
            self.outbox, runtime=self.runtime, sessions=manager, read_answer=self._read_answer
        )
        self.runtime.set_turn_end_listener(self._turn_ended)

    async def _turn_ended(
        self, task_id: str, session_key: str, provenance: Any, status: str, reason: str | None
    ) -> None:
        await self.router.on_task_terminal(
            task_id=task_id,
            session_key=session_key,
            provenance=provenance,
            status=status,
            reason=reason,
        )

    async def _read_answer(self, session_key: str, request_key: str) -> str | None:
        return self.answers.get(request_key)

    async def _turn(self, run: Any) -> None:
        self.ran.append(run)
        key = (run.envelope.input_provenance or {}).get("idempotency_key") or run.message
        gate = self.hold.get(run.message)
        if gate is not None:
            source = steering_for(run.envelope.session_key) if self.steerable else None
            self.started[run.message].set()
            release = asyncio.ensure_future(gate.wait())
            while not release.done():
                check = asyncio.ensure_future(self.check.wait())
                await asyncio.wait({release, check}, return_when=asyncio.FIRST_COMPLETED)
                if check.done():
                    self.check.clear()
                    if source is not None:
                        self.took.append(await source.take())
                else:
                    check.cancel()
        self.answers[key] = f"answer to: {run.message}"

    def holding(self, message: str) -> asyncio.Event:
        self.hold[message] = asyncio.Event()
        self.started[message] = asyncio.Event()
        return self.hold[message]

    async def running_on(self, route: RouteEnvelope, message: str = "work") -> Any:
        """A turn running on the route's session, held until released."""
        self.holding(message)
        handle = await self.runtime.enqueue(route, message)
        await asyncio.wait_for(self.started[message].wait(), timeout=2)
        return handle

    async def settle(self) -> None:
        for _ in range(100):
            await asyncio.sleep(0)
            await self.router.drain()
            if all(t.reported.is_set() for t in self.runtime._tasks.values()):
                break
            await asyncio.sleep(0.005)
        await self.router.drain()

    def messages_on(self, session_key: str) -> list[str]:
        return [run.message for run in self.ran if run.envelope.session_key == session_key]

    def status(self, handle_or_id: Any) -> AgentTaskStatus:
        task_id = getattr(handle_or_id, "task_id", handle_or_id)
        return self.ledger.records[task_id].status


@pytest.fixture
async def gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Gateway]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    manager = SessionManager(storage, inject_time_prefix=False)
    for key in (PARENT, CHILD, STRANGER):
        await manager.create(key)
    await storage.conn.execute(
        "UPDATE sessions SET spawned_by = ? WHERE session_key = ?", (PARENT, CHILD)
    )
    await storage.conn.commit()
    gw = Gateway(storage, manager)
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)
    monkeypatch.setattr(sessions_tool, "_task_runtime", gw.runtime)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    monkeypatch.setattr(sessions_tool, "_peer_replies", gw.router)
    monkeypatch.setattr(sessions_tool, "_peer_counter", storage)
    yield gw
    for gate in gw.hold.values():
        gate.set()
    await gw.settle()
    await storage.close()


def _parent(**fields: Any) -> ToolContext:
    return ToolContext(session_key=PARENT, agent_id="main", task_id="t-parent", **fields)


def _child_route(ctx: ToolContext | None = None) -> RouteEnvelope:
    """The child's spawn route: it runs under its parent's ceiling."""
    return build_subagent_route_envelope(
        session_key=CHILD,
        parent_session_key=PARENT,
        parent_task_id="t-parent",
        authority=authority_from_context(ctx or _parent()),
    )


def _plain_route(session_key: str) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=session_key
    )


async def _call(ctx: ToolContext | None, tool: Any, **kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(ctx)
    try:
        return json.loads(await tool(**kwargs))
    finally:
        current_tool_context.reset(token)


async def _send(ctx: ToolContext | None, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("session_key", CHILD)
    kwargs.setdefault("message", "new instruction")
    kwargs.setdefault("wait_seconds", 0)
    return await _call(ctx, sessions_tool.sessions_send, **kwargs)


async def _cancel(ctx: ToolContext | None, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("session_key", CHILD)
    return await _call(ctx, sessions_tool.sessions_cancel, **kwargs)


# -- steer ---------------------------------------------------------------------


async def test_steer_is_read_by_the_running_turn_of_a_session_the_caller_spawned(
    gateway: Gateway,
) -> None:
    work = await gateway.running_on(_child_route())

    out = await _send(_parent(), mode="steer")

    assert out["status"] == "queued" and out["mode"] == "steer"
    assert "requested_mode" not in out
    gateway.check.set()
    await gateway.runtime.wait(out["task_id"], timeout=2)
    [taken] = gateway.took
    assert taken.text.startswith("<peer_message") and "new instruction" in taken.text
    # In the transcript as sent, with who sent it.
    rows = await gateway.manager.read_recent_transcript(CHILD, 5)
    [row] = [r for r in rows if r["role"] == "user"]
    assert row["content"] == "new instruction"
    sent = envelope.from_provenance(row["provenance_envelope"])
    assert sent is not None and sent.source_session_key == PARENT
    assert (sent.message_kind, sent.delivery_mode) == (envelope.NOTIFY, envelope.STEER)
    # No turn of its own, and no reply owed for it.
    assert gateway.messages_on(CHILD) == ["work"]
    assert await gateway.storage.list_turn_deliveries(replies.KIND, AWAITING) == []
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_steer_to_an_idle_session_is_an_ordinary_request(gateway: Gateway) -> None:
    out = await _send(_parent(), mode="steer", wait_seconds=5)

    assert out["status"] == "replied" and out["reply"] == "answer to: new instruction"
    assert (out["mode"], out["requested_mode"], out["mode_reason"]) == (
        "followup",
        "steer",
        "no_running_turn",
    )
    assert "followup" in out["mode_note"]


async def test_steer_to_a_session_the_caller_did_not_spawn_waits_its_turn(
    gateway: Gateway,
) -> None:
    work = await gateway.running_on(_plain_route(STRANGER))

    out = await _send(_parent(), session_key=STRANGER, mode="steer")

    assert out["status"] == "pending"
    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")
    assert "control" in out["mode_note"]
    gateway.check.set()
    await asyncio.sleep(0.02)
    assert gateway.took == [None]
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    await gateway.settle()
    assert gateway.messages_on(STRANGER) == ["work", "new instruction"]


async def test_steer_into_a_turn_with_more_authority_waits_its_turn(gateway: Gateway) -> None:
    # The child's turn runs under no ceiling narrower than the caller's own.
    wide = build_subagent_route_envelope(
        session_key=CHILD, parent_session_key=PARENT, parent_task_id="t-parent"
    )
    work = await gateway.running_on(wide)
    narrow = _parent(allowed_tools=frozenset({"sessions_send"}))

    out = await _send(narrow, mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "authority_not_covered")
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_control_none_turns_every_steer_into_a_followup(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"control": "none"}}),
    )
    work = await gateway.running_on(_child_route())

    out = await _send(_parent(), mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")
    assert "none" in out["mode_note"]
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


# -- preempt ---------------------------------------------------------------------


async def test_preempt_stops_the_running_turn_and_gets_the_answer(gateway: Gateway) -> None:
    work = await gateway.running_on(_child_route())
    queued = await gateway.runtime.send(CHILD, "queued by someone else")

    out = await _send(_parent(), mode="preempt", wait_seconds=5)

    assert out["status"] == "replied" and out["mode"] == "preempt"
    assert out["reply"] == "answer to: new instruction"
    await gateway.settle()
    assert gateway.status(work) == AgentTaskStatus.CANCELLED
    assert gateway.ledger.records[work.task_id].details["cancellation"]["source"] == "preempt"
    assert gateway.status(queued) == AgentTaskStatus.SUCCEEDED
    assert gateway.messages_on(CHILD) == ["work", "new instruction", "queued by someone else"]


async def test_a_session_does_not_preempt_the_operators_turn_even_when_pairs_allow_it(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate(
            {"session_access": {"control": "pairs", "control_pairs": [["main", "*"]]}}
        ),
    )
    operator_turn = RouteEnvelope(
        source_kind=SourceKind.WEB, source_name="web", agent_id="other", session_key=STRANGER
    )
    work = await gateway.running_on(operator_turn)

    out = await _send(_parent(), session_key=STRANGER, mode="preempt")

    assert (out["mode"], out["mode_reason"]) == ("followup", "operator_turn")
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    with pytest.raises(SafeToolError, match="operator"):
        await _cancel(_parent(), session_key=STRANGER)
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_a_pair_lets_a_session_steer_but_not_stop_a_turn_it_has_no_standing_over(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate(
            {"session_access": {"control": "pairs", "control_pairs": [["main", "*"]]}}
        ),
    )
    ceiling = authority_from_context(_parent(allowed_tools=frozenset({"read_file"})))
    stranger_turn = build_subagent_route_envelope(
        session_key=STRANGER, parent_session_key="agent:other:main", authority=ceiling
    )
    work = await gateway.running_on(stranger_turn)

    preempt = await _send(_parent(), session_key=STRANGER, mode="preempt")
    assert (preempt["mode"], preempt["mode_reason"]) == ("followup", "no_standing")
    steer = await _send(_parent(), session_key=STRANGER, mode="steer", message="a hint")
    assert steer["mode"] == "steer"

    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_an_unknown_mode_is_refused_before_anything_is_sent(gateway: Gateway) -> None:
    with pytest.raises(SafeToolError, match="followup, steer, preempt"):
        await _send(_parent(), mode="interrupt")
    assert gateway.ran == []


# -- sessions_cancel ---------------------------------------------------------------


async def test_cancel_stops_the_running_turn_and_leaves_the_queue(gateway: Gateway) -> None:
    work = await gateway.running_on(_child_route())
    queued = await gateway.runtime.send(CHILD, "queued by someone else")

    out = await _cancel(_parent())

    assert out == {"status": "stopped", "session_key": CHILD, "task_id": work.task_id}
    await gateway.settle()
    assert gateway.status(work) == AgentTaskStatus.CANCELLED
    cancellation = gateway.ledger.records[work.task_id].details["cancellation"]
    assert cancellation == {"source": "preempt", "reason": f"stopped_by:{PARENT}"}
    assert gateway.status(queued) == AgentTaskStatus.SUCCEEDED
    # The session is still open.
    assert (await _send(_parent(), wait_seconds=5))["status"] == "replied"


async def test_cancel_with_nothing_running_says_so(gateway: Gateway) -> None:
    with pytest.raises(SafeToolError, match="no turn is running"):
        await _cancel(_parent())


async def test_cancel_on_a_session_the_caller_did_not_spawn_is_refused(gateway: Gateway) -> None:
    work = await gateway.running_on(_plain_route(STRANGER))

    with pytest.raises(SafeToolError, match="did not spawn"):
        await _cancel(_parent(), session_key=STRANGER)

    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_a_sender_takes_its_own_queued_message_back(gateway: Gateway) -> None:
    work = await gateway.running_on(_child_route())
    sent = await _send(_parent())
    assert sent["status"] == "pending"

    out = await _cancel(_parent(), task_id=sent["task_id"])

    assert out["status"] == "withdrawn"
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    await gateway.settle()
    assert gateway.messages_on(CHILD) == ["work"]
    # Withdrawn by its own sender: nothing comes back to say so.
    assert gateway.messages_on(PARENT) == []
    assert await gateway.storage.list_turn_deliveries(replies.KIND, PENDING) == []
    [row] = await gateway.storage.list_turn_deliveries(replies.KIND, DROPPED)
    assert row["reason"] == replies.REASON_WITHDRAWN_BY_SENDER


async def test_a_message_whose_turn_started_is_not_withdrawn_and_still_answers(
    gateway: Gateway,
) -> None:
    gate = gateway.holding("new instruction")
    sent = await _send(_parent())
    await asyncio.wait_for(gateway.started["new instruction"].wait(), timeout=2)

    out = await _cancel(_parent(), task_id=sent["task_id"])

    assert out["status"] == "running" and "without task_id" in out["note"]
    gate.set()
    await gateway.settle()
    assert gateway.messages_on(PARENT) == ["answer to: new instruction"]


async def test_nobody_withdraws_another_senders_message(gateway: Gateway) -> None:
    work = await gateway.running_on(_child_route())
    theirs = await gateway.runtime.send(CHILD, "queued by someone else")
    stranger = ToolContext(session_key=STRANGER, agent_id="other", task_id="t-s")
    mine = await _send(_parent())

    with pytest.raises(SafeToolError, match="only its sender"):
        await _cancel(_parent(), task_id=theirs.task_id)
    with pytest.raises(SafeToolError, match="only its sender"):
        await _cancel(stranger, task_id=mine["task_id"])
    with pytest.raises(SafeToolError, match="only its sender"):
        await _cancel(_parent(), task_id="no-such-task")

    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    await gateway.settle()
    assert gateway.messages_on(CHILD) == ["work", "queued by someone else", "new instruction"]


async def test_cancel_is_a_session_tool() -> None:
    assert get_default_registry().get("sessions_cancel") is not None
    assert "sessions_cancel" in _TOOL_GROUPS["group:sessions"]


# -- subagents steer -----------------------------------------------------------------


async def _subagents(ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
    return await _call(ctx, agents_tool.subagents, **kwargs)


async def test_subagents_steer_reaches_the_running_turn(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agents_tool, "_get_session_manager", lambda: gateway.manager)
    monkeypatch.setattr(agents_tool, "_get_task_runtime", lambda: gateway.runtime)
    work = await gateway.running_on(_child_route())

    out = await _subagents(_parent(), action="steer", session_key=CHILD, message="use the cache")

    assert (out["action"], out["status"], out["mode"]) == ("steer", "queued", "steer")
    gateway.check.set()
    await gateway.runtime.wait(out["task_id"], timeout=2)
    [taken] = gateway.took
    assert "use the cache" in taken.text and taken.text.startswith("<peer_message")
    assert gateway.messages_on(CHILD) == ["work"]
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


async def test_subagents_steer_on_an_idle_subagent_starts_a_turn_and_says_so(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agents_tool, "_get_session_manager", lambda: gateway.manager)
    monkeypatch.setattr(agents_tool, "_get_task_runtime", lambda: gateway.runtime)

    out = await _subagents(_parent(), action="steer", session_key=CHILD, message="one more thing")

    assert (out["status"], out["mode"], out["mode_reason"]) == (
        "queued",
        "followup",
        "no_running_turn",
    )
    await gateway.settle()
    assert gateway.messages_on(CHILD) == ["one more thing"]
    # A steer asks for no answer: nothing is routed back to the parent.
    assert gateway.messages_on(PARENT) == []
    sent = envelope.from_provenance(gateway.ran[0].envelope.input_provenance)
    assert sent is not None and sent.source_tool == "subagents.steer"
    assert sent.message_kind == envelope.NOTIFY


async def test_tool_errors_are_tool_errors() -> None:
    assert issubclass(SafeToolError, ToolError)
