"""``sessions_send`` and ``sessions_yield`` as the model calls them: the reply.

The routing itself is covered in ``tests/test_session_messaging/test_replies.py``;
here the tools sit on a real runtime, real storage and the reply router, and
the checks are what the model is handed back and who the tool says is sending.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.gateway.config import GatewayConfig
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord
from agentos.session.storage import SessionStorage
from agentos.session_messaging import envelope, replies
from agentos.session_messaging.outbox import AWAITING, DROPPED, DurableOutbox
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.registry import get_default_registry
from agentos.tools.types import (
    CallerKind,
    PeerTurn,
    SafeToolError,
    ToolContext,
    ToolError,
    current_tool_context,
)

ASKED = "agent:main:webchat:asked"
ASKER = "agent:main:webchat:asker"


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
    """The pieces gateway boot hands the session tools, with scripted turns."""

    def __init__(self, storage: SessionStorage, manager: SessionManager) -> None:
        self.storage = storage
        self.manager = manager
        self.ran: list[Any] = []
        self.answers: dict[str, str] = {}
        self.gate: asyncio.Event | None = None
        ledger = _Ledger()
        # The asking turn of ``_asker()``: on record, and it ran with no ceiling.
        ledger.records["t-asker"] = AgentTaskRecord(
            task_id="t-asker", session_key=ASKER, agent_id="main", source_kind="web"
        )
        self.runtime = TaskRuntime(storage=ledger, turn_handler=self._turn, cancel_grace_s=0.0)
        self.router = replies.ReplyRouter(
            DurableOutbox(storage, replies.KIND),
            runtime=self.runtime,
            sessions=manager,
            read_answer=self._read_answer,
            origin_channel=None,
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

    async def _turn(self, run: Any) -> None:
        self.ran.append(run)
        if self.gate is not None and run.session_key == ASKED:
            await self.gate.wait()
        key = (run.envelope.input_provenance or {}).get("idempotency_key") or run.session_key
        self.answers[key] = f"answer to: {run.message}"

    async def _read_answer(self, session_key: str, request_key: str) -> str | None:
        return self.answers.get(request_key)

    def hold(self) -> asyncio.Event:
        self.gate = asyncio.Event()
        return self.gate

    async def settle(self) -> None:
        for _ in range(50):
            await asyncio.sleep(0)
            # A turn that ended is off ``_tasks`` while its hook still works.
            await self.runtime.wait_turn_ends()
            await self.router.drain()
            if not self.runtime._tasks and not self.runtime.turn_ends_in_flight:
                break
            await asyncio.sleep(0.005)
        await self.router.drain()

    async def spawned_by_the_asker(self) -> None:
        """Make the asked session one the asker spawned: all a confined caller reaches."""
        await self.storage.conn.execute(
            "UPDATE sessions SET spawned_by = ? WHERE session_key = ?", (ASKER, ASKED)
        )
        await self.storage.conn.commit()

    def turns_on(self, session_key: str) -> list[Any]:
        return [run for run in self.ran if run.session_key == session_key]


@pytest.fixture
async def gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Gateway]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    manager = SessionManager(storage, inject_time_prefix=False)
    for key in (ASKED, ASKER):
        await manager.create(key)
    gw = Gateway(storage, manager)
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)
    monkeypatch.setattr(sessions_tool, "_task_runtime", gw.runtime)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    monkeypatch.setattr(sessions_tool, "_peer_replies", gw.router)
    monkeypatch.setattr(sessions_tool, "_peer_counter", storage)
    yield gw
    await gw.settle()
    await storage.close()


def _asker(**fields: Any) -> ToolContext:
    return ToolContext(session_key=ASKER, agent_id="main", task_id="t-asker", **fields)


async def _call(ctx: ToolContext | None, tool: Any, **kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(ctx)
    try:
        return json.loads(await tool(**kwargs))
    finally:
        current_tool_context.reset(token)


async def _send(ctx: ToolContext | None, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("session_key", ASKED)
    kwargs.setdefault("message", "ping")
    return await _call(ctx, sessions_tool.sessions_send, **kwargs)


async def _yield(ctx: ToolContext | None, **kwargs: Any) -> dict[str, Any]:
    return await _call(ctx, sessions_tool.sessions_yield, **kwargs)


# -- sessions_send ----------------------------------------------------------


async def test_send_returns_the_reply_when_the_turn_ends_within_the_wait(gateway: Gateway) -> None:
    out = await _send(_asker(), wait_seconds=5)

    assert out["status"] == "replied"
    assert out["reply"] == "answer to: ping"
    assert out["reply_status"] == "succeeded"
    assert out["session_key"] == ASKED and out["task_id"]
    assert "truncated" not in out
    await gateway.settle()
    assert gateway.turns_on(ASKER) == []  # the answer is not delivered a second time


async def test_send_that_does_not_wait_is_pending_and_the_reply_comes_as_a_turn(
    gateway: Gateway,
) -> None:
    release = gateway.hold()

    out = await _send(_asker(), wait_seconds=0)

    assert out["status"] == "pending" and out["task_id"]
    assert out["note"] == sessions_tool._PENDING_NOTE
    release.set()
    await gateway.settle()
    [wake] = gateway.turns_on(ASKER)
    reply = envelope.from_provenance(wake.input_provenance)
    assert reply is not None and reply.message_kind == envelope.REPLY
    assert reply.in_reply_to == out["task_id"]


async def test_send_without_expect_reply_is_only_queued(gateway: Gateway) -> None:
    out = await _send(_asker(), expect_reply=False, wait_seconds=5)
    await gateway.settle()

    assert out["status"] == "queued"
    assert "reply" not in out and "note" not in out
    assert gateway.turns_on(ASKER) == []
    sent = envelope.from_provenance(gateway.turns_on(ASKED)[0].input_provenance)
    assert sent is not None and sent.message_kind == envelope.NOTIFY and sent.reply_to is None


async def test_a_long_reply_is_cut_and_says_so(gateway: Gateway) -> None:
    async def long_answer(_session_key: str, _request_key: str) -> str:
        return "x" * (replies.REPLY_MAX_CHARS + 500)

    gateway.router._read_answer = long_answer  # type: ignore[attr-defined]

    out = await _send(_asker(), wait_seconds=5)

    assert out["status"] == "replied" and out["truncated"] is True
    assert len(out["reply"]) <= replies.REPLY_MAX_CHARS + 200


@pytest.mark.parametrize("bad", [-1, 3601, True])
async def test_wait_seconds_out_of_range_is_refused_before_anything_is_sent(
    gateway: Gateway, bad: Any
) -> None:
    with pytest.raises(SafeToolError, match="wait_seconds"):
        await _send(_asker(), wait_seconds=bad)
    assert gateway.ran == []


def test_the_wait_is_the_tools_timeout() -> None:
    registered = get_default_registry().get("sessions_send")
    assert registered is not None
    spec = registered.spec
    assert spec.execution_timeout_argument == "wait_seconds"
    assert spec.execution_timeout_padding == 30.0
    assert {"wait_seconds", "expect_reply"} <= set(spec.parameters)
    assert spec.required == ["session_key", "message"]


async def test_without_a_reply_router_every_send_is_a_plain_delivery(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions_tool, "_peer_replies", None)
    monkeypatch.setattr(sessions_tool, "_peer_counter", None)

    out = await _send(_asker(), wait_seconds=5)

    assert out["status"] == "queued"


# -- who the tool says is sending -------------------------------------------


async def test_the_request_carries_the_callers_session_and_turn(gateway: Gateway) -> None:
    own = await gateway.manager.get_session(ASKER)

    await _send(_asker(), wait_seconds=5)

    sent = envelope.from_provenance(gateway.turns_on(ASKED)[0].input_provenance)
    assert sent is not None and sent.message_kind == envelope.REQUEST
    assert sent.source_session_key == ASKER
    assert sent.reply_to == envelope.ReplyTo(
        session_key=ASKER, session_id=own.session_id, task_id="t-asker"
    )
    assert sent.hop == 1


async def test_a_turn_started_by_a_peer_message_continues_that_exchange(gateway: Gateway) -> None:
    ctx = _asker(peer_conversation=PeerTurn(conversation_id="conv-1", hop=3))

    await _send(ctx, wait_seconds=5)

    sent = envelope.from_provenance(gateway.turns_on(ASKED)[0].input_provenance)
    assert sent is not None
    assert sent.conversation_id == "conv-1"
    assert sent.hop == 4


async def test_a_turn_answering_a_request_may_not_send_its_answer_back(gateway: Gateway) -> None:
    ctx = _asker(
        peer_conversation=PeerTurn(conversation_id="conv-1", hop=1, requester_session_key=ASKED)
    )

    with pytest.raises(ToolError, match="final answer"):
        await _send(ctx, wait_seconds=5)
    assert gateway.ran == []


async def test_an_exchange_past_its_hop_limit_is_refused(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"max_exchange_hops": 2}}),
    )
    ctx = _asker(peer_conversation=PeerTurn(conversation_id="conv-1", hop=2))

    with pytest.raises(ToolError, match="messages deep"):
        await _send(ctx, wait_seconds=5)
    assert gateway.ran == []


@pytest.mark.parametrize(
    "fields",
    [{"caller_kind": CallerKind.SUBAGENT}, {"scheduled_run": True}],
    ids=["subagent", "scheduled-run"],
)
async def test_a_run_that_ends_with_its_turn_is_told_to_wait_for_the_reply(
    gateway: Gateway, fields: dict[str, Any]
) -> None:
    await gateway.spawned_by_the_asker()
    release = gateway.hold()

    out = await _send(_asker(**fields), wait_seconds=0)

    assert out["status"] == "pending"
    assert out["note"] == sessions_tool._PENDING_INLINE_ONLY
    release.set()
    await gateway.settle()
    assert gateway.turns_on(ASKER) == []  # never woken later


# -- sessions_yield(task_id=...) ---------------------------------------------


async def test_yield_with_the_task_id_waits_for_the_reply_and_returns_it(gateway: Gateway) -> None:
    release = gateway.hold()
    pending = await _send(_asker(), wait_seconds=0)

    waiting = asyncio.create_task(_yield(_asker(), task_id=pending["task_id"], timeout_seconds=5))
    await asyncio.sleep(0.01)
    release.set()
    out = await waiting
    await gateway.settle()

    assert out == {
        "status": "replied",
        "session_key": ASKED,
        "task_id": pending["task_id"],
        "reply_status": "succeeded",
        "reply": "answer to: ping",
    }
    assert gateway.turns_on(ASKER) == []  # taken here, so not also delivered as a turn


async def test_yield_that_runs_out_leaves_the_reply_pending(gateway: Gateway) -> None:
    release = gateway.hold()
    pending = await _send(_asker(), wait_seconds=0)

    out = await _yield(_asker(), task_id=pending["task_id"], timeout_seconds=0)

    assert out["status"] == "pending" and out["task_id"] == pending["task_id"]
    assert out["waited"] is False
    release.set()
    await gateway.settle()
    assert len(gateway.turns_on(ASKER)) == 1


async def test_yield_for_a_reply_already_taken_says_nothing_is_pending(gateway: Gateway) -> None:
    replied = await _send(_asker(), wait_seconds=5)

    out = await _yield(_asker(), task_id=replied["task_id"], timeout_seconds=5)

    assert out["status"] == "not_pending" and out["task_id"] == replied["task_id"]


async def test_yield_cannot_take_another_sessions_reply(gateway: Gateway) -> None:
    release = gateway.hold()
    pending = await _send(_asker(), wait_seconds=0)
    stranger = ToolContext(session_key="agent:main:webchat:stranger", agent_id="main")

    out = await _yield(stranger, task_id=pending["task_id"], timeout_seconds=5)

    assert out["status"] == "not_pending"
    release.set()
    await gateway.settle()
    assert len(gateway.turns_on(ASKER)) == 1


async def test_a_subagent_gets_the_reply_through_yield_and_never_as_a_wake(
    gateway: Gateway,
) -> None:
    await gateway.spawned_by_the_asker()
    release = gateway.hold()
    ctx = _asker(caller_kind=CallerKind.SUBAGENT)
    pending = await _send(ctx, wait_seconds=0)
    release.set()
    await gateway.settle()

    out = await _yield(ctx, task_id=pending["task_id"], timeout_seconds=5)

    assert out["status"] == "replied" and out["reply"] == "answer to: ping"
    assert gateway.turns_on(ASKER) == []
    for state in (AWAITING, DROPPED):
        assert await gateway.storage.list_turn_deliveries(replies.KIND, state) == []


async def test_yield_for_a_reply_needs_the_reply_router(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions_tool, "_peer_replies", None)

    with pytest.raises(ToolError, match="not available"):
        await _yield(_asker(), task_id="t-1", timeout_seconds=1)
