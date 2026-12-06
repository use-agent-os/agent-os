"""``sessions_send(mode=...)``, ``sessions_cancel`` and ``subagents steer``.

One session driving the turn that runs on another: joining it, stopping it
for a message of its own, stopping it, taking a queued message back. A real
``TaskRuntime``, session manager and reply router; the turns are scripted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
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
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    authority_from_context,
    authority_to_metadata,
)
from agentos.tools.builtin import agents as agents_tool
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.policy_config import _TOOL_GROUPS
from agentos.tools.registry import get_default_registry
from agentos.tools.types import (
    CallerKind,
    OperatorOrigin,
    SafeToolError,
    ToolContext,
    ToolError,
    current_tool_context,
)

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

    async def checked(self) -> None:
        """The held turn looks for a steering message once; returns when it has."""
        before = len(self.took)
        self.check.set()
        for _ in range(1000):
            if not self.check.is_set() and (not self.steerable or len(self.took) > before):
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the running turn never looked for a steering message")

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
    await gateway.checked()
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


CALLERS = {
    "agent": {},
    "web_console": {"caller_kind": CallerKind.WEB},
    "cli_console": {"caller_kind": CallerKind.CLI},
    "proved_operator": {
        "caller_kind": CallerKind.WEB,
        "operator_origin": OperatorOrigin(surface="web"),
    },
    "agent_connection": {"caller_kind": CallerKind.WEB, "agent_connection": True},
}


@pytest.mark.parametrize("caller", sorted(CALLERS))
@pytest.mark.parametrize("mode", ["steer", "preempt"])
async def test_control_none_binds_every_caller_the_console_agent_included(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, caller: str, mode: str
) -> None:
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"control": "none"}}),
    )
    ctx = _parent(**CALLERS[caller])
    work = await gateway.running_on(_child_route(ctx))

    out = await _send(ctx, mode=mode)

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")
    assert "none" in out["mode_note"]
    with pytest.raises(SafeToolError, match="none"):
        await _cancel(ctx)
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    assert gateway.took == []
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


@pytest.mark.parametrize("caller", ["web_console", "cli_console", "proved_operator"])
async def test_the_console_agent_does_not_drive_a_session_it_did_not_spawn(
    gateway: Gateway, caller: str
) -> None:
    """The default (``tree``) is asked of the operator's console too."""
    ctx = _parent(**CALLERS[caller])
    ceiling = authority_from_context(ctx)
    work = await gateway.running_on(
        build_subagent_route_envelope(
            session_key=STRANGER, parent_session_key="agent:other:main", authority=ceiling
        )
    )

    out = await _send(ctx, session_key=STRANGER, mode="steer", message="a hint")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")
    with pytest.raises(SafeToolError, match="did not spawn"):
        await _cancel(ctx, session_key=STRANGER)
    await gateway.checked()
    assert gateway.took == [None]
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


@pytest.mark.parametrize("caller", sorted(CALLERS))
async def test_no_caller_steers_or_stops_its_own_session(gateway: Gateway, caller: str) -> None:
    ctx = _parent(**CALLERS[caller])
    route = replace(
        _child_route(ctx), session_key=PARENT, input_provenance={"kind": "runtime_send"}
    )
    work = await gateway.running_on(route)

    out = await _send(ctx, session_key=PARENT, mode="preempt")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")
    with pytest.raises(SafeToolError, match="its own"):
        await _cancel(ctx, session_key=PARENT)
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)


# -- a person's turn on a session the caller spawned ---------------------------------


def _persons_turn(kind: str) -> RouteEnvelope:
    """A turn a person started on the child: its parent has no say over it."""
    source, provenance = {
        "channel": (SourceKind.CHANNEL, "channel_message"),
        "cron": (SourceKind.CRON, "cron_job"),
        "device_session": (SourceKind.WEB, "web_message"),
        "console": (SourceKind.WEB, "web_message"),
    }[kind]
    route = RouteEnvelope(
        source_kind=source,
        source_name=source.value,
        agent_id="main",
        session_key=CHILD,
        input_provenance={"kind": provenance},
    )
    if kind == "device_session":
        # A browser signed in with a passkey: the console under a device ceiling.
        ceiling = authority_from_context(_parent(allowed_tools=frozenset({"read_file"})))
        route = replace(
            route,
            metadata={**route.metadata, AUTHORITY_METADATA_KEY: authority_to_metadata(ceiling)},
        )
    return route


