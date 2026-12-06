"""An exchange between sessions keeps its depth through the turns it causes.

A turn another session's message started may spawn a subagent, yield, and be
woken by that subagent's report. Each of those turns is still part of the
exchange: a message sent from any of them is one hop deeper and counts
against the same limits. Without that, A -> B -> (B spawns C) -> C -> A ...
never reaches ``max_exchange_hops``.

Also here: what the gateway gives the reply router: the answer of the turn a
request started, read from the transcript by the request's key, and the
ceiling of an asking turn (or that there is no such turn on record).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.gateway.config import GatewayConfig
from agentos.gateway.peer_replies import build_peer_replies
from agentos.gateway.routing import (
    RouteEnvelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord
from agentos.session.storage import SessionStorage
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import service
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.session_access import sender_of
from agentos.tools.types import (
    CallerKind,
    PeerTurn,
    ToolAuthority,
    ToolContext,
    ToolError,
    TurnRequester,
    current_tool_context,
)

ASKED = "agent:main:webchat:asked"
ASKER = "agent:main:webchat:asker"
CHILD = "agent:main:subagent:child"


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


def _request(*, hop: int = 2, key: str = "peer:t:1", conversation: str = "conv-1") -> dict:
    return peer_envelope.PeerEnvelope(
        message_kind=peer_envelope.REQUEST,
        source_session_key=ASKER,
        target_session_key=ASKED,
        conversation_id=conversation,
        hop=hop,
        reply_to=peer_envelope.ReplyTo(session_key=ASKER),
        idempotency_key=key,
    ).to_provenance()


def _peer_started_context() -> Any:
    route = replace(build_web_route_envelope(session_key=ASKED), input_provenance=_request())
    return tool_context_from_envelope(route)


# -- the route of a derived turn ----------------------------------------------


def test_a_subagent_spawned_in_an_exchange_is_in_it_at_the_same_depth() -> None:
    parent = _peer_started_context()

    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key=CHILD,
            parent_session_key=ASKED,
            parent_task_id="t-parent",
            peer_exchange=parent.peer_conversation,
        )
    )

    # Same exchange, same depth; the child answers nobody's request itself.
    assert child.peer_conversation == PeerTurn(conversation_id="conv-1", hop=2)
    sender = sender_of(child)
    assert sender is not None
    assert (sender.conversation_id, sender.hop, sender.answers) == ("conv-1", 2, None)


def test_a_subagent_spawned_outside_an_exchange_starts_none() -> None:
    child = tool_context_from_envelope(
        build_subagent_route_envelope(session_key=CHILD, parent_session_key=ASKED)
    )

    assert child.peer_conversation is None


@pytest.mark.parametrize(
    "stored",
    [
        {"conversation_id": "conv-1", "hop": "2"},
        {"conversation_id": "conv-1", "hop": -1},
        {"conversation_id": "conv-1", "hop": True},
        {"conversation_id": 7, "hop": 2},
        "conv-1",
    ],
)
def test_an_exchange_on_a_route_that_does_not_read_is_none(stored: Any) -> None:
    route = build_subagent_route_envelope(session_key=CHILD, parent_session_key=ASKED)
    route.metadata[peer_envelope.EXCHANGE_METADATA_KEY] = stored

    assert tool_context_from_envelope(route).peer_conversation is None


def test_a_peers_own_message_counts_over_the_route_it_arrives_on() -> None:
    route = build_subagent_route_envelope(
        session_key=CHILD,
        parent_session_key=ASKED,
        peer_exchange=PeerTurn(conversation_id="old", hop=1),
    )
    route = replace(route, input_provenance=_request(hop=5, conversation="conv-2"))

    assert tool_context_from_envelope(route).peer_conversation == PeerTurn(
        conversation_id="conv-2", hop=5, requester_session_key=ASKER
    )


# -- sessions_spawn ------------------------------------------------------------


class _SpawnManager:
    has_agent_registry = True

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return {"id": agent_id}

    async def get_current_session(self) -> None:
        return None

    async def list_sessions(self, **_kwargs: Any) -> list:
        return []

    async def create(self, **_kwargs: Any) -> None:
        return None

    async def append_message(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _CapturingRuntime:
    def __init__(self) -> None:
        self.envelopes: list[RouteEnvelope] = []

    async def enqueue(self, envelope: RouteEnvelope, _task: str, **_kwargs: Any) -> Any:
        self.envelopes.append(envelope)
        return SimpleNamespace(task_id="t-1")


async def test_sessions_spawn_from_a_peer_started_turn_keeps_the_child_in_the_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _CapturingRuntime()
    monkeypatch.setattr(sessions_tool, "_session_manager", _SpawnManager())
    monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    token = current_tool_context.set(_peer_started_context())
    try:
        await sessions_tool.sessions_spawn(task="look into it")
    finally:
        current_tool_context.reset(token)

    [spawned] = runtime.envelopes
    assert tool_context_from_envelope(spawned).peer_conversation == PeerTurn(
        conversation_id="conv-1", hop=2
    )


# -- wakes -------------------------------------------------------------------------


class _Runtime:
    def __init__(self) -> None:
        self.ledger = _Ledger()
        self.ran: list[Any] = []
        self.runtime = TaskRuntime(storage=self.ledger, turn_handler=self._turn, cancel_grace_s=0.0)

    async def _turn(self, run: Any) -> None:
        self.ran.append(run)

    async def settle(self) -> None:
        for _ in range(200):
            await self.runtime.wait_turn_ends()
            if not self.runtime._tasks and not self.runtime.turn_ends_in_flight:
                return
            await asyncio.sleep(0.005)

    def exchange_of(self, index: int) -> PeerTurn | None:
        return tool_context_from_envelope(self.ran[index].envelope).peer_conversation


async def test_a_wake_of_a_peer_started_turn_stays_in_its_exchange() -> None:
    world = _Runtime()
    started = await world.runtime.send(ASKED, "do this", provenance=_request(hop=2))
    await world.settle()

    # Its subagent reports: the wake is a consequence of the peer-started turn.
    await world.runtime.send(
        ASKED,
        "the child is done",
        provenance={"kind": "subagent_announce"},
        origin_task_id=started.task_id,
    )
    await world.settle()

    assert world.exchange_of(1) == PeerTurn(conversation_id="conv-1", hop=2)


async def test_a_wake_of_a_wake_stays_in_the_exchange_after_a_restart() -> None:
    world = _Runtime()
    started = await world.runtime.send(ASKED, "do this", provenance=_request(hop=3))
    await world.settle()
    first = await world.runtime.send(
        ASKED, "one", provenance={"kind": "subagent_announce"}, origin_task_id=started.task_id
    )
    await world.settle()
    # The tasks are gone from memory: only the ledger says what they were.
    restarted = TaskRuntime(storage=world.ledger, turn_handler=world._turn, cancel_grace_s=0.0)
    world.runtime = restarted

    await restarted.send(
        ASKED, "two", provenance={"kind": "background_command"}, origin_task_id=first.task_id
    )
    await world.settle()

    assert world.exchange_of(2) == PeerTurn(conversation_id="conv-1", hop=3)


async def test_a_wake_of_a_turn_outside_any_exchange_starts_none() -> None:
    world = _Runtime()
    started = await world.runtime.send(ASKED, "hello")
    await world.settle()

    await world.runtime.send(
        ASKED, "done", provenance={"kind": "subagent_announce"}, origin_task_id=started.task_id
    )
    await world.settle()

    assert world.exchange_of(1) is None


async def test_a_plain_send_after_a_peers_message_is_not_that_message_again() -> None:
    # The peer's envelope belongs to its one turn: the session's next send
    # with no provenance of its own must not carry it (or its key) again.
    world = _Runtime()
    await world.runtime.send(ASKED, "do this", provenance=_request())
    await world.settle()

    await world.runtime.send(ASKED, "something else")
    await world.settle()

    assert peer_envelope.from_provenance(world.ran[1].envelope.input_provenance) is None
    assert world.exchange_of(1) is None


# -- the limit is reached through derived turns --------------------------------------


@pytest.fixture
async def sessions() -> Any:
    storage = SessionStorage(":memory:")
    await storage.connect()
    manager = SessionManager(storage, inject_time_prefix=False)
    for key in (ASKED, ASKER):
        await manager.create(key)
    yield storage, manager
    await storage.close()


async def test_a_child_of_a_peer_started_turn_is_stopped_at_the_hop_limit(
    sessions: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage, manager = sessions
    world = _Runtime()
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)
    monkeypatch.setattr(sessions_tool, "_task_runtime", world.runtime)
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"max_exchange_hops": 3}}),
    )
    monkeypatch.setattr(sessions_tool, "_peer_replies", None)
    monkeypatch.setattr(sessions_tool, "_peer_counter", storage)

    async def _send_as(ctx: Any) -> dict[str, Any]:
        token = current_tool_context.set(ctx)
        try:
            return json.loads(
                await sessions_tool.sessions_send(
                    session_key=ASKED, message="again", expect_reply=False
                )
            )
        finally:
            current_tool_context.reset(token)

    def _child_of(parent: Any) -> Any:
        ctx = tool_context_from_envelope(
            build_subagent_route_envelope(
                session_key=ASKER,
                parent_session_key=ASKED,
                peer_exchange=parent.peer_conversation,
            )
        )
        # Reaching ASKED is not what is under test.
        return replace(ctx, caller_kind=parent.caller_kind, authority_ceiling=None)

    # ASKED's turn was started by a message at hop 2; its child sends at hop 3.
    child = _child_of(_peer_started_context())
    assert (await _send_as(child))["status"] == "queued"
    await world.settle()
    sent = peer_envelope.from_provenance(world.ran[0].envelope.input_provenance)
    assert sent is not None and (sent.conversation_id, sent.hop) == ("conv-1", 3)

    # The turn that message started spawns in turn: its child is at the limit.
    grandchild = _child_of(tool_context_from_envelope(world.ran[0].envelope))
    with pytest.raises(ToolError, match="messages deep"):
        await _send_as(grandchild)


# -- what the gateway gives the reply router --------------------------------------


async def _append_turn(manager: SessionManager, key: str, provenance: Any, answer: str) -> None:
    await manager.append_message(key, role="user", content="q", provenance=provenance)
    if answer:
        await manager.append_message(key, role="assistant", content=answer)


async def test_the_answer_read_is_the_one_of_the_requests_own_turn(sessions: Any) -> None:
    storage, manager = sessions
    peer = build_peer_replies(
        storage=storage,
        session_manager=manager,
        task_runtime=SimpleNamespace(),
        completion_manager=None,
    )
    read = peer.router._read_answer
    await manager.append_message(ASKED, role="user", content="earlier")
    await manager.append_message(ASKED, role="assistant", content="an earlier answer")
    await _append_turn(manager, ASKED, _request(key="peer:b:1"), "the answer for b")
    await _append_turn(manager, ASKED, _request(key="peer:c:1"), "the answer for c")
    await _append_turn(manager, ASKED, _request(key="peer:d:1"), "")
    await manager.append_message(ASKED, role="user", content="later")
    await manager.append_message(ASKED, role="assistant", content="a later answer")

    assert await read(ASKED, "peer:b:1") == "the answer for b"
    assert await read(ASKED, "peer:c:1") == "the answer for c"
    assert await read(ASKED, "peer:d:1") == ""
    # Not in the transcript (compacted away, never written): not guessed.
    assert await read(ASKED, "peer:z:9") is None


async def test_the_ceiling_of_a_turn_on_no_record_is_not_no_ceiling() -> None:
    world = _Runtime()
    plain = await world.runtime.send(ASKED, "hello")
    bound = await world.runtime.send(
        ASKER, "hello", authority=ToolAuthority(allowed_tools=frozenset({"read_file"}))
    )
    await world.settle()

    assert await world.runtime.task_ceiling(plain.task_id) is None
    ceiling = await world.runtime.task_ceiling(bound.task_id)
    assert ceiling is not None and ceiling.allowed_tools == frozenset({"read_file"})
    with pytest.raises(LookupError):
        await world.runtime.task_ceiling("t-pruned")


# -- whose turn a send is from ----------------------------------------------------------


def test_a_persons_turn_is_a_persons_and_a_turn_the_runtime_started_is_not() -> None:
    def _sender(**fields: Any) -> service.Sender:
        sender = sender_of(ToolContext(session_key=ASKER, agent_id="main", **fields))
        assert sender is not None
        return sender

    assert _sender(requester=TurnRequester(sender_id="42")).for_person
    # A subagent's announce wake, a cron turn, a heartbeat: on the same chat
    # session, at depth 0, with nobody who asked.
    assert not _sender(caller_kind=CallerKind.CHANNEL).for_person
    assert not _sender().for_person


class _NoExtraContext:
    def extra_context_for(self, ctx: Any) -> dict[str, str]:
        return {}

    def merge(self, base: dict[str, str] | None, extra: dict[str, str] | None) -> Any:
        return {**(base or {}), **(extra or {})} or None


async def test_the_turn_a_request_starts_leaves_the_row_its_answer_is_read_by(
    sessions: Any,
) -> None:
    """The two halves joined: what the gateway asks of the turn a request
    starts, what the turn's input stage then writes, and what the reply
    router reads. Unit tests of each half passed while a live gateway
    answered every request with "cannot be told apart"."""
    from agentos.engine.turn_runner.input_stage import InputStage, InputStageInput
    from agentos.gateway.boot import build_task_runtime_run_kwargs

    storage, manager = sessions
    peer = build_peer_replies(
        storage=storage,
        session_manager=manager,
        task_runtime=SimpleNamespace(),
        completion_manager=None,
    )
    provenance = _request(key="peer:live:1")
    run = SimpleNamespace(
        agent_id="main",
        attachments=[],
        input_provenance=provenance,
        run_kind="default",
        no_memory_capture=False,
        fresh_user_session=False,
        ingress_pipeline_steps=(),
        semantic_message=None,
    )
    kwargs = build_task_runtime_run_kwargs(run, tool_context=object(), model="model")

    out = await InputStage(_NoExtraContext()).run(
        InputStageInput(
            message="what broke?",
            semantic_message=None,
            input_mode="user",
            persist_input=bool(kwargs.get("persist_input")),
            input_provenance=kwargs["input_provenance"],
            session_key=ASKED,
            tool_context=None,
            session_append=manager,
        )
    )
    await manager.append_message(ASKED, role="assistant", content="the cache")

    assert out.persisted_entry is not None
    assert "<peer_message" in out.runtime_message
    assert await peer.router._read_answer(ASKED, "peer:live:1") == "the cache"
    rows = await manager.read_recent_transcript(ASKED, 5)
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "what broke?"),
        ("assistant", "the cache"),
    ]