@pytest.mark.parametrize("kind", ["channel", "cron", "device_session", "console"])
async def test_a_parent_does_not_drive_a_persons_turn_on_its_child(
    gateway: Gateway, kind: str
) -> None:
    work = await gateway.running_on(_persons_turn(kind))

    for mode in ("steer", "preempt"):
        out = await _send(_parent(), mode=mode, message=f"{mode} it")
        assert (out["mode"], out["mode_reason"]) == ("followup", "operator_turn"), mode
    with pytest.raises(SafeToolError, match="a person's own"):
        await _cancel(_parent())

    await gateway.checked()
    assert gateway.took == [None]
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    assert gateway.status(work) == AgentTaskStatus.SUCCEEDED


# -- the turn changes while a message is being sent ------------------------------------


class _SwapsTheTurn:
    """Counts the message, and meanwhile the running turn ends and a person's begins."""

    def __init__(self, gateway: Gateway, inner: Any) -> None:
        self.gateway = gateway
        self.inner = inner
        self.typed: Any = None

    async def count_peer_message(self, *args: Any, **kwargs: Any) -> Any:
        gw = self.gateway
        if self.typed is None:
            gw.holding("typed")
            self.typed = await gw.runtime.enqueue(_persons_turn("console"), "typed")
            gw.hold["work"].set()
            await asyncio.wait_for(gw.started["typed"].wait(), timeout=2)
        return await self.inner.count_peer_message(*args, **kwargs)


async def test_a_preempt_decided_against_one_turn_does_not_stop_the_next(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await gateway.running_on(_child_route())
    swap = _SwapsTheTurn(gateway, gateway.storage)
    monkeypatch.setattr(sessions_tool, "_peer_counter", swap)

    out = await _send(_parent(), mode="preempt")

    assert (out["mode"], out["mode_reason"]) == ("followup", "running_turn_changed")
    assert "ended" in out["mode_note"]
    assert gateway.status(work) == AgentTaskStatus.SUCCEEDED
    assert gateway.status(swap.typed) == AgentTaskStatus.RUNNING
    gateway.hold["typed"].set()
    await gateway.settle()
    assert gateway.status(swap.typed) == AgentTaskStatus.SUCCEEDED
    assert gateway.messages_on(CHILD) == ["work", "typed", "new instruction"]


async def test_a_cancel_decided_against_one_turn_does_not_stop_the_next(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await gateway.running_on(_child_route())
    real = gateway.runtime.preempt
    typed: list[Any] = []

    async def preempt_later(session_key: str, **kwargs: Any) -> Any:
        gateway.holding("typed")
        typed.append(await gateway.runtime.enqueue(_persons_turn("console"), "typed"))
        gateway.hold["work"].set()
        await asyncio.wait_for(gateway.started["typed"].wait(), timeout=2)
        return await real(session_key, **kwargs)

    monkeypatch.setattr(gateway.runtime, "preempt", preempt_later)

    with pytest.raises(SafeToolError, match="no turn is running"):
        await _cancel(_parent())

    assert gateway.status(work) == AgentTaskStatus.SUCCEEDED
    assert gateway.status(typed[0]) == AgentTaskStatus.RUNNING
    gateway.hold["typed"].set()
    await gateway.settle()


# -- a steered turn is in the steering message's exchange ---------------------------------


async def test_a_turn_that_was_steered_sends_on_in_that_exchange(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parent steers, child sends back, parent steers again: one exchange, with its limits."""
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"max_exchange_hops": 3}}),
    )
    work = await gateway.running_on(_child_route())
    child = ToolContext(session_key=CHILD, agent_id="main", task_id=work.task_id)

    steer = await _send(_parent(), mode="steer", message="a hint")
    assert steer["mode"] == "steer"
    gateway.check.set()
    await gateway.runtime.wait(steer["task_id"], timeout=2)
    [taken] = gateway.took
    assert taken is not None

    # What the child sends from the steered turn is hop 2 of the parent's conversation.
    grandchild = "agent:main:subagent:grandchild"
    await gateway.manager.create(grandchild)
    await gateway.storage.conn.execute(
        "UPDATE sessions SET spawned_by = ? WHERE session_key = ?", (CHILD, grandchild)
    )
    await gateway.storage.conn.commit()
    on = await _send(child, session_key=grandchild, message="pass it on")
    records = gateway.ledger.records
    sent = envelope.from_provenance(records[on["task_id"]].details["input_provenance"])
    steered = envelope.from_provenance(records[steer["task_id"]].details["input_provenance"])
    assert sent is not None and steered is not None
    assert (sent.conversation_id, sent.hop) == (steered.conversation_id, 2)

    # A message steered in deeper moves the turn deeper: the limit holds.
    deep = replace(steered, hop=3, idempotency_key="peer:t:deep")
    again = await gateway.runtime.send(
        CHILD,
        "and this",
        provenance=deep.to_provenance(),
        authority=authority_from_context(_parent()),
        mode="steer",
        deferred_input=_written("and this"),
    )
    gateway.check.set()
    await gateway.runtime.wait(again.task_id, timeout=2)
    with pytest.raises(SafeToolError, match="3 messages deep"):
        await _send(child, session_key=grandchild, message="once more")

    gateway.hold["work"].set()
    await gateway.settle()


def _written(text: str) -> Any:
    async def _write() -> tuple[str, str | None]:
        return text, "m-steer"

    return _write


# -- preempt ---------------------------------------------------------------------


async def test_preempt_stops_the_running_turn_and_gets_the_answer(gateway: Gateway) -> None:
    work = await gateway.running_on(_child_route())
    queued = await gateway.runtime.send(CHILD, "queued by someone else")

    out = await _send(_parent(), mode="preempt", wait_seconds=5)

    assert out["status"] == "replied" and out["mode"] == "preempt"
    assert out["reply"] == "answer to: new instruction"
    await gateway.settle()
    assert gateway.status(work) == AgentTaskStatus.CANCELLED
    cancellation = gateway.ledger.records[work.task_id].details["cancellation"]
    assert cancellation["source"] == "preempt_by_parent"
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
        source_kind=SourceKind.WEB,
        source_name="web",
        agent_id="other",
        session_key=STRANGER,
        input_provenance={"kind": "web_message"},
    )
    work = await gateway.running_on(operator_turn)

    out = await _send(_parent(), session_key=STRANGER, mode="preempt")

    assert (out["mode"], out["mode_reason"]) == ("followup", "operator_turn")
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    with pytest.raises(SafeToolError, match="a person's own"):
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
    assert cancellation == {
        "source": "preempt_by_parent",
        "reason": f"stopped_by:{PARENT}",
        "by_session": PARENT,
    }
    assert gateway.status(queued) == AgentTaskStatus.SUCCEEDED
    # The session is still open.
    assert (await _send(_parent(), wait_seconds=5))["status"] == "replied"


async def test_cancel_stops_a_turn_still_running_on_a_closed_session(gateway: Gateway) -> None:
    """Closing ends what a session is sent, not the right to stop what it runs."""
    work = await gateway.running_on(_child_route())
    await gateway.storage.conn.execute(
        "UPDATE sessions SET lifecycle = 'closed' WHERE session_key = ?", (CHILD,)
    )
    await gateway.storage.conn.commit()

    out = await _cancel(_parent())

    assert out["status"] == "stopped" and out["task_id"] == work.task_id
    await gateway.settle()
    assert gateway.status(work) == AgentTaskStatus.CANCELLED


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


# -- subagents kill -------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["channel", "cron", "device_session", "console"])
async def test_kill_does_not_end_a_persons_turn_on_the_subagent(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(agents_tool, "_get_session_manager", lambda: gateway.manager)
    monkeypatch.setattr(agents_tool, "_get_task_runtime", lambda: gateway.runtime)
    work = await gateway.running_on(_persons_turn(kind))

    with pytest.raises(ToolError, match="a person's own"):
        await _subagents(_parent(), action="kill", session_key=CHILD)

    assert gateway.status(work) == AgentTaskStatus.RUNNING
    row = await gateway.manager.get_session(CHILD)
    assert row is not None and row.status != "killed"
    # Once that turn is over the subagent is the caller's to end again.
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    out = await _subagents(_parent(), action="kill", session_key=CHILD)
    assert out["status"] in ("killed", "closed")


async def test_kill_still_ends_a_subagents_own_run_whatever_control_says(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ending a subagent you started is not steering it: ``control`` does not gate it."""
    monkeypatch.setattr(agents_tool, "_get_session_manager", lambda: gateway.manager)
    monkeypatch.setattr(agents_tool, "_get_task_runtime", lambda: gateway.runtime)
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"control": "none"}}),
    )
    work = await gateway.running_on(_child_route())

    out = await _subagents(_parent(), action="kill", session_key=CHILD)

    assert out["status"] == "killed"
    await gateway.settle()
    assert gateway.status(work) == AgentTaskStatus.CANCELLED


# -- a person steers a run the caller started -----------------------------------------


async def test_a_run_a_person_steered_is_theirs_from_then_on(gateway: Gateway) -> None:
    """The child's own run takes a message a person typed into it: its parent,
    who could stop it a moment ago, no longer can, nor steer it."""
    work = await gateway.running_on(_child_route())

    async def _typed() -> tuple[str, str]:
        return "wait, keep dist", "row-typed"

    typed = await gateway.runtime.enqueue(
        replace(_persons_turn("console"), metadata=dict(_child_route().metadata)),
        "wait, keep dist",
        mode="steer",
        deferred_input=_typed,
    )
    gateway.check.set()
    await gateway.runtime.wait(typed.task_id, timeout=2)
    assert [taken.text for taken in gateway.took] == ["wait, keep dist"]

    for mode in ("steer", "preempt"):
        out = await _send(_parent(), mode=mode, message=f"{mode} it")
        assert (out["mode"], out["mode_reason"]) == ("followup", "operator_turn"), mode
    with pytest.raises(SafeToolError, match="a person's own"):
        await _cancel(_parent())
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    assert gateway.status(work) == AgentTaskStatus.SUCCEEDED


# -- a sibling of the same agent ---------------------------------------------------------

SIBLING = "agent:main:subagent:sibling"


async def test_a_sibling_of_the_same_agent_does_not_drive_the_child(gateway: Gateway) -> None:
    """Two subagents of one parent, the same agent: neither steers, preempts or
    stops the other's run (``control = "tree"`` is about who spawned whom)."""
    await gateway.manager.create(SIBLING)
    await gateway.storage.conn.execute(
        "UPDATE sessions SET spawned_by = ? WHERE session_key = ?", (PARENT, SIBLING)
    )
    await gateway.storage.conn.commit()
    gateway.ledger.records["t-sibling"] = AgentTaskRecord(
        task_id="t-sibling", session_key=SIBLING, agent_id="main", source_kind="system"
    )
    sibling = ToolContext(
        session_key=SIBLING,
        agent_id="main",
        task_id="t-sibling",
        caller_kind=CallerKind.SUBAGENT,
        subagent_depth=1,
    )
    work = await gateway.running_on(_child_route())

    for mode in ("steer", "preempt"):
        try:
            out = await _send(sibling, mode=mode, message=f"{mode} it")
        except ToolError:
            continue  # not even allowed to send there
        assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed"), mode
    with pytest.raises(ToolError):
        await _cancel(sibling)

    await gateway.checked()
    assert gateway.took == [None]
    assert gateway.status(work) == AgentTaskStatus.RUNNING
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    assert gateway.status(work) == AgentTaskStatus.SUCCEEDED
