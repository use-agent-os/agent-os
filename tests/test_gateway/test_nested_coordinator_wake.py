"""A team coordinator that is itself a subagent: woken once, its answer passed up.

You ask main; main hands the job to a coordinator and yields; the coordinator
hands it to its specialists and yields. Every test drives the real
``TaskRuntime``, session store, wake outbox and completion manager; only the
model's part is scripted. What must hold:

* the coordinator is woken exactly once, when its last specialist is in, even
  though its own turn ended long before (its session is not finished: the
  yielding turn is not its answer);
* the wake turn runs as the subagent it is, under the ceiling it was spawned
  with, and its answer reaches main and then your chat, once;
* at any depth up to the spawn limit, with a failed specialist, and across a
  restart between the specialists finishing and the wake;
* a scheduled run still collects its children inside its turn and wakes
  nobody; a top-level parent is woken as before;
* stopping main while the team works stops all of it: no wake below, no
  answer in your chat, nobody left "running";
* a restart while the coordinator's turn runs (its yielding turn or its wake
  turn) reports it to main exactly once;
* whatever happens to a coordinator while it waits -- you stop main or it,
  main kills or steers it, the gateway restarts -- main hears from it exactly
  once, no wake is left owed, nobody is left "running", and nothing reaches
  your chat after a stop.

The rig runs the production session lifecycle listener, so session statuses
are asserted as the gateway writes them.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos import run_kinds
from agentos.agents.limits import MAX_SPAWN_DEPTH
from agentos.channels.command_replies import format_channel_success_reply
from agentos.engine.types import DoneEvent, TextDeltaEvent, ToolResultEvent
from agentos.gateway import run_abort, subagent_announce
from agentos.gateway.background_completion import (
    WAKE_FAILED_NOTICE,
    BackgroundCompletionManager,
)
from agentos.gateway.boot import _make_task_session_lifecycle_listener, _recover_subagent_wakes
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    ReplyTarget,
    RouteEnvelope,
    SourceKind,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc_sessions import _handle_sessions_delete, _handle_sessions_reset
from agentos.gateway.run_abort import abort_session_runs
from agentos.gateway.subagent_announce import (
    PARENT_FINISHED_REASON,
    PARENT_RECOVERING_REASON,
    PARENT_RECOVERY_EXPIRED_REASON,
    WAKE_UNDELIVERED_SOURCE,
    _task_cancel_source,
    _tracker,
    announce_subagent_completion,
    deliver_pending_wake,
    end_parent_of_dropped_wake,
    reconcile_awaiting_wakes,
    settle_wakes_held_for_recovery,
)
from agentos.gateway.subagent_wakes import (
    MAX_PENDING_AGE_S,
    SubagentWakeOutbox,
    SubagentWakeWorker,
    group_key,
    set_wake_outbox,
    subagent_wake_delivery_id,
)
from agentos.gateway.task_runtime import TERMINAL_STATUSES, TaskRuntime
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, DeliveryMode, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.storage import CHILD_REPORT_KEY, SessionStorage, StaleEpochError
from agentos.tools.authority import AUTHORITY_METADATA_KEY
from agentos.tools.builtin import agents as agents_tool
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import current_tool_context
from tests.test_gateway.wake_rows import wake_row, wake_rows

MAIN = "agent:main:webchat:team-flow"
#: How a turn somebody else puts on a subagent starts (``subagents steer``).
ASIDE = "ASIDE:"
CRON = "cron:job-1:run:r1"
CHAT = "4242"


@pytest.fixture(autouse=True)
def no_agent_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Notices name an agent by its id here.

    The registry is process-wide, and a test that booted a gateway earlier in
    the same worker leaves its own behind.
    """
    monkeypatch.setattr(agents_tool, "_agent_registry", None)


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


#: How long a wait for something that must happen may take, in seconds.
#:
#: Every such wait here returns the moment its condition holds, so a pass
#: costs none of this. It is only how long a starved machine is given before
#: "it never happened" is the verdict. Five seconds was not enough: a Windows
#: runner with a slow disk took a second or more for each step of a team's
#: turn (its own fixture, which only opens a database, took ten), and the
#: longest chains, the ones with a steered turn in them, ran out of it while
#: the gateway was still working through them. A short ``asyncio.sleep`` that
#: lets "nothing more happens" be seen is a different thing and is not this.
_PATIENCE = 60.0


async def _until(predicate: Callable[[], bool], what: str, timeout: float = _PATIENCE) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.01)


class _Chat:
    """Your chat: the channel adapter the completion manager delivers to."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    def get(self, name: str) -> Any:
        return self if name == "tg" else None

    async def send(self, message: Any) -> None:
        self.sent.append(message)

    def texts(self) -> list[str]:
        return [str(m.content) for m in self.sent]


class _Team:
    """The model's part. *plan* maps a role to the roles it hands work to.

    A role with helpers spawns them all and yields; its wake turn answers with
    a summary that carries what its helpers said. A role without helpers
    answers once its gate opens (or fails, when listed in *failing*).

    A role in *second_wave* hands that work out from its first wake turn and
    yields again; its next wake answers. A role in *hold_after_yield* stays in
    its yielding turn until ``after_yield`` is set; one in *hold_wake* stays in
    its answering wake turn until ``wake_gate`` is set.

    A turn whose message starts with :data:`ASIDE` is somebody else's
    (``subagents steer``, a message typed into the session): it is answered
    on the spot and kept apart, in ``asides``; with *hold_asides* it stays in
    its turn until ``aside_gate`` is set.
    """

    def __init__(
        self,
        manager: SessionManager,
        plan: dict[str, list[str]],
        *,
        top: str = MAIN,
        failing: frozenset[str] = frozenset(),
        fail_after_yield: frozenset[str] = frozenset(),
        second_wave: dict[str, list[str]] | None = None,
        hold_after_yield: frozenset[str] = frozenset(),
        hold_wake: frozenset[str] = frozenset(),
        hold_asides: bool = False,
    ) -> None:
        self.manager = manager
        self.plan = plan
        self.top = top
        self.failing = failing
        self.fail_after_yield = fail_after_yield
        self.second_wave = second_wave or {}
        self.hold_after_yield = hold_after_yield
        self.hold_wake = hold_wake
        self.after_yield = asyncio.Event()
        self.wake_gate = asyncio.Event()
        self.aside_gate = asyncio.Event()
        if not hold_asides:
            self.aside_gate.set()
        self.roles: dict[str, str] = {top: "main"}
        self.turns: list[tuple[str, str, str, dict[str, Any]]] = []
        self.asides: list[tuple[str, str, str]] = []
        self.gate = asyncio.Event()
        self.inline_results: dict[str, str] = {}

    def keys(self, role: str) -> list[str]:
        return [key for key, r in self.roles.items() if r == role]

    def key(self, role: str) -> str:
        (key,) = self.keys(role)
        return key

    def turns_of(self, role: str) -> list[tuple[str, dict[str, Any]]]:
        keys = set(self.keys(role))
        return [(kind, meta) for key, kind, _msg, meta in self.turns if key in keys]

    def messages_of(self, role: str) -> list[str]:
        keys = set(self.keys(role))
        return [msg for key, _kind, msg, _meta in self.turns if key in keys]

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            role = self.roles[run.session_key]
            if run.message.startswith(ASIDE):
                self.asides.append((run.session_key, run.run_kind, run.message))
                await self.aside_gate.wait()
                await self.manager.append_message(
                    run.session_key, role="assistant", content=f"{role}: noted"
                )
                return
            self.turns.append(
                (run.session_key, run.run_kind, run.message, dict(run.envelope.metadata))
            )
            turn = sum(1 for key, *_ in self.turns if key == run.session_key)
            helpers = self.plan.get(role, [])
            wave = (
                helpers
                if turn == 1
                else self.second_wave.get(role, [])
                if turn == 2 and helpers
                else []
            )
            if wave:
                for helper in wave:
                    spawned = json.loads(await sessions_tool.sessions_spawn(task=f"role={helper}"))
                    self.roles[spawned["session_key"]] = helper
                yielded = await sessions_tool.sessions_yield()
                if role in self.hold_after_yield:
                    await self.after_yield.wait()
                if role in self.fail_after_yield:
                    raise RuntimeError(f"{role} broke after handing off")
                if '"status": "yielded"' in yielded:
                    reply = f"{role}: handed off"
                else:  # a scheduled run: the results came back in this turn
                    self.inline_results[role] = yielded
                    reply = f"{role.upper()}-SUMMARY inline"
            elif helpers:
                if role in self.hold_wake:
                    await self.wake_gate.wait()
                carried = " | ".join(
                    line for line in run.message.splitlines() if "SUMMARY" in line or "DONE" in line
                )
                status = next(
                    (line for line in run.message.splitlines() if line.startswith("Subagents:")),
                    "",
                )
                reply = f"{role.upper()}-SUMMARY ({status}) [{carried}]"
            else:
                await self.gate.wait()
                if role in self.failing:
                    raise RuntimeError(f"{role} broke")
                reply = f"{role.upper()}-DONE"
            await self.manager.append_message(run.session_key, role="assistant", content=reply)
            if run.stream_event_sink is not None:
                await run.stream_event_sink({"kind": "done", "text": reply})
        finally:
            current_tool_context.reset(token)


async def _no_events(*_args: Any) -> None:
    return None


class _Ledger:
    """The runtime's view of the store; a crashed process writes nothing more."""

    def __init__(self, storage: SessionStorage) -> None:
        self._storage = storage
        self.dead = False

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._storage, name)
        if self.dead and name.startswith(("update_", "upsert_", "create_", "insert_", "record_")):

            async def _lost(*_args: Any, **_kwargs: Any) -> None:
                return None

            return _lost
        return attr


class _Rig:
    """One gateway process: runtime, announce, wake outbox, completion manager."""

    def __init__(self, storage: SessionStorage, team: _Team, chat: _Chat) -> None:
        self.storage = storage
        self.team = team
        self.manager = team.manager
        self.chat = chat
        self.outbox = SubagentWakeOutbox(storage)
        self.completion = BackgroundCompletionManager(
            session_manager=self.manager, channel_manager_ref=lambda: chat
        )
        self.ledger = _Ledger(storage)
        #: Announces under way: a turn's ledger row is terminal before its end is reported.
        self.announcing = 0
        #: What an announce raised (the runtime only logs it).
        self.announce_errors: list[Exception] = []
        self.runtime = TaskRuntime(
            storage=self.ledger,
            turn_handler=team,
            terminal_listener=self._announce,
            lifecycle_listener=_make_task_session_lifecycle_listener(
                session_manager=self.manager, event_emitter=_no_events
            ),
            max_concurrency=8,
            max_concurrent_children=8,
            running_heartbeat_interval_s=None,
        )

    async def _announce(self, event: Any) -> None:
        self.announcing += 1
        try:
            # As the gateway wires it: the announce can reach your chat too.
            await announce_subagent_completion(
                event,
                session_manager=self.manager,
                task_runtime=self.runtime,
                channel_manager=self.chat,
            )
        except Exception as exc:
            self.announce_errors.append(exc)
            raise
        finally:
            self.announcing -= 1

    async def wake_given_up(self, parent: str, parent_task_id: str | None, reason: str) -> None:
        """The outbox's drop listener, as the gateway installs it at boot."""
        await end_parent_of_dropped_wake(
            parent,
            parent_task_id,
            reason,
            session_manager=self.manager,
            task_runtime=self.runtime,
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.outbox.set_drop_listener(self.wake_given_up)
        set_wake_outbox(self.outbox)
        subagent_announce.set_background_completion_manager(self.completion)
        monkeypatch.setattr(sessions_tool, "_session_manager", self.manager)
        monkeypatch.setattr(sessions_tool, "_task_runtime", self.runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())

    async def ask(self, text: str, *, cron: bool = False, mode: str | None = None) -> str:
        if cron:
            envelope = RouteEnvelope(
                source_kind=SourceKind.CRON,
                source_name="cron",
                agent_id="main",
                session_key=CRON,
                metadata={"job_id": "job-1", "handler_key": "agent_run"},
            )
            await self.manager.get_or_create(CRON)
            handle = await self.runtime.enqueue(envelope, text, run_kind=run_kinds.CRON_TURN)
        else:
            envelope = RouteEnvelope(
                source_kind=SourceKind.SYSTEM,
                source_name="test",
                agent_id="main",
                session_key=MAIN,
                reply_target=ReplyTarget(kind="channel", channel_name="tg", to=CHAT),
            )
            # Your chat's session remembers where to answer (what a restart
            # still knows once the turn that came from the chat is gone).
            await self.manager.get_or_create(MAIN, last_channel="tg", last_to=CHAT)
            handle = await self.runtime.enqueue(
                envelope, text, mode=mode, run_kind=run_kinds.CHANNEL_TURN
            )
        return handle.task_id

    async def close(self) -> None:
        await self.completion.close(timeout=5)
        await self.runtime.shutdown()

    async def crash(self) -> None:
        """The process dies: its turns end without a trace in the store."""
        self.ledger.dead = True
        self.runtime._terminal_listener = None
        self.runtime._lifecycle_listener = None
        # Its wake hand-offs die with it: none is sent while its turns unwind.
        await self.completion.close(timeout=0)
        await self.runtime.shutdown(timeout=1)

    async def stop_main(self) -> Any:
        """You press Stop on main's chat."""
        return await self.stop(MAIN)

    async def stop(self, session_key: str) -> Any:
        """You press Stop on *session_key*."""
        return await abort_session_runs(
            self.runtime, session_key, session_manager=self.manager, source="user_abort"
        )

    async def main_calls_subagents(self, action: str, session_key: str, **kwargs: Any) -> Any:
        """Main, in a later turn of its own, calls the ``subagents`` tool."""
        self.manager.attach_task_runtime(self.runtime)  # as the gateway does at boot
        ctx = tool_context_from_envelope(
            RouteEnvelope(
                source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=MAIN
            )
        )
        token = current_tool_context.set(ctx)
        try:
            return json.loads(
                await agents_tool.subagents(action=action, session_key=session_key, **kwargs)
            )
        finally:
            current_tool_context.reset(token)

    async def owed_wakes(self) -> dict[str, str]:
        return {k: v for k, v in (await self.wake_rows()).items() if v in ("awaiting", "pending")}

    async def running_sessions(self) -> list[str]:
        """The team's sessions (not your chat's) still marked as running."""
        running = []
        for key in self.team.roles:
            node = await self.manager.get_session(key)
            if key != self.team.top and node is not None and node.status == "running":
                running.append(key)
        return running

    def rpc(self) -> RpcContext:
        """What ``sessions.*`` handlers are called with on this gateway."""
        self.manager.attach_task_runtime(self.runtime)
        ctx = RpcContext(conn_id="test", config=GatewayConfig())
        ctx.session_manager = self.manager
        ctx.task_runtime = self.runtime
        return ctx

    async def wake_rows(self) -> dict[str, str]:
        rows: dict[str, str] = {}
        for state in ("awaiting", "pending", "delivered", "dropped"):
            for row in await wake_rows(self.storage, state):
                rows[row["group_key"]] = state
        return rows

    async def completions_on(self, session_key: str) -> list[dict[str, Any]]:
        entries = await self.manager.read_recent_transcript(session_key, 200)
        found = []
        for entry in entries:
            content = entry.get("content")
            if entry.get("role") != "system" or not isinstance(content, str):
                continue
            try:
                payload = json.loads(content)
            except ValueError:
                continue
            if isinstance(payload, dict) and payload.get("type") == "subagent_completion":
                found.append(payload)
        return found


@pytest.fixture
async def rigs(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Callable[[_Team, _Chat], _Rig]]:
    made: list[_Rig] = []

    def _make(team: _Team, chat: _Chat) -> _Rig:
        rig = _Rig(storage, team, chat)
        rig.install(monkeypatch)
        made.append(rig)
        return rig

    try:
        yield _make
    finally:
        for rig in made:
            await rig.close()
        # Every turn has ended: a notice still held goes now, while the store
        # is open, not into the next test or a closed database.
        await subagent_announce.drain_held_notices(timeout=5)
        set_wake_outbox(None)
        subagent_announce.set_background_completion_manager(None)
        _forget_spawn_groups()


def _forget_spawn_groups() -> None:
    """What a process restart does to the in-memory group marks."""
    for parent, _task in list(_tracker._closed | _tracker._woken):
        _tracker.evict(parent)


async def _settled(rig: _Rig) -> None:
    """Every turn has ended and been reported, and every wake hand-off is done.

    So is every completion notice held for a turn that was still running: it
    goes (or is dropped) once that turn ended, in a task of its own.
    """
    for _ in range(3):
        await rig.completion.drain(timeout=_PATIENCE)
        for task in await rig.runtime.list():
            if task.status not in TERMINAL_STATUSES:
                await rig.runtime.wait(task.task_id, timeout=_PATIENCE)
        if not await subagent_announce.drain_held_notices(timeout=_PATIENCE):
            raise AssertionError("timed out waiting for the held notices")
        await asyncio.sleep(0.05)
        await _until(lambda: rig.announcing == 0, "the announces")


async def _yielded(rig: _Rig, role: str) -> str:
    """Wait for *role*'s yielding turn to end; return its session key."""
    team = rig.team
    await _until(lambda: len(team.keys(role)) == 1, f"{role} to be spawned")
    key = team.key(role)
    await _until(lambda: len(team.turns_of(role)) == 1, f"{role}'s turn")
    (task,) = await rig.runtime.list(session_key=key)
    await rig.runtime.wait(task.task_id, timeout=_PATIENCE)
    return key


def _team(manager: SessionManager, **kwargs: Any) -> _Team:
    plan = {"main": ["coordinator"], "coordinator": ["writer", "designer", "analyst"]}
    return _Team(manager, plan, **kwargs)


async def test_a_nested_coordinator_is_woken_once_and_its_summary_reaches_your_chat(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")

    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    # Its turn is over, but it is waiting for its team: not finished, and
    # main has not been told anything yet.
    assert (await rig.manager.get_session(coordinator)).status == "running"
    assert await rig.completions_on(MAIN) == []

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    turns = team.turns_of("coordinator")
    assert [kind for kind, _meta in turns] == [run_kinds.SUBAGENT, run_kinds.SUBAGENT]
    # The wake runs under the ceiling the coordinator was spawned with.
    assert turns[1][1][AUTHORITY_METADATA_KEY] == turns[0][1][AUTHORITY_METADATA_KEY]
    assert turns[1][1]["parent_session_key"] == MAIN
    assert turns[1][1]["parent_task_id"] == main_task
    assert "Subagents: 3/3 succeeded" in team.messages_of("coordinator")[1]

    # Main heard from the coordinator once, with its summary, and was woken once.
    (reported,) = await rig.completions_on(MAIN)
    assert reported["child_session_key"] == coordinator
    assert reported["result"]["text"].startswith("COORDINATOR-SUMMARY (Subagents: 3/3")
    main_turns = team.messages_of("main")
    assert len(main_turns) == 2
    assert "COORDINATOR-SUMMARY" in main_turns[1]
    assert [kind for kind, _meta in team.turns_of("main")][1] == run_kinds.DEFAULT

    # ... and your chat got main's answer, once.
    assert len(chat.sent) == 1
    assert "COORDINATOR-SUMMARY (Subagents: 3/3 succeeded)" in chat.texts()[0]
    assert chat.sent[0].reply_to == CHAT

    assert await rig.wake_rows() == {
        group_key(coordinator, yield_task.task_id): "delivered",
        group_key(MAIN, main_task): "delivered",
    }
    assert (await rig.manager.get_session(coordinator)).status == "done"


async def test_a_failed_specialist_is_reported_up_through_the_coordinator(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False), failing=frozenset({"designer"}))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    await _yielded(rig, "coordinator")

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    wake = team.messages_of("coordinator")[1]
    assert "Subagents: 2/3 succeeded" in wake
    assert "status=failed" in wake
    assert len(team.turns_of("coordinator")) == 2
    (reported,) = await rig.completions_on(MAIN)
    assert reported["status"] == "succeeded"
    assert "Subagents: 2/3 succeeded" in reported["result"]["text"]
    assert len(team.messages_of("main")) == 2
    assert len(chat.sent) == 1
    assert "2/3 succeeded" in chat.texts()[0]


async def test_every_level_reports_up_to_the_spawn_depth_limit(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    # main (depth 0) -> director (1) -> coordinator (2) -> writers (3 = the limit)
    assert MAX_SPAWN_DEPTH == 3
    plan = {
        "main": ["director"],
        "director": ["coordinator"],
        "coordinator": ["writer", "editor"],
    }
    team = _Team(SessionManager(storage, inject_time_prefix=False), plan)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("run the whole department")
    await _yielded(rig, "director")
    await _yielded(rig, "coordinator")

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    for role in ("director", "coordinator"):
        assert len(team.turns_of(role)) == 2, role
        assert team.turns_of(role)[1][0] == run_kinds.SUBAGENT
    assert "COORDINATOR-SUMMARY (Subagents: 2/2" in team.messages_of("director")[1]
    assert len(team.messages_of("main")) == 2
    assert "DIRECTOR-SUMMARY" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert "DIRECTOR-SUMMARY" in chat.texts()[0]
    assert len(await rig.completions_on(MAIN)) == 1
    assert len(await rig.completions_on(team.key("director"))) == 1


async def test_a_restart_between_the_specialists_and_the_wake_loses_and_repeats_nothing(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")

    # The process dies inside the last specialist's announce: every
    # specialist is finished, the coordinator's wake was never recorded.
    real_prepare = subagent_announce._prepare_parent_wake
    died: list[str] = []

    async def _dies(parent_session_key: str, *args: Any, **kwargs: Any) -> Any:
        if parent_session_key == coordinator:
            died.append(parent_session_key)
            raise RuntimeError("process killed")
        return await real_prepare(parent_session_key, *args, **kwargs)

    monkeypatch.setattr(subagent_announce, "_prepare_parent_wake", _dies)
    team.gate.set()
    for role in ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(team.turns_of(r)) == 1, role)
    # Every specialist's announce got that far before the process was gone.
    await _until(lambda: len(died) == 3, "the specialists' announces")
    await _settled(rig)
    assert len(team.turns_of("coordinator")) == 1
    assert set((await rig.wake_rows()).values()) == {"awaiting"}
    await rig.close()
    monkeypatch.setattr(subagent_announce, "_prepare_parent_wake", real_prepare)

    # A new process on the same store: nothing in memory, the rows remain.
    _forget_spawn_groups()
    team.manager = SessionManager(storage, inject_time_prefix=False)
    rebooted = rigs(team, chat)
    assert (
        await reconcile_awaiting_wakes(
            session_manager=rebooted.manager, task_runtime=rebooted.runtime
        )
        == 1
    )
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rebooted)

    assert len(team.turns_of("coordinator")) == 2
    assert team.turns_of("coordinator")[1][0] == run_kinds.SUBAGENT
    assert len(team.messages_of("main")) == 2
    assert len(chat.sent) == 1
    assert "COORDINATOR-SUMMARY (Subagents: 3/3 succeeded)" in chat.texts()[0]
    # A second boot finds nothing left to send.
    assert (
        await reconcile_awaiting_wakes(
            session_manager=rebooted.manager, task_runtime=rebooted.runtime
        )
        == 0
    )
    await _settled(rebooted)
    assert len(team.turns_of("coordinator")) == 2
    assert len(chat.sent) == 1
    assert set((await rebooted.wake_rows()).values()) == {"delivered"}


async def test_a_scheduled_run_still_collects_inline_and_wakes_nobody(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    plan = {"main": ["coordinator"], "coordinator": ["writer", "designer"]}
    team = _Team(SessionManager(storage, inject_time_prefix=False), plan, top=CRON)
    chat = _Chat()
    rig = rigs(team, chat)
    team.gate.set()
    run_task = await rig.ask("morning report", cron=True)
    await rig.runtime.wait(run_task, timeout=_PATIENCE)
    await _settled(rig)

    # Each level waited for its children inside its own turn.
    assert len(team.turns_of("main")) == 1
    assert len(team.turns_of("coordinator")) == 1
    assert "WRITER-DONE" in team.inline_results["coordinator"]
    assert "COORDINATOR-SUMMARY inline" in team.inline_results["main"]
    assert all(meta.get("parent_collects") is True for _k, meta in team.turns_of("coordinator"))
    # No wake was recorded or sent anywhere, and the coordinator reported once.
    assert set((await rig.wake_rows()).values()) <= {"dropped"}
    assert len(await rig.completions_on(CRON)) == 1
    assert chat.sent == []


async def test_a_top_level_parent_is_woken_as_before(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    plan = {"main": ["writer", "designer"]}
    team = _Team(SessionManager(storage, inject_time_prefix=False), plan)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("write the launch post")
    await _until(lambda: len(team.turns_of("main")) == 1, "main's turn")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert [kind for kind, _meta in team.turns_of("main")][1] == run_kinds.DEFAULT
    assert "Subagents: 2/2 succeeded" in team.messages_of("main")[1]
    assert len(await rig.completions_on(MAIN)) == 2
    assert len(chat.sent) == 1
    assert await rig.wake_rows() == {group_key(MAIN, main_task): "delivered"}


async def test_a_waiting_coordinator_main_kills_is_reported_once_and_not_woken(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)

    killed = await rig.main_calls_subagents("kill", coordinator)
    assert killed["status"] == "killed"
    team.gate.set()  # nothing is left to act on it
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # Its specialists are stopped with it, and it is not woken.
    for role in ("writer", "designer", "analyst"):
        (task,) = await rig.runtime.list(session_key=team.key(role))
        assert task.status == "cancelled"
        assert task.details["cancellation"]["source"] == "parent_session_kill"
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    # Main is told once, now, the way it is told of any child it kills: the
    # coordinator's last run records the kill, and main is woken with it.
    stopped = await storage.get_agent_task(yield_task.task_id)
    assert stopped is not None and stopped.status == "cancelled"
    assert stopped.details["cancellation"]["source"] == "agent_tool_kill"
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == "agent_tool_kill"
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert await rig.wake_rows() == {
        group_key(coordinator, yield_task.task_id): "dropped",
        group_key(MAIN, main_task): "delivered",
    }
    # Not at the next boot, days later, with "1/1 succeeded".
    _forget_spawn_groups()
    assert (
        await reconcile_awaiting_wakes(session_manager=rig.manager, task_runtime=rig.runtime) == 0
    )
    await _settled(rig)
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1


async def test_killing_a_waiting_director_reports_every_level_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    plan = {
        "main": ["director"],
        "director": ["coordinator"],
        "coordinator": ["writer", "editor"],
    }
    team = _Team(SessionManager(storage, inject_time_prefix=False), plan)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("run the whole department")
    director = await _yielded(rig, "director")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig, "writer", "editor")

    await rig.main_calls_subagents("kill", director)
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    for role in ("director", "coordinator"):
        assert len(team.turns_of(role)) == 1, role
    # The coordinator's end is on the director's record, the director's on main's.
    (to_director,) = await rig.completions_on(director)
    assert (to_director["child_session_key"], to_director["status"]) == (coordinator, "cancelled")
    assert to_director["cancel_source"] == "parent_session_kill"
    (to_main,) = await rig.completions_on(MAIN)
    assert (to_main["child_session_key"], to_main["status"]) == (director, "cancelled")
    assert to_main["cancel_source"] == "agent_tool_kill"
    assert await rig.running_sessions() == []
    assert await rig.owed_wakes() == {}
    assert len(chat.sent) == 1
    _forget_spawn_groups()
    assert (
        await reconcile_awaiting_wakes(session_manager=rig.manager, task_runtime=rig.runtime) == 0
    )


async def test_a_coordinator_whose_turn_fails_after_yielding_is_reported_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False),
        fail_after_yield=frozenset({"coordinator"}),
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    # Its failure is reported at once: main is not left waiting.
    await _until(lambda: len(team.turns_of("main")) == 2, "main to hear of the failure")

    team.gate.set()
    for role in ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(team.turns_of(r)) == 1, role)
    await _settled(rig)
    # Already reported as failed: its specialists do not wake it to report again.
    assert len(team.turns_of("coordinator")) == 1
    (reported,) = await rig.completions_on(MAIN)
    assert reported["status"] == "failed"

    # Nor does the next boot.
    _forget_spawn_groups()
    assert (
        await reconcile_awaiting_wakes(session_manager=rig.manager, task_runtime=rig.runtime) == 0
    )
    row = await wake_row(storage, group_key(coordinator, yield_task.task_id))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_FINISHED_REASON)
    assert len(team.turns_of("coordinator")) == 1
    assert len(chat.sent) == 1


class _Recovering:
    """Restart recovery, as the boot sees it: the sessions whose turn it resumes.

    *just_resumed* are sessions whose recovery has just ended ``resumed``: no
    longer recovering, its settling of the held wakes still to come.
    """

    def __init__(self, *session_keys: str, just_resumed: tuple[str, ...] = ()) -> None:
        self.session_keys = set(session_keys)
        self.just_resumed = set(just_resumed)

    def is_recovering(self, session_key: str) -> bool:
        return session_key in self.session_keys

    def has_recovery(self, session_key: str) -> bool:
        return session_key in self.session_keys | self.just_resumed

    async def wait_scanned(self) -> None:
        return None


async def _recover(rig: _Rig, recovery: _Recovering | None = None) -> None:
    """The gateway's boot-time recovery of subagent reports and wakes, in its order."""
    await _recover_subagent_wakes(
        SimpleNamespace(session_manager=rig.manager, turn_recovery=recovery),
        listener=rig._announce,
        task_runtime=rig.runtime,
        channel_manager=rig.chat,
    )


async def _reboot(
    rig: _Rig,
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    recovery: _Recovering | None = None,
) -> _Rig:
    """Kill *rig*'s process and boot a new one on the same store, as the gateway does.

    *recovery* names the sessions whose interrupted turn the new process resumes.
    """
    await rig.crash()
    await storage.mark_abandoned_agent_tasks()
    _forget_spawn_groups()
    # The dead process's memory of its held notices goes with it: the new one
    # sends them from the database.
    subagent_announce.reset_held_notices()
    team = rig.team
    team.manager = SessionManager(storage, inject_time_prefix=False)
    rebooted = rigs(team, rig.chat)
    await _recover(rebooted, recovery)

    # The wake worker takes over what the dead process had recorded but not
    # sent (its claim's lease has run out by the time a gateway is back up).
    async def _deliver(row: dict[str, Any], report: Any) -> None:
        await deliver_pending_wake(
            row, report, task_runtime=rebooted.runtime, session_manager=rebooted.manager
        )

    later = SubagentWakeOutbox(storage, clock=lambda: int(time.time() * 1000) + 60_000)
    await SubagentWakeWorker(later, _deliver).run_once()
    return rebooted


async def _specialists_working(rig: _Rig, *roles: str) -> None:
    for role in roles or ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(rig.team.turns_of(r)) == 1, role)


async def test_stopping_main_stops_a_waiting_coordinator_and_its_whole_team(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)

    outcome = await rig.stop_main()
    team.gate.set()  # nothing is left to act on it
    await _settled(rig)

    specialists = [team.key(r) for r in ("writer", "designer", "analyst")]
    assert set(specialists) <= set(outcome.children_aborted)
    for key in specialists:
        (task,) = await rig.runtime.list(session_key=key)
        assert task.status == "cancelled"
    # The coordinator is over, not left "running"; it was not woken, and main
    # was told it was stopped, without a wake: your chat stays quiet.
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    # Its last run, the one that yielded, records the stop like its report.
    stopped = await storage.get_agent_task(yield_task.task_id)
    assert stopped is not None and stopped.status == "cancelled"
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == "parent_abort"
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    assert await rig.wake_rows() == {
        group_key(coordinator, yield_task.task_id): "dropped",
        group_key(MAIN, main_task): "dropped",
    }
    # Nor does the next boot find anything to send.
    _forget_spawn_groups()
    assert (
        await reconcile_awaiting_wakes(session_manager=rig.manager, task_runtime=rig.runtime) == 0
    )
    await _settled(rig)
    assert chat.sent == []


async def test_stopping_main_stops_two_levels_of_waiting_coordinators(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    plan = {
        "main": ["director"],
        "director": ["coordinator"],
        "coordinator": ["writer", "editor"],
    }
    team = _Team(SessionManager(storage, inject_time_prefix=False), plan)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("run the whole department")
    director = await _yielded(rig, "director")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig, "writer", "editor")

    outcome = await rig.stop_main()
    team.gate.set()
    await _settled(rig)

    assert {team.key("writer"), team.key("editor")} <= set(outcome.children_aborted)
    for role in ("director", "coordinator"):
        assert len(team.turns_of(role)) == 1, role
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    assert (await rig.manager.get_session(director)).status == "killed"
    (to_director,) = await rig.completions_on(director)
    assert (to_director["child_session_key"], to_director["status"]) == (coordinator, "cancelled")
    (to_main,) = await rig.completions_on(MAIN)
    assert (to_main["child_session_key"], to_main["status"]) == (director, "cancelled")
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    assert set((await rig.wake_rows()).values()) == {"dropped"}


async def test_stopping_a_waiting_coordinator_itself_wakes_main_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    # The same as stopping a direct child: its parent hears it was stopped.
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig)

    await abort_session_runs(
        rig.runtime, coordinator, session_manager=rig.manager, source="user_abort"
    )
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    (reported,) = await rig.completions_on(MAIN)
    assert reported["status"] == "cancelled"
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1


@pytest.mark.parametrize("coordinator_first", [True, False], ids=["oldest-first", "children-first"])
async def test_a_restart_during_the_coordinators_yielding_turn_reports_it_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, coordinator_first: bool
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False),
        hold_after_yield=frozenset({"coordinator"}),
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    await _until(lambda: len(team.keys("coordinator")) == 1, "the coordinator")
    coordinator = team.key("coordinator")
    await _specialists_working(rig)
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    assert yield_task.status == "running"  # still in the turn that yielded
    if not coordinator_first:
        # The restart sweep goes oldest first; make its turn the newest.
        await storage.conn.execute(
            "UPDATE agent_tasks SET created_at = created_at + 60000 WHERE task_id = ?",
            (yield_task.task_id,),
        )
        await storage.conn.commit()

    rebooted = await _reboot(rig, rigs, storage)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rebooted)

    # Its turn was lost with the process and is not resumed: main hears
    # "abandoned" once, and the coordinator is not woken to report again.
    assert len(team.turns_of("coordinator")) == 1
    (reported,) = await rebooted.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "abandoned")
    assert (await rebooted.manager.get_session(coordinator)).status == "failed"
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    rows = await rebooted.wake_rows()
    assert rows[group_key(coordinator, yield_task.task_id)] == "dropped"
    assert rows[group_key(MAIN, main_task)] == "delivered"
    row = await wake_row(storage, group_key(coordinator, yield_task.task_id))
    assert row is not None and row["reason"] == PARENT_FINISHED_REASON


async def test_a_coordinator_that_yields_again_from_its_wake_reports_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False),
        second_wave={"coordinator": ["reviewer"]},
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    turns = team.turns_of("coordinator")
    assert [kind for kind, _meta in turns] == [run_kinds.SUBAGENT] * 3
    for _kind, meta in turns[1:]:
        assert meta["parent_session_key"] == MAIN
        assert meta["parent_task_id"] == main_task
        assert meta[AUTHORITY_METADATA_KEY] == turns[0][1][AUTHORITY_METADATA_KEY]
    assert "REVIEWER-DONE" in team.messages_of("coordinator")[2]
    (reported,) = await rig.completions_on(MAIN)
    assert reported["child_session_key"] == coordinator
    assert reported["result"]["text"].startswith("COORDINATOR-SUMMARY (Subagents: 1/1")
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    tasks = sorted(await rig.runtime.list(session_key=coordinator), key=lambda t: t.created_at)
    assert await rig.wake_rows() == {
        group_key(coordinator, tasks[0].task_id): "delivered",
        group_key(coordinator, tasks[1].task_id): "delivered",
        group_key(MAIN, main_task): "delivered",
    }
    assert (await rig.manager.get_session(coordinator)).status == "done"


async def test_a_restart_during_the_coordinators_wake_turn_reports_it_abandoned_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False), hold_wake=frozenset({"coordinator"})
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    team.gate.set()
    await _until(lambda: len(team.turns_of("coordinator")) == 2, "the coordinator's wake")

    rebooted = await _reboot(rig, rigs, storage)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rebooted)

    # A subagent's turn is not resumed after a restart (only top-level turns
    # are): the wake turn ends "abandoned", reported once; main answers once.
    assert len(team.turns_of("coordinator")) == 2
    (reported,) = await rebooted.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "abandoned")
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert (await rebooted.manager.get_session(coordinator)).status == "failed"


async def _wake_row_is(rig: _Rig, key: str, state: str) -> None:
    deadline = asyncio.get_running_loop().time() + _PATIENCE
    while (await rig.wake_rows()).get(key) != state:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {key} to be {state}")
        await asyncio.sleep(0.01)


async def _yielding_with_its_wake_pending(rig: _Rig) -> tuple[str, str]:
    """The coordinator is still in the turn that yielded; its specialists are all in.

    Its wake is recorded and held until that turn releases. Returns its
    session key and that turn's id. Needs ``hold_after_yield``.
    """
    team = rig.team
    await _until(lambda: len(team.keys("coordinator")) == 1, "the coordinator")
    coordinator = team.key("coordinator")
    await _specialists_working(rig)
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    team.gate.set()
    await _wake_row_is(rig, group_key(coordinator, yield_task.task_id), "pending")
    assert (await rig.runtime.status(yield_task.task_id)).status == "running"
    return coordinator, yield_task.task_id


def _release(team: _Team) -> None:
    """Let every held turn go on: whatever still runs gets to act."""
    team.gate.set()
    team.after_yield.set()
    team.wake_gate.set()
    team.aside_gate.set()


async def _nothing_left_over(rig: _Rig) -> None:
    """Nobody is left running, no wake is owed, and the next boot sends nothing."""
    assert await rig.running_sessions() == []
    assert [t.task_id for t in await rig.runtime.list() if t.status not in TERMINAL_STATUSES] == []
    assert await rig.owed_wakes() == {}
    chat, reported = len(rig.chat.sent), await rig.completions_on(MAIN)
    turns = len(rig.team.turns)
    _forget_spawn_groups()
    assert (
        await reconcile_awaiting_wakes(session_manager=rig.manager, task_runtime=rig.runtime) == 0
    )
    await _recover(rig)
    await _settled(rig)
    assert len(rig.team.turns) == turns
    assert len(rig.chat.sent) == chat
    assert await rig.completions_on(MAIN) == reported


@pytest.mark.parametrize("stopped", ["main", "coordinator"])
async def test_a_stop_while_the_coordinators_wake_is_held_sends_no_wake(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, stopped: str
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False),
        hold_after_yield=frozenset({"coordinator"}),
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator, yield_task_id = await _yielding_with_its_wake_pending(rig)

    await rig.stop(MAIN if stopped == "main" else coordinator)
    _release(team)
    if stopped == "coordinator":
        await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # The held wake is not sent after the stop: no second turn, one report.
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    row = await wake_row(storage, group_key(coordinator, yield_task_id))
    assert row is not None and row["state"] == "dropped"
    if stopped == "main":
        assert reported["cancel_source"] == "parent_abort"
        assert len(team.turns_of("main")) == 1
        assert chat.sent == []
    else:
        # Main hears that you stopped its coordinator, once, and says so.
        assert reported["cancel_source"] == "user_abort"
        assert len(team.turns_of("main")) == 2
        assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
        assert len(chat.sent) == 1
    await _nothing_left_over(rig)


@pytest.mark.parametrize("held", ["before the last look", "in the enqueue"])
async def test_a_stop_while_the_coordinators_wake_is_on_its_way_sends_no_wake(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)

    # The last specialist's announce has recorded the wake; its delivery is
    # on the way when you press Stop.
    reached, go_on = asyncio.Event(), asyncio.Event()
    if held == "before the last look":
        real_wait = rig.completion._wait_for_parent_task_to_release

        async def _slow_wait(task_runtime: Any, parent_task_id: str) -> None:
            await real_wait(task_runtime, parent_task_id)
            if parent_task_id == yield_task.task_id:
                reached.set()
                await go_on.wait()

        monkeypatch.setattr(rig.completion, "_wait_for_parent_task_to_release", _slow_wait)
    else:
        real_send = rig.runtime.send

        async def _slow_send(session_key: str, *args: Any, **kwargs: Any) -> Any:
            if session_key == coordinator:
                reached.set()
                await go_on.wait()
            return await real_send(session_key, *args, **kwargs)

        monkeypatch.setattr(rig.runtime, "send", _slow_send)
    team.gate.set()
    await asyncio.wait_for(reached.wait(), timeout=_PATIENCE)

    stop = asyncio.create_task(rig.stop_main())
    await asyncio.sleep(0.05)
    go_on.set()
    outcome = await asyncio.wait_for(stop, timeout=_PATIENCE)
    await _settled(rig)

    # Whichever came first, the coordinator did not get to answer after the
    # stop, and main heard of it once.
    assert len(team.turns_of("coordinator")) == 1
    assert coordinator in outcome.children_aborted
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == "parent_abort"
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    await _nothing_left_over(rig)


async def test_a_wake_enqueued_while_the_stop_is_under_way_never_runs(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stop has looked at the team; the wake on its way is enqueued only then.

    The abort found the coordinator waiting, with no turn of its own, and
    goes on to stop the specialists. The wake was past its last look and
    lands in the queue meanwhile. It must not get to run while the stop is
    still busy elsewhere: a slow database used to give it the time.
    """
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig)

    reached, go_on = asyncio.Event(), asyncio.Event()
    real_send = rig.runtime.send

    async def _slow_send(session_key: str, *args: Any, **kwargs: Any) -> Any:
        if session_key == coordinator:
            reached.set()
            await go_on.wait()
        return await real_send(session_key, *args, **kwargs)

    monkeypatch.setattr(rig.runtime, "send", _slow_send)
    real_walk = run_abort._walk_descendants
    real_cancel = run_abort._cancel_child_runs

    async def _walk_then_let_the_wake_go(*args: Any, **kwargs: Any) -> Any:
        found = await real_walk(*args, **kwargs)
        go_on.set()
        return found

    async def _busy_elsewhere(*args: Any, **kwargs: Any) -> Any:
        # The stop takes its time with the specialists: long enough for a
        # wake turn that was let in to run.
        try:
            await _until(lambda: len(team.turns_of("coordinator")) > 1, "a second turn", 1.0)
        except AssertionError:
            pass
        return await real_cancel(*args, **kwargs)

    monkeypatch.setattr(run_abort, "_walk_descendants", _walk_then_let_the_wake_go)
    monkeypatch.setattr(run_abort, "_cancel_child_runs", _busy_elsewhere)
    team.gate.set()
    await asyncio.wait_for(reached.wait(), timeout=_PATIENCE)

    outcome = await asyncio.wait_for(rig.stop_main(), timeout=_PATIENCE)
    await _settled(rig)

    assert len(team.turns_of("coordinator")) == 1
    assert coordinator in outcome.children_aborted
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == "parent_abort"
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("how", ["subagents steer", "a message typed into its session"])
async def test_another_turn_on_a_waiting_coordinator_does_not_finish_it(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, how: str
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig)

    if how == "subagents steer":
        queued = await rig.main_calls_subagents(
            "steer", coordinator, message=f"{ASIDE} keep it short"
        )
        aside_id = queued["task_id"]
    else:
        aside_id = (await rig.runtime.send(coordinator, f"{ASIDE} how is it going?")).task_id
    aside = await rig.runtime.wait(aside_id, timeout=_PATIENCE)
    assert aside.status == "succeeded"
    assert aside.run_kind != run_kinds.SUBAGENT

    # That turn is over, the coordinator is not: it still waits for its team,
    # and main has heard nothing (the steer's answer stays in its session).
    assert [key for key, _kind, _msg in team.asides] == [coordinator]
    assert (await rig.manager.get_session(coordinator)).status == "running"
    assert await rig.completions_on(MAIN) == []
    assert chat.sent == []

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # The team's result arrives once, as if nobody had spoken to it.
    assert [kind for kind, _meta in team.turns_of("coordinator")] == [run_kinds.SUBAGENT] * 2
    assert "Subagents: 3/3 succeeded" in team.messages_of("coordinator")[1]
    (reported,) = await rig.completions_on(MAIN)
    assert reported["status"] == "succeeded"
    assert reported["result"]["text"].startswith("COORDINATOR-SUMMARY (Subagents: 3/3")
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    assert (await rig.manager.get_session(coordinator)).status == "done"
    await _nothing_left_over(rig)


@pytest.mark.parametrize("stopped", ["main", "coordinator"])
async def test_the_stop_answer_lists_a_coordinator_ended_while_it_waited(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, stopped: str
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    specialists = {team.key(role) for role in ("writer", "designer", "analyst")}

    outcome = await rig.stop(MAIN if stopped == "main" else coordinator)

    assert outcome.still_running == []
    if stopped == "main":
        # Main had no run of its own left; what was stopped is below it.
        assert outcome.aborted == []
        assert set(outcome.children_aborted) == specialists | {coordinator}
    else:
        # The coordinator had no run either: its last one is what was ended.
        assert outcome.aborted == [yield_task.task_id]
        assert set(outcome.children_aborted) == specialists


async def test_a_coordinator_whose_turn_fails_after_yielding_stops_its_team(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(
        SessionManager(storage, inject_time_prefix=False),
        fail_after_yield=frozenset({"coordinator"}),
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    await _specialists_working(rig)
    coordinator = await _yielded(rig, "coordinator")
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # Nobody is left to take the team's answer: it does not go on working.
    for role in ("writer", "designer", "analyst"):
        (task,) = await rig.runtime.list(session_key=team.key(role))
        assert task.status == "cancelled", role
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "failed")
    assert len(chat.sent) == 1
    await _nothing_left_over(rig)


_STATES = ("children running", "wake pending", "wake turn running")
_EVENTS = ("stop main", "stop coordinator", "kill coordinator", "steer coordinator", "restart")
#: What main is told of the coordinator, once: ``(status, cancel_source)``.
_REPORTED: dict[str, tuple[str, str | None]] = {
    "stop main": ("cancelled", "parent_abort"),
    "stop coordinator": ("cancelled", "user_abort"),
    "kill coordinator": ("cancelled", "agent_tool_kill"),
    "steer coordinator": ("succeeded", None),
    "restart": ("abandoned", None),
}


@pytest.mark.parametrize("state", _STATES)
@pytest.mark.parametrize("event", _EVENTS)
async def test_main_hears_from_the_coordinator_exactly_once_whatever_happens_to_it(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, event: str, state: str
) -> None:
    hold = {
        "wake pending": {"hold_after_yield": frozenset({"coordinator"})},
        "wake turn running": {"hold_wake": frozenset({"coordinator"})},
    }.get(state, {})
    team = _team(SessionManager(storage, inject_time_prefix=False), **hold)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    if state == "children running":
        coordinator = await _yielded(rig, "coordinator")
        await _specialists_working(rig)
    elif state == "wake pending":
        coordinator, _yield_task_id = await _yielding_with_its_wake_pending(rig)
    else:
        coordinator = await _yielded(rig, "coordinator")
        team.gate.set()
        await _until(lambda: len(team.turns_of("coordinator")) == 2, "the coordinator's wake")
    turns_before = len(team.turns_of("coordinator"))

    if event == "stop main":
        await rig.stop_main()
    elif event == "stop coordinator":
        await rig.stop(coordinator)
    elif event == "kill coordinator":
        await rig.main_calls_subagents("kill", coordinator)
    elif event == "steer coordinator":
        await rig.main_calls_subagents("steer", coordinator, message=f"{ASIDE} keep it short")
    else:
        rig = await _reboot(rig, rigs, storage)
    _release(team)
    if event != "stop main":
        await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    status, cancel_source = _REPORTED[event]
    if event == "restart" and state == "children running":
        # No turn of its own was lost: it is woken with its abandoned team.
        status = "succeeded"
        assert "Subagents: 0/3 succeeded" in team.messages_of("coordinator")[1]
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, status)
    assert reported.get("cancel_source") == cancel_source
    if event == "steer coordinator":
        # The steer changed nothing about how the team's result arrives.
        assert reported["result"]["text"].startswith("COORDINATOR-SUMMARY (Subagents: 3/3")
        assert [key for key, _kind, _msg in team.asides] == [coordinator]
    elif status != "succeeded":
        # Stopped, killed or cut off: it ran nothing after that.
        assert len(team.turns_of("coordinator")) == turns_before
    if event == "stop main":
        # The whole tree was stopped from the top: nothing reaches your chat.
        assert len(team.turns_of("main")) == 1
        assert chat.sent == []
    else:
        assert len(team.turns_of("main")) == 2
        assert len(chat.sent) == 1
    await _nothing_left_over(rig)


@pytest.mark.parametrize("event", ["stop main", "stop coordinator", "kill coordinator"])
async def test_a_coordinator_with_a_busy_history_is_still_ended_and_reported_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, event: str
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    # More turns of somebody else's than any window over its history holds.
    for n in range(21):
        aside = await rig.runtime.send(coordinator, f"{ASIDE} question {n}")
        assert (await rig.runtime.wait(aside.task_id, timeout=_PATIENCE)).status == "succeeded"
    assert len(await storage.list_agent_tasks(session_key=coordinator)) == 22
    assert (await rig.manager.get_session(coordinator)).status == "running"

    if event == "stop main":
        outcome = await rig.stop_main()
        assert coordinator in outcome.children_aborted
    elif event == "stop coordinator":
        outcome = await rig.stop(coordinator)
        assert outcome.aborted == [yield_task.task_id]
    else:
        await rig.main_calls_subagents("kill", coordinator)
    _release(team)
    if event != "stop main":
        await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # The run it was spawned for is found behind the asides: ended, reported once.
    status, cancel_source = _REPORTED[event]
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, status)
    assert reported["cancel_source"] == cancel_source
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    stopped = await storage.get_agent_task(yield_task.task_id)
    assert stopped is not None and stopped.status == "cancelled"
    if event == "stop main":
        assert len(team.turns_of("main")) == 1
        assert chat.sent == []
    else:
        assert len(team.turns_of("main")) == 2
        assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
        assert len(chat.sent) == 1
    await _nothing_left_over(rig)


@pytest.mark.parametrize("how", ["sessions.delete", "SessionManager.delete"])
async def test_deleting_a_waiting_coordinator_reports_it_once_and_stops_its_team(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, how: str
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    specialists = [team.key(role) for role in ("writer", "designer", "analyst")]

    if how == "sessions.delete":
        answer = await _handle_sessions_delete({"key": coordinator}, rig.rpc())
        assert answer == {"deleted": [coordinator], "errors": []}
        source = "sessions_delete"
    else:
        rig.manager.attach_task_runtime(rig.runtime)
        await rig.manager.delete(coordinator)
        source = "session_delete"
    _release(team)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # Its end reached main before its row went: once, as a child you stopped.
    assert await rig.manager.get_session(coordinator) is None
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == source
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    # Its team did not work on for a session that is gone, and nothing they
    # said on the way out failed for want of it.
    for key in specialists:
        (task,) = await rig.runtime.list(session_key=key)
        assert task.status == "cancelled"
        assert task.details["cancellation"]["source"] == "parent_abort"
    assert len(team.turns_of("coordinator")) == 1
    assert rig.announce_errors == []
    # The wake it was owed went with its row.
    assert await rig.wake_rows() == {group_key(MAIN, main_task): "delivered"}
    assert yield_task.status == "succeeded"
    await _nothing_left_over(rig)


async def test_deleting_a_specialist_still_wakes_its_coordinator_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    await _specialists_working(rig)

    answer = await _handle_sessions_delete({"key": team.key("designer")}, rig.rpc())
    assert answer["errors"] == []
    _release(team)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # A plain subagent's delete is what it was: its coordinator carries on.
    assert [kind for kind, _meta in team.turns_of("coordinator")] == [run_kinds.SUBAGENT] * 2
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "succeeded")
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("state", ["children running", "wake pending"])
async def test_resetting_your_chat_stops_the_team_and_nothing_arrives_later(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, state: str
) -> None:
    hold = {"hold_after_yield": frozenset({"coordinator"})} if state == "wake pending" else {}
    team = _team(SessionManager(storage, inject_time_prefix=False), **hold)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    if state == "children running":
        coordinator = await _yielded(rig, "coordinator")
        await _specialists_working(rig)
    else:
        coordinator, _yield_task_id = await _yielding_with_its_wake_pending(rig)
    old_session_id = (await rig.manager.get_session(MAIN)).session_id

    answer = await _handle_sessions_reset({"key": MAIN}, rig.rpc())
    assert answer["reset"] is True
    _release(team)
    await _settled(rig)

    # ``/reset`` (or ``/new``) is a Stop for the team of the old conversation.
    assert (await rig.manager.get_session(MAIN)).session_id != old_session_id
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    report = await storage.get_child_report(coordinator)
    assert report is not None
    assert (report["status"], report["cancel_source"]) == ("cancelled", "parent_abort")
    if state == "children running":
        for role in ("writer", "designer", "analyst"):
            (task,) = await rig.runtime.list(session_key=team.key(role))
            assert task.status == "cancelled", role
    # Nothing of it turns up in the new conversation: no completion, no
    # wake turn, no message in your chat.
    assert await rig.completions_on(MAIN) == []
    assert len(team.turns_of("main")) == 1
    assert len(team.turns_of("coordinator")) == 1
    assert chat.sent == []
    assert (await rig.wake_rows())[group_key(MAIN, main_task)] == "dropped"
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("op", ["sessions.reset", "sessions.delete", "SessionManager.delete"])
@pytest.mark.parametrize("working", ["two plain children", "the coordinator's wake turn"])
async def test_resetting_or_deleting_your_chat_waits_for_the_reports_of_what_it_stops(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, op: str, working: str
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    chat = _Chat()
    if working == "two plain children":
        team = _Team(manager, {"main": ["writer", "designer"]})
        rig = rigs(team, chat)
        await rig.ask("write and draw the note")
        await _specialists_working(rig, "writer", "designer")
        stopped = [team.key("writer"), team.key("designer")]
    else:
        team = _team(manager, hold_wake=frozenset({"coordinator"}))
        rig = rigs(team, chat)
        await rig.ask("plan the launch with the team")
        coordinator = await _yielded(rig, "coordinator")
        team.gate.set()
        await _until(lambda: len(team.turns_of("coordinator")) == 2, "the coordinator's wake")
        stopped = [coordinator]
    old_session_id = (await rig.manager.get_session(MAIN)).session_id

    if op == "sessions.reset":
        answer = await _handle_sessions_reset({"key": MAIN}, rig.rpc())
        assert answer["reset"] is True
    elif op == "sessions.delete":
        answer = await _handle_sessions_delete({"key": MAIN}, rig.rpc())
        assert answer == {"deleted": [MAIN], "errors": []}
    else:
        rig.manager.attach_task_runtime(rig.runtime)
        await rig.manager.delete(MAIN)

    # Each child it stopped has reported by now, to the conversation that
    # ended: none of those reports is still on its way.
    assert rig.announcing == 0
    for key in stopped:
        report = await storage.get_child_report(key)
        assert report is not None, key
        assert (report["status"], report["cancel_source"]) == ("cancelled", "parent_abort")
    _release(team)
    await _settled(rig)

    assert rig.announce_errors == []
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    assert await rig.running_sessions() == []
    assert await rig.owed_wakes() == {}
    if op == "sessions.reset":
        assert (await rig.manager.get_session(MAIN)).session_id != old_session_id
        assert await rig.completions_on(MAIN) == []
        await _nothing_left_over(rig)
    else:
        assert await rig.manager.get_session(MAIN) is None


@pytest.mark.parametrize(
    "error",
    [KeyError(f"Session not found: {MAIN}"), StaleEpochError("Epoch mismatch")],
    ids=["deleted", "reset"],
)
async def test_a_report_whose_parent_goes_during_its_write_is_dropped_quietly(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    team = _Team(manager, {"main": ["writer"]})
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("write the note")
    await _specialists_working(rig, "writer")
    real_append = manager.append_message

    async def _append(session_key: str, *args: Any, **kwargs: Any) -> Any:
        if session_key == MAIN and kwargs.get("role") == "system":
            raise error
        return await real_append(session_key, *args, **kwargs)

    monkeypatch.setattr(manager, "append_message", _append)
    team.gate.set()
    await _until(lambda: (len(team.turns_of("main"))) == 2, "main's wake")
    await _settled(rig)

    # The writer is over and reported; the line its parent's transcript lost
    # is no failure of the announce.
    assert rig.announce_errors == []
    report = await storage.get_child_report(team.key("writer"))
    assert report is not None and report["status"] == "succeeded"
    assert (await rig.manager.get_session(team.key("writer"))).status == "done"
    assert await rig.completions_on(MAIN) == []


async def _coordinator_whose_wake_cannot_be_delivered(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """The specialists are all in, and every hand-off of the coordinator's wake fails.

    Returns its session key and its yielding turn's id; the wake stays
    ``pending`` in the outbox, to be retried.
    """
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    real_send = rig.runtime.send

    async def _send(session_key: str, *args: Any, **kwargs: Any) -> Any:
        if session_key == coordinator:
            raise RuntimeError("the runtime does not take it")
        return await real_send(session_key, *args, **kwargs)

    monkeypatch.setattr(rig.runtime, "send", _send)
    rig.team.gate.set()
    await _wake_row_is(rig, group_key(coordinator, yield_task.task_id), "pending")
    await _settled(rig)
    assert (await rig.manager.get_session(coordinator)).status == "running"
    return coordinator, yield_task.task_id


async def _outbox_gives_up(rig: _Rig, *, listener: bool = True) -> None:
    """The wake worker's pass once the pending wakes are past their age limit."""
    late = int(time.time() * 1000) + (MAX_PENDING_AGE_S + 60) * 1000
    outbox = SubagentWakeOutbox(rig.storage, clock=lambda: late)
    if listener:
        outbox.set_drop_listener(rig.wake_given_up)

    async def _deliver(row: dict[str, Any], report: Any) -> None:
        raise AssertionError("an expired wake is not handed off")

    assert await SubagentWakeWorker(outbox, _deliver).run_once() == 0


async def test_a_coordinator_whose_wake_the_outbox_gives_up_on_is_ended_and_reported_once(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator, yield_task_id = await _coordinator_whose_wake_cannot_be_delivered(rig, monkeypatch)
    assert await rig.completions_on(MAIN) == []

    await _outbox_gives_up(rig)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # It will never answer: it is over, and main is told so, once.
    row = await wake_row(storage, group_key(coordinator, yield_task_id))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", "delivery_timeout")
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "cancelled")
    assert reported["cancel_source"] == WAKE_UNDELIVERED_SOURCE
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert (await rig.wake_rows())[group_key(MAIN, main_task)] == "delivered"
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


async def test_a_top_level_parent_whose_wake_the_outbox_gives_up_on_is_left_as_it_was(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = _Team(SessionManager(storage, inject_time_prefix=False), {"main": ["writer"]})
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("write the note")
    await _specialists_working(rig, "writer")

    async def _send(session_key: str, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the runtime does not take it")

    monkeypatch.setattr(rig.runtime, "send", _send)
    team.gate.set()
    await _wake_row_is(rig, group_key(MAIN, main_task), "pending")
    await _settled(rig)
    status = (await rig.manager.get_session(MAIN)).status

    await _outbox_gives_up(rig)
    await _settled(rig)

    # Nobody above it to tell, and no report of its own to make.
    row = await wake_row(storage, group_key(MAIN, main_task))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", "delivery_timeout")
    assert (await rig.manager.get_session(MAIN)).status == status
    assert await storage.get_child_report(MAIN) is None
    assert len(team.turns_of("main")) == 1
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("event", ["stop main", "stop coordinator", "kill coordinator", "restart"])
async def test_a_coordinator_left_running_with_no_wake_to_come_is_ended_and_reported_once(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    event: str,
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("plan the launch with the team")
    coordinator, _yield_task_id = await _coordinator_whose_wake_cannot_be_delivered(
        rig, monkeypatch
    )
    # As a gateway from before this fix left it: wake dropped, nothing ended.
    await _outbox_gives_up(rig, listener=False)
    assert (await rig.manager.get_session(coordinator)).status == "running"
    assert await rig.owed_wakes() == {group_key(MAIN, main_task): "awaiting"}
    assert await rig.completions_on(MAIN) == []

    if event == "stop main":
        outcome = await rig.stop_main()
        assert outcome.children_aborted == [coordinator]
    elif event == "stop coordinator":
        await rig.stop(coordinator)
    elif event == "kill coordinator":
        await rig.main_calls_subagents("kill", coordinator)
    else:
        rig = await _reboot(rig, rigs, storage)
    if event != "stop main":
        await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    status, cancel_source = _REPORTED[event]
    if event == "restart":
        # The boot sweep finds it: its wake is gone, so it has no answer.
        status, cancel_source = "cancelled", WAKE_UNDELIVERED_SOURCE
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, status)
    assert reported["cancel_source"] == cancel_source
    assert len(team.turns_of("coordinator")) == 1
    assert (await rig.manager.get_session(coordinator)).status == "killed"
    if event == "stop main":
        assert len(team.turns_of("main")) == 1
        assert chat.sent == []
    else:
        assert len(team.turns_of("main")) == 2
        assert "Subagents: 0/1 succeeded" in team.messages_of("main")[1]
        assert len(chat.sent) == 1
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("resumed", [False, True], ids=["not resumed", "resumed"])
async def test_a_coordinator_whose_wake_is_held_for_restart_recovery_is_left_to_it(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, resumed: bool
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False), hold_asides=True)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    # A message typed into the coordinator's session is running when the
    # gateway dies: restart recovery resumes that turn.
    await rig.runtime.send(coordinator, f"{ASIDE} how is it going?")
    await _until(lambda: len(team.asides) == 1, "the typed turn")

    rebooted = await _reboot(rig, rigs, storage, _Recovering(coordinator))
    await _settled(rebooted)

    # Its wake is held, not lost: the boot ends nobody and tells nobody.
    row = await wake_row(storage, group_key(coordinator, yield_task.task_id))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERING_REASON)
    assert (await rebooted.manager.get_session(coordinator)).status == "running"
    assert await storage.get_child_report(coordinator) is None
    assert await rebooted.completions_on(MAIN) == []
    assert len(team.turns_of("coordinator")) == 1
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    # A hold outlives the boot that wrote it: the next boot, still resuming
    # that turn, leaves it too.
    _forget_spawn_groups()
    await _recover(rebooted, _Recovering(coordinator))
    await _settled(rebooted)
    assert (await rebooted.manager.get_session(coordinator)).status == "running"
    assert await rebooted.completions_on(MAIN) == []

    team.aside_gate.set()
    if resumed:
        again = await rebooted.runtime.send(coordinator, f"{ASIDE} how is it going?")
        assert (await rebooted.runtime.wait(again.task_id, timeout=_PATIENCE)).status == "succeeded"
    sent = await settle_wakes_held_for_recovery(
        coordinator,
        resumed=resumed,
        held_since_ms=0,
        session_manager=rebooted.manager,
        task_runtime=rebooted.runtime,
    )
    assert sent == 1
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rebooted)

    # The recovery is over, and the typed turn was never its answer: it is
    # woken once with what became of its team, and main hears its summary.
    assert [kind for kind, _meta in team.turns_of("coordinator")] == [run_kinds.SUBAGENT] * 2
    assert "Subagents: 0/3 succeeded" in team.messages_of("coordinator")[1]
    (reported,) = await rebooted.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "succeeded")
    assert reported["result"]["text"].startswith("COORDINATOR-SUMMARY (Subagents: 0/3")
    assert (await rebooted.manager.get_session(coordinator)).status == "done"
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 1/1 succeeded" in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert rebooted.announce_errors == []
    await _nothing_left_over(rebooted)


async def _crash_in_the_announce_of(
    rig: _Rig,
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    step: str,
) -> _Rig:
    """*role*'s last turn ends; the process dies inside its announce, at *step*.

    Returns the gateway booted after it.
    """
    real = getattr(subagent_announce, step)
    reached, never = asyncio.Event(), asyncio.Event()
    crashed = False

    async def _held(event: Any, **kwargs: Any) -> Any:
        if not crashed and rig.team.roles.get(event.child_session_key) == role:
            reached.set()
            await never.wait()
        return await real(event, **kwargs)

    monkeypatch.setattr(subagent_announce, step, _held)
    rig.team.gate.set()
    await asyncio.wait_for(reached.wait(), timeout=_PATIENCE)
    (key,) = rig.team.keys(role)
    assert (await rig.manager.get_session(key)).status == "running" or step != "_claim_report"
    # Only the dead process is held there: the boot's own report goes through.
    crashed = True
    return await _reboot(rig, rigs, storage)


@pytest.mark.parametrize("team_shape", ["nested", "plain"])
async def test_a_crash_after_a_childs_last_turn_and_before_its_report_is_reported_at_boot(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    team_shape: str,
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    team = _team(manager) if team_shape == "nested" else _Team(manager, {"main": ["writer"]})
    role = "coordinator" if team_shape == "nested" else "writer"
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    if team_shape == "nested":
        await _yielded(rig, "coordinator")

    rig = await _crash_in_the_announce_of(rig, rigs, storage, monkeypatch, role, "_claim_report")
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # Its answer was written; only the report was lost. The boot makes it, once.
    child = team.key(role)
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (child, "succeeded")
    answer = "COORDINATOR-SUMMARY (Subagents: 3/3" if team_shape == "nested" else "WRITER-DONE"
    assert reported["result"]["text"].startswith(answer)
    assert (await rig.manager.get_session(child)).status == "done"
    assert len(team.turns_of(role)) == (2 if team_shape == "nested" else 1)
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 1/1 succeeded" in team.messages_of("main")[1]
    assert answer in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


@pytest.mark.parametrize("team_shape", ["nested", "plain"])
async def test_a_crash_right_after_a_childs_report_is_claimed_leaves_it_finished(
    rigs: Callable[[_Team, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    team_shape: str,
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    team = _team(manager) if team_shape == "nested" else _Team(manager, {"main": ["writer"]})
    role = "coordinator" if team_shape == "nested" else "writer"
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    if team_shape == "nested":
        await _yielded(rig, "coordinator")

    # The step that follows the claim: the session's end is already written.
    rig = await _crash_in_the_announce_of(
        rig, rigs, storage, monkeypatch, role, "_end_reported_session"
    )
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    # The claim wrote the session's end with it: the child is not left
    # running, so main's group is complete and the boot wakes main, once,
    # with the child's answer. (The completion line on main's transcript
    # died with the process, as it does for a crash a moment later.)
    child = team.key(role)
    assert (await rig.manager.get_session(child)).status == "done"
    report = await storage.get_child_report(child)
    assert report is not None and report["status"] == "succeeded"
    assert await rig.completions_on(MAIN) == []
    answer = "COORDINATOR-SUMMARY (Subagents: 3/3" if team_shape == "nested" else "WRITER-DONE"
    assert len(team.turns_of("main")) == 2
    assert "Subagents: 1/1 succeeded" in team.messages_of("main")[1]
    assert answer in team.messages_of("main")[1]
    assert len(chat.sent) == 1
    assert rig.announce_errors == []
    await _nothing_left_over(rig)


async def test_a_child_reported_before_reports_were_marked_is_not_reported_again_at_boot(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _Team(
        SessionManager(storage, inject_time_prefix=False), {"main": ["writer"]}, hold_asides=True
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("write the note")
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)
    writer = team.key("writer")
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (writer, "succeeded")
    # As a gateway from before the mark left it: reported and finished, with
    # nothing on the run's ledger row to say so.
    await storage.conn.execute(
        "UPDATE agent_tasks SET details = json_remove(details, ?) WHERE session_key = ?",
        (f"$.{CHILD_REPORT_KEY}", writer),
    )
    await storage.conn.commit()
    assert await storage.get_child_report(writer) is None
    # A message typed into its session was cut off by a crash. That gateway
    # still wrote such a turn onto the row (this one leaves a finished
    # subagent's row alone), so the crash left the session "running".
    await rig.runtime.send(writer, f"{ASIDE} one more thing")
    await _until(lambda: len(team.asides) == 1, "the typed turn")
    assert (await rig.manager.get_session(writer)).status == "done"
    await storage.conn.execute(
        "UPDATE sessions SET status = 'running' WHERE session_key = ?", (writer,)
    )
    await storage.conn.commit()

    rebooted = await _reboot(rig, rigs, storage)
    await _settled(rebooted)

    # Its completion is on main's transcript already: the boot adds no second.
    assert (await rebooted.manager.get_session(writer)).status == "running"
    assert await rebooted.completions_on(MAIN) == [reported]
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    assert rebooted.announce_errors == []
    # Nor does a Stop on main end and report it as a child left over.
    outcome = await rebooted.stop_main()
    assert outcome.children_aborted == []
    assert await rebooted.completions_on(MAIN) == [reported]


# ---------------------------------------------- what reaches your chat, and how often


class _Named:
    """The agent registry's part: the name ``agents.list`` shows."""

    def get_agent_name(self, agent_id: str) -> str | None:
        return {"main": "Launch Lead"}.get(agent_id)


def _session_keys_in(texts: list[str]) -> list[str]:
    return [text for text in texts if ":subagent:" in text or "agent:" in text]


async def test_a_team_run_reaches_your_chat_as_one_message_without_session_keys(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """Main's answer is the one message: no completion notice next to it (#4146)."""
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    await _yielded(rig, "coordinator")

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    (answer,) = chat.texts()
    assert answer.startswith(
        "MAIN-SUMMARY (Subagents: 1/1 succeeded) [COORDINATOR-SUMMARY (Subagents: 3/3 succeeded)"
    )
    assert all(done in answer for done in ("WRITER-DONE", "DESIGNER-DONE", "ANALYST-DONE"))
    assert _session_keys_in(chat.texts()) == []
    # The consoles still get every completion: it is recorded on main's session.
    assert len(await rig.completions_on(MAIN)) == 1


async def test_abort_in_your_chat_says_what_it_stopped_and_nothing_else_arrives(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """``/abort`` while main waits for its team: one honest reply, no notice after it."""
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    await _yielded(rig, "coordinator")
    await _specialists_working(rig)

    outcome = await rig.stop_main()
    # What ``sessions.abort`` answers, rendered as every chat adapter renders it.
    reply = format_channel_success_reply(
        name="abort",
        method="sessions.abort",
        payload={
            "aborted": outcome.aborted,
            "children_aborted": outcome.children_aborted,
            "key": MAIN,
        },
    )
    team.gate.set()
    await _settled(rig)

    assert reply == "Stopped 4 subagent runs started from this chat."
    assert chat.sent == []
    assert len(team.turns_of("main")) == 1


class _Background:
    """Main starts one helper in the background and answers without waiting for it."""

    top = MAIN

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.roles: dict[str, str] = {MAIN: "main"}
        self.gate = asyncio.Event()
        self.turns: list[str] = []

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            self.turns.append(run.session_key)
            if run.session_key == MAIN:
                spawned = json.loads(await sessions_tool.sessions_spawn(task="dig up the numbers"))
                self.roles[spawned["session_key"]] = "helper"
                reply = "Started. I will not wait for it."
            else:
                await self.gate.wait()
                reply = "HELPER-DONE: 42"
            await self.manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


async def test_a_background_helper_nobody_waits_for_still_tells_your_chat_by_name(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No wake turn follows, so the notice is the only word your chat gets: it stays."""
    monkeypatch.setattr(agents_tool, "_agent_registry", _Named())
    team = _Background(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    assert chat.sent == []

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    (notice,) = chat.texts()
    assert notice == "Subagent Launch Lead completed with status succeeded.\nHELPER-DONE: 42"
    assert _session_keys_in([notice]) == []
    assert chat.sent[0].reply_to == CHAT
    # Main was not woken: it never yielded to the helper.
    assert team.turns.count(MAIN) == 1
    assert await rig.wake_rows() == {}


async def test_a_scheduled_run_that_reports_into_a_chat_sends_no_completion_notice(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The run's output is delivered to the job's target, once; the announce adds nothing."""
    plan = {"main": ["coordinator"], "coordinator": ["writer", "designer"]}
    manager = SessionManager(storage, inject_time_prefix=False)
    team = _Team(manager, plan, top=CRON)
    chat = _Chat()
    rig = rigs(team, chat)
    # The run's session knows a chat (a job that reports into one).
    await manager.get_or_create(CRON, last_channel="tg", last_to=CHAT)
    team.gate.set()
    # The scheduler's own handler and delivery chain, delivering into your chat.
    handler = make_agent_run_handler(
        DeliveryChain(channel_manager_ref=lambda: chat),
        session_manager_ref=lambda: manager,
        task_runtime_ref=lambda: rig.runtime,
    )
    job = CronJob(
        id="job-1",
        name="Morning report",
        handler_key="agent_run",
        payload=make_agent_turn_payload("morning report"),
        session_target=SessionTarget.SESSION,
        session_key=CRON,
        timeout_seconds=30.0,
        tool_policy={"delegation": True},
        delivery=DeliveryConfig(mode=DeliveryMode.CHANNEL, channel_name="tg", channel_id=CHAT),
    )
    await asyncio.wait_for(handler(job), timeout=20)
    await _settled(rig)

    assert "COORDINATOR-SUMMARY inline" in team.inline_results["main"]
    assert len(await rig.completions_on(CRON)) == 1
    # Exactly one message, to the job's target: the run's output.
    (delivered,) = chat.sent
    assert delivered.reply_to == CHAT
    assert "MAIN-SUMMARY inline" in delivered.content
    assert "completed with status" not in delivered.content


class _BrokenAnswer(_Background):
    """Main yields to its helper; the wake turn that was to answer breaks."""

    async def __call__(self, run: Any) -> None:
        if run.session_key != MAIN or MAIN not in self.turns:
            await self._first(run)
            return
        self.turns.append(run.session_key)
        raise RuntimeError("the model call broke: HELPER-DONE")

    async def _first(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            self.turns.append(run.session_key)
            if run.session_key == MAIN:
                spawned = json.loads(await sessions_tool.sessions_spawn(task="dig up the numbers"))
                self.roles[spawned["session_key"]] = "helper"
                await sessions_tool.sessions_yield()
                reply = "Waiting for the helper."
            else:
                await self.gate.wait()
                reply = "HELPER-DONE: 42"
            await self.manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


async def test_a_wake_turn_that_breaks_tells_your_chat_once_in_fixed_words(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """With no completion notice before it, a broken answer must not be silence."""
    team = _BrokenAnswer(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert chat.texts() == [WAKE_FAILED_NOTICE]
    assert "HELPER-DONE" not in chat.texts()[0] and "RuntimeError" not in chat.texts()[0]
    assert team.turns.count(MAIN) == 2


# ------------------------------------- a child that ends before its parent yields


class _SlowParent:
    """Main spawns its helpers, then takes its time (``go_on``) before it yields or answers.

    Spawning and yielding are separate model steps: the helpers can end in
    between. With *yields* main closes the group, and its wake turn answers
    with *wake_answer* (nothing at all when empty), unless *wake_does*
    ``delegates`` (spawns one more helper and yields, with no text; the next
    wake answers), ``messages`` (answers with the message tool to this chat,
    no text), ``messages_elsewhere`` (the same, to another chat),
    ``messages_alias`` (the same, under the channel's other name), is
    ``silent`` (``NO_REPLY``), ``yields_empty`` (yields with nothing spawned,
    no text) or ``spawns`` (one more helper it does not yield to, no text;
    its notice is the answer). A helper answers at once,
    fails at once (*helper_fails*), or works until ``gate`` opens
    (*helper_waits*).
    """

    top = MAIN

    def __init__(
        self,
        manager: SessionManager,
        *,
        yields: bool,
        helpers: int = 1,
        helper_fails: bool = False,
        helper_waits: bool = False,
        wake_answer: str = "MAIN-ANSWER: the helper says 42",
        wake_does: str = "answers",
    ) -> None:
        self.manager = manager
        self.wake_does = wake_does
        self.yields = yields
        self.helpers = helpers
        self.helper_fails = helper_fails
        self.helper_waits = helper_waits
        self.wake_answer = wake_answer
        self.roles: dict[str, str] = {MAIN: "main"}
        self.go_on = asyncio.Event()
        self.gate = asyncio.Event()
        self.wake_spawned = asyncio.Event()
        self.turns: list[str] = []

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            self.turns.append(run.session_key)
            if run.session_key != MAIN:
                if self.helper_waits:
                    await self.gate.wait()
                if self.helper_fails:
                    raise RuntimeError("the helper broke at once")
                reply = "HELPER-DONE: 42"
            elif self.turns.count(MAIN) == 1:
                for _ in range(self.helpers):
                    spawned = json.loads(await sessions_tool.sessions_spawn(task="dig"))
                    self.roles[spawned["session_key"]] = "helper"
                await self.go_on.wait()
                if self.yields:
                    await sessions_tool.sessions_yield()
                    reply = "Waiting for the helper."
                else:
                    reply = "Started it; I will not wait."
            elif self.turns.count(MAIN) == 2 and self.wake_does == "delegates":
                # Another round: one more helper, yielded to, with no text.
                spawned = json.loads(await sessions_tool.sessions_spawn(task="dig deeper"))
                self.roles[spawned["session_key"]] = "helper"
                await sessions_tool.sessions_yield()
                reply = ""
            elif self.turns.count(MAIN) == 2 and self.wake_does == "yields_empty":
                # The spawn-then-yield habit, with nothing spawned this time.
                await sessions_tool.sessions_yield()
                reply = ""
            elif self.turns.count(MAIN) == 2 and self.wake_does == "spawns":
                # No ``sessions_spawn`` event in the stream (as for an ACP
                # run): only the helper's own row says the turn spawned it.
                spawned = json.loads(await sessions_tool.sessions_spawn(task="dig deeper"))
                self.roles[spawned["session_key"]] = "helper"
                self.helper_waits = True
                self.wake_spawned.set()
                reply = ""
            elif self.turns.count(MAIN) == 2 and self.wake_does == "streams_spawn":
                # The engine reports a successful ``sessions_spawn``; the turn's text is empty.
                assert run.stream_event_sink is not None
                await run.stream_event_sink(
                    ToolResultEvent(
                        tool_use_id="s1",
                        tool_name="sessions_spawn",
                        result='{"status": "accepted"}',
                        arguments={"task": "dig deeper"},
                    )
                )
                reply = ""
            elif self.turns.count(MAIN) == 2 and self.wake_does.startswith("messages"):
                # The answer goes out through the message tool; the turn's text is empty.
                channel, target = {
                    "messages": ("tg", CHAT),
                    "messages_elsewhere": ("tg", "9999"),
                    "messages_alias": ("telegram", CHAT),
                }[self.wake_does]
                assert run.stream_event_sink is not None
                await run.stream_event_sink(
                    ToolResultEvent(
                        tool_use_id="m1",
                        tool_name="message",
                        result='{"ok": true}',
                        arguments={"channel": channel, "target": target, "text": self.wake_answer},
                    )
                )
                reply = ""
            elif self.turns.count(MAIN) == 2 and self.wake_does == "silent":
                # NO_REPLY as the model streamed it (the transcript never keeps it).
                assert run.stream_event_sink is not None
                await run.stream_event_sink(TextDeltaEvent(text="`NO_REPLY`"))
                await run.stream_event_sink({"kind": "done", "text": ""})
                reply = ""
            else:  # the (last) wake turn
                reply = self.wake_answer
            if reply:
                await self.manager.append_message(run.session_key, role="assistant", content=reply)
                if run.stream_event_sink is not None:
                    await run.stream_event_sink({"kind": "done", "text": reply})
        finally:
            current_tool_context.reset(token)


async def _helpers_reported(rig: _Rig, count: int = 1) -> None:
    for _ in range(500):
        if len(await rig.completions_on(MAIN)) >= count and rig.announcing == 0:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out waiting for the helpers' reports")


@pytest.mark.parametrize("helper_fails", [False, True], ids=["fast helper", "failed at once"])
async def test_a_child_that_ends_before_its_parent_yields_sends_no_notice(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, helper_fails: bool
) -> None:
    """#4149: the helper is in before main calls ``sessions_yield``; your chat gets one answer."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, helper_fails=helper_fails
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    # Main's turn still runs: the notice waits for it.
    assert chat.sent == []

    team.go_on.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _settled(rig)

    assert chat.texts() == ["MAIN-ANSWER: the helper says 42"]
    assert team.turns.count(MAIN) == 2
    assert (await rig.wake_rows())[group_key(MAIN, main_task)] == "delivered"
    assert rig.announce_errors == []


async def test_a_notice_held_for_a_turn_that_does_not_yield_goes_when_it_ends(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody waits for the helpers after all: each notice arrives once main's turn ended.

    Two helpers of one agent are told apart by number.
    """
    monkeypatch.setattr(agents_tool, "_agent_registry", _Named())
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False, helpers=2)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig, 2)
    assert chat.sent == []

    team.go_on.set()
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: len(chat.sent) == 2, "both notices")
    await _settled(rig)

    assert sorted(chat.texts()) == [
        "Subagent Launch Lead #1 completed with status succeeded.\nHELPER-DONE: 42",
        "Subagent Launch Lead #2 completed with status succeeded.\nHELPER-DONE: 42",
    ]
    assert all(message.reply_to == CHAT for message in chat.sent)
    assert team.turns.count(MAIN) == 1
    assert await rig.wake_rows() == {}


@pytest.mark.parametrize("report", ["held", "late"])
async def test_a_notice_goes_to_the_chat_that_started_the_helper(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, report: str
) -> None:
    """Another chat on the same session spoke last: the line is not for it.

    The helper ends while main's turn still runs (its line is ``held``) or after it (``late``).
    """
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False),
        yields=False,
        helper_waits=report == "late",
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.manager.get_or_create(MAIN, last_channel="tg", last_to="another-chat")
    main_task = await rig.ask("look into the numbers")
    if report == "held":
        await _helpers_reported(rig)
    team.go_on.set()
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    team.gate.set()
    await _until(lambda: bool(chat.sent), "the notice")
    await _settled(rig)

    assert [message.reply_to for message in chat.sent] == [CHAT]


async def test_a_notice_of_a_wake_turns_helper_goes_to_the_chat_that_started_it_all(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """Main's wake turn starts one more helper; another chat on the session spoke last."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_does="spawns"
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.manager.get_or_create(MAIN, last_channel="tg", last_to="another-chat")
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await asyncio.wait_for(team.wake_spawned.wait(), _PATIENCE)
    team.gate.set()
    await _until(lambda: bool(_helper_notices(chat)), "the notice")
    await _settled(rig)

    notices = [m for m in chat.sent if str(m.content).startswith("Subagent ")]
    assert [message.reply_to for message in notices] == [CHAT]


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        pytest.param({}, CHAT, id="a chat's turn"),
        pytest.param({"run_kind": run_kinds.SESSION_TURN}, "last-chat", id="a console turn"),
        pytest.param({"session_key": "agent:main:webchat:other"}, "last-chat", id="elsewhere"),
        pytest.param(None, "last-chat", id="not on record"),
    ],
)
async def test_the_route_of_a_notice_is_followed_through_every_wake(
    storage: SessionStorage, first: dict[str, Any] | None, expected: str
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    parent, _created = await manager.get_or_create(MAIN, last_channel="tg", last_to="last-chat")

    def _turn(task_id: str, to: str, provenance: dict[str, Any], **fields: Any) -> AgentTaskRecord:
        target = {"kind": "channel", "channel_name": "tg", "to": to}
        details = {"input_provenance": provenance, "route": {"reply_target": target}}
        return AgentTaskRecord(
            **{"task_id": task_id, "session_key": MAIN, "details": details, **fields}
        )

    def _wake_of(task_id: str) -> dict[str, Any]:
        return {
            "kind": "internal_system",
            "source_tool": "subagent_completion",
            "parent_task_id": task_id,
        }

    if first is not None:
        fields = {"run_kind": run_kinds.CHANNEL_TURN, **first}
        await storage.create_agent_task(_turn("asked", CHAT, {"kind": "external_user"}, **fields))
    await storage.create_agent_task(_turn("wake-1", "last-chat", _wake_of("asked")))
    await storage.create_agent_task(_turn("wake-2", "last-chat", _wake_of("wake-1")))

    # A restart cut the second wake turn short; this one resumed it.
    resumed = {"kind": "internal_system", "source_tool": "restart_recovery"}
    resumed["origin_task_id"] = "wake-2"
    await storage.create_agent_task(_turn("resume", "last-chat", resumed))

    for task_id in ("wake-2", "resume"):
        route = await subagent_announce._notice_route(parent, task_id, session_manager=manager)
        assert route == ("tg", expected, None), task_id


async def test_a_resumed_wake_turn_that_yields_again_answers_the_chat_that_started_it_all(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """A restart cut a wake turn short; resumed, it hands out more work and waits for it."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=True)
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.manager.get_or_create(MAIN, last_channel="tg", last_to="another-chat")
    asked = {"route": {"reply_target": {"kind": "channel", "channel_name": "tg", "to": CHAT}}}
    wake = {
        "kind": "internal_system",
        "source_tool": "subagent_completion",
        "parent_task_id": "asked",
    }
    done = {"session_key": MAIN, "status": AgentTaskStatus.SUCCEEDED}
    for task_id, run_kind, details in (
        ("asked", run_kinds.CHANNEL_TURN, asked),
        ("wake", run_kinds.DEFAULT, {"input_provenance": wake}),
    ):
        await storage.create_agent_task(
            AgentTaskRecord(**done, task_id=task_id, run_kind=run_kind, details=details)
        )
    await rig.runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.CHANNEL,
            source_name="test",
            agent_id="main",
            session_key=MAIN,
            reply_target=ReplyTarget(kind="channel", channel_name="tg", to="another-chat"),
            input_provenance={
                "kind": "internal_system",
                "source_tool": "restart_recovery",
                "origin_task_id": "wake",
            },
        ),
        "continue",
        update_envelope_cache=False,
    )
    await _until(lambda: bool(chat.sent), "a chat")
    await _settled(rig)

    assert [(message.reply_to, message.content) for message in chat.sent] == [
        (CHAT, "MAIN-ANSWER: the helper says 42")
    ]


async def test_a_notice_of_a_console_turn_goes_to_the_chat_the_session_knows(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The spawning turn came from no chat, so the session's own route is used."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.manager.get_or_create(MAIN, last_channel="tg", last_to="known-chat")
    team.go_on.set()
    await rig.runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.WEB, source_name="test", agent_id="main", session_key=MAIN
        ),
        "look into the numbers",
        run_kind=run_kinds.SESSION_TURN,
    )
    await _until(lambda: bool(chat.sent), "the notice")
    await _settled(rig)

    assert [message.reply_to for message in chat.sent] == ["known-chat"]


async def test_settled_waits_for_a_held_notice_that_is_still_on_its_way(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#4162: a held notice goes from a task of its own, after the turn's end is reported.

    ``_settled`` must not return before it: what a test then reads in the chat
    would depend on how soon that task got to run.
    """
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    assert chat.sent == []

    # The slowest send there is: it goes on only once somebody waits for it.
    waited_for = asyncio.Event()
    real_send, real_drain = chat.send, subagent_announce.drain_held_notices

    async def _slow_send(message: Any) -> None:
        await waited_for.wait()
        await real_send(message)

    async def _drain(*, timeout: float | None = None) -> bool:
        waited_for.set()
        return await real_drain(timeout=timeout)

    monkeypatch.setattr(chat, "send", _slow_send)
    monkeypatch.setattr(subagent_announce, "drain_held_notices", _drain)

    team.go_on.set()
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _settled(rig)

    assert len(chat.sent) == 1
    assert chat.texts()[0].endswith("completed with status succeeded.\nHELPER-DONE: 42")


async def test_a_held_notice_survives_a_reboot(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """#4162: the helper ends while main's turn runs, then the process dies.

    Main's turn is over with it (nothing resumes it here), so the new process
    sends the line, and no later boot sends it again.
    """
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    assert chat.sent == []
    assert subagent_announce._held_notices

    rebooted = await _reboot(rig, rigs, storage)
    team.go_on.set()
    await _settled(rebooted)

    (line,) = chat.texts()
    assert line.endswith("completed with status succeeded.\nHELPER-DONE: 42")
    assert chat.sent[0].reply_to == CHAT

    again = await _reboot(rebooted, rigs, storage)
    await _settled(again)
    assert len(chat.sent) == 1


async def test_a_notice_held_when_the_gateway_stops_waits_for_the_next_boot(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """An orderly stop cuts main's turn short: it may be resumed, so its line is not sent yet."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig)

    await rig.runtime.shutdown(cancel=True, timeout=5)
    assert await subagent_announce.drain_held_notices(timeout=_PATIENCE)
    turn = await storage.get_agent_task(main_task)
    assert turn is not None and turn.status == "abandoned"
    assert chat.sent == []

    rebooted = await _reboot(rig, rigs, storage)
    await _settled(rebooted)
    assert len(chat.sent) == 1


async def test_aborting_a_turn_that_did_not_yield_sends_no_notice_for_its_helper(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """``/abort`` while main runs with a helper it never yielded to: the reply is all you get."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=False, helper_waits=True
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("look into the numbers")
    await _until(lambda: len(team.turns) == 2, "the helper's turn")

    outcome = await rig.stop_main()
    reply = format_channel_success_reply(
        name="abort",
        method="sessions.abort",
        payload={
            "aborted": outcome.aborted,
            "children_aborted": outcome.children_aborted,
            "key": MAIN,
        },
    )
    await _settled(rig)

    assert reply == "Turn aborted. Also stopped 1 subagent run started from this chat."
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["status"], reported["cancel_source"]) == ("cancelled", "parent_abort")
    assert chat.sent == []


async def test_aborting_a_turn_after_its_helper_succeeded_sends_only_the_abort_reply(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The helper is done and its line held; ``/abort`` on main: nothing more arrives."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    assert chat.sent == []

    outcome = await rig.stop_main()
    reply = format_channel_success_reply(
        name="abort",
        method="sessions.abort",
        payload={
            "aborted": outcome.aborted,
            "children_aborted": outcome.children_aborted,
            "key": MAIN,
        },
    )
    await _settled(rig)

    assert reply == "Turn aborted."
    (reported,) = await rig.completions_on(MAIN)
    assert reported["status"] == "succeeded"
    assert chat.sent == []
    assert rig.announce_errors == []


async def test_a_reset_after_a_helper_succeeded_sends_nothing_into_the_new_chat(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """``/reset`` while main still runs, its helper's line held: the new chat stays empty."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("look into the numbers")
    await _helpers_reported(rig)

    answer = await _handle_sessions_reset({"key": MAIN}, rig.rpc())
    assert answer["reset"] is True
    await _settled(rig)

    assert chat.sent == []
    assert rig.announce_errors == []


async def test_a_held_line_stays_out_of_a_conversation_reset_as_its_turn_ended(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The turn ended on its own while the reset rotated the conversation: the line is dropped.

    (A reset lets a turn that is just finishing end before it stops anything.)
    """
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    await rig.manager.rotate_session_id_archive_only(MAIN)

    team.go_on.set()
    record = await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _settled(rig)

    assert record.status == "succeeded"
    assert chat.sent == []
    assert rig.announce_errors == []


async def test_a_yielded_group_sends_no_notice_once_the_in_memory_marks_are_gone(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The outbox row, not the memory of this process, says main yielded (restart, eviction)."""
    team = _Team(
        SessionManager(storage, inject_time_prefix=False),
        {"main": ["writer", "designer", "analyst"]},
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("write, draw and count")
    await _specialists_working(rig, "writer", "designer", "analyst")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    _forget_spawn_groups()

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    (answer,) = chat.texts()
    assert answer.startswith("MAIN-SUMMARY (Subagents: 3/3 succeeded)")
    assert len(await rig.completions_on(MAIN)) == 3


@pytest.mark.parametrize("wake_answer", ["", " \n"], ids=["empty", "whitespace"])
async def test_a_wake_turn_that_answers_nothing_tells_your_chat_in_fixed_words(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, wake_answer: str
) -> None:
    """#4149: a wake turn that succeeds with no text must not leave your chat with nothing."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_answer=wake_answer
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert chat.texts() == [WAKE_FAILED_NOTICE]
    assert team.turns.count(MAIN) == 2
    (wake,) = [t for t in await rig.runtime.list(session_key=MAIN) if t.task_id != main_task]
    assert wake.status == "succeeded"


async def test_a_wake_turn_that_delegates_again_sends_only_the_later_answer(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The wake turn spawns one more helper and yields, no text: the next wake answers alone."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False),
        yields=True,
        wake_does="delegates",
        wake_answer="MAIN-ANSWER: round two",
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: team.turns.count(MAIN) == 3, "the second wake turn")
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert chat.texts() == ["MAIN-ANSWER: round two"]
    assert [role for role in team.roles.values()].count("helper") == 2
    assert rig.announce_errors == []


async def _another_chat_speaks(rig: _Rig, where: str) -> None:
    """Someone else used main's session last: its route is that chat's, or the console's."""
    await rig.manager.update(MAIN, last_channel="tg", last_to="another-chat")
    if where == "session":
        return
    kind = SourceKind.WEB if where == "console" else SourceKind.CHANNEL
    target = ReplyTarget(kind="channel", channel_name="tg", to="another-chat")
    rig.runtime._last_envelope_by_session[MAIN] = RouteEnvelope(
        source_kind=kind,
        source_name="test",
        agent_id="main",
        session_key=MAIN,
        reply_target=None if where == "console" else target,
    )


@pytest.mark.parametrize("where", ["session", "chat", "console"])
@pytest.mark.parametrize("answers", [True, False], ids=["answers", "says nothing"])
async def test_the_answer_of_a_second_round_goes_to_the_chat_that_started_it_all(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    answers: bool,
) -> None:
    """Main's wake turn hands out more work and yields, after another chat spoke."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False),
        yields=True,
        wake_does="delegates",
        wake_answer="MAIN-ANSWER: round two" if answers else "",
    )
    chat = _Chat()
    rig = rigs(team, chat)
    send = rig.runtime.send

    async def _after_another_chat(*args: Any, **kwargs: Any) -> Any:
        await _another_chat_speaks(rig, where)
        return await send(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "send", _after_another_chat)
    team.go_on.set()
    await rig.ask("look into the numbers")
    await _until(lambda: team.turns.count(MAIN) == 3, "the second wake turn")
    await _until(lambda: bool(chat.sent), "a chat")
    await _settled(rig)

    text = "MAIN-ANSWER: round two" if answers else WAKE_FAILED_NOTICE
    assert [(message.reply_to, message.content) for message in chat.sent] == [(CHAT, text)]
    assert rig.announce_errors == []


@pytest.mark.parametrize("ends", ["wake", "given up"])
async def test_a_second_round_cut_off_by_a_restart_still_answers_the_first_chat(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
) -> None:
    """The process that knew the chat is gone; another chat spoke before the next boot."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False),
        yields=True,
        wake_does="delegates",
        wake_answer="MAIN-ANSWER: round two",
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    prepare = subagent_announce._prepare_parent_wake
    died: list[str] = []

    async def _dies_in_round_two(*args: Any, **kwargs: Any) -> Any:
        if team.turns.count(MAIN) == 2:
            died.append(MAIN)
            raise RuntimeError("process killed")
        return await prepare(*args, **kwargs)

    monkeypatch.setattr(subagent_announce, "_prepare_parent_wake", _dies_in_round_two)
    await rig.ask("look into the numbers")
    await _until(lambda: bool(died), "the second round's report")
    await _settled(rig)
    await rig.close()
    monkeypatch.setattr(subagent_announce, "_prepare_parent_wake", prepare)
    assert chat.sent == []

    _forget_spawn_groups()
    team.manager = SessionManager(storage, inject_time_prefix=False)
    rebooted = rigs(team, chat)
    await _another_chat_speaks(rebooted, "session")
    if ends == "wake":
        await reconcile_awaiting_wakes(
            session_manager=rebooted.manager, task_runtime=rebooted.runtime
        )
    else:
        (second,) = [
            task.task_id
            for task in await rebooted.runtime.list(session_key=MAIN)
            if task.run_kind != run_kinds.CHANNEL_TURN
        ]
        await rebooted.completion.emit_wake_dropped(MAIN, second, "delivery_timeout")
    await _until(lambda: bool(chat.sent), "a chat")
    await _settled(rebooted)

    text = "MAIN-ANSWER: round two" if ends == "wake" else WAKE_FAILED_NOTICE
    assert [(message.reply_to, message.content) for message in chat.sent] == [(CHAT, text)]


@pytest.mark.parametrize("wake_does", ["messages", "messages_alias", "silent"])
async def test_a_wake_turn_that_answered_another_way_gets_no_notice(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, wake_does: str
) -> None:
    """Answered with the message tool, or chose ``NO_REPLY``: the chat is not told it failed."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_does=wake_does
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: team.turns.count(MAIN) == 2, "the wake turn")
    await _settled(rig)

    # Neither the fixed notice nor the raw sentinel reaches the chat.
    assert chat.sent == []
    (wake,) = [t for t in await rig.runtime.list(session_key=MAIN) if t.task_id != main_task]
    assert wake.status == "succeeded"


async def test_a_wake_turn_that_messages_another_chat_tells_your_chat_in_fixed_words(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """#4162 item 8: a message-tool answer to another chat is not this chat's answer."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False),
        yields=True,
        wake_does="messages_elsewhere",
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: team.turns.count(MAIN) == 2, "the wake turn")
    await _settled(rig)

    assert chat.texts() == [WAKE_FAILED_NOTICE]
    assert chat.sent[0].reply_to == CHAT
    assert team.turns.count(MAIN) == 2
    assert rig.announce_errors == []


async def test_a_wake_turn_that_yields_to_nothing_tells_your_chat_in_fixed_words(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The wake turn yields with nothing spawned and no text: no wake will follow."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_does="yields_empty"
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert chat.texts() == [WAKE_FAILED_NOTICE]
    assert team.turns.count(MAIN) == 2
    assert rig.announce_errors == []


async def test_a_sessions_spawn_in_the_wake_turns_stream_counts_as_delegating(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The engine reported a successful ``sessions_spawn``: its results answer, not the notice."""
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_does="streams_spawn"
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _until(lambda: team.turns.count(MAIN) == 2, "the wake turn")
    await _settled(rig)

    assert chat.sent == []


def _helper_notices(chat: _Chat) -> list[str]:
    return [text for text in chat.texts() if text.startswith("Subagent ")]


@pytest.mark.parametrize("ends", ["after the turn", "before the check"])
async def test_a_helper_the_wake_turn_left_running_is_its_only_answer(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
) -> None:
    """The wake turn spawned a helper it does not wait for, with no text: its notice answers.

    Nothing in the turn's stream names the spawn (as for an ACP run). The
    helper still works when the turn ends, or has ended and told your chat
    by the time the turn's empty answer is looked at.
    """
    team = _SlowParent(
        SessionManager(storage, inject_time_prefix=False), yields=True, wake_does="spawns"
    )
    team.go_on.set()
    chat = _Chat()
    rig = rigs(team, chat)
    if ends == "before the check":
        handed_on = rig.completion._wake_turn_handed_on

        async def _after_the_helper(*args: Any) -> bool:
            team.gate.set()
            await _until(lambda: bool(chat.sent), "the helper's notice")
            return await handed_on(*args)

        monkeypatch.setattr(rig.completion, "_wake_turn_handed_on", _after_the_helper)
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await team.wake_spawned.wait()
    (wake,) = [t for t in await rig.runtime.list(session_key=MAIN) if t.task_id != main_task]
    await rig.runtime.wait(wake.task_id, timeout=_PATIENCE)
    await rig.completion.drain(timeout=_PATIENCE)
    if ends == "after the turn":
        assert chat.sent == []  # the helper still works: no notice that the answer is lost
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert len(chat.texts()) == 1, chat.texts()
    (notice,) = _helper_notices(chat)
    assert notice.endswith("HELPER-DONE: 42")
    assert rig.announce_errors == []


class _Waiting(_SlowParent):
    """Main waits for its helper inside its own turn (*waits*), then does *ends*.

    ``yield`` waits with ``sessions_yield(session_key=...)``; ``late yield``
    does once the helper has reported; ``times out`` waits with no hope and
    ``looks`` asks with ``timeout_seconds=0``, while the helper works;
    ``history`` lists a finished helper's transcript, ``long history`` one too
    long to surely reach the model whole, ``early history`` one still working;
    ``last page`` and ``first page`` read its answer by ``answer_offset``.

    *ends* is ``answers`` or ``fails``, or a turn that succeeds and leaves
    your chat without its answer: ``silent`` (no text), ``blank``,
    ``preamble`` (text before the wait, none after), ``no reply``
    (``NO_REPLY``), ``messages elsewhere`` and ``messages by name`` (the
    message tool, to another chat and to one it cannot tell is yours); with
    ``messages`` it answers your chat with that tool. *in_wake* has the wake
    turn do all this, after a first turn that yields to a helper of its own.
    """

    def __init__(
        self,
        manager: SessionManager,
        waits: str,
        *,
        ends: str = "answers",
        helper_says: str,
        in_wake: bool = False,
    ) -> None:
        super().__init__(manager, yields=False)
        self.in_wake = in_wake
        self.waits = waits
        self.ends = ends
        self.helper_says = helper_says
        self.waited: dict[str, Any] = {}
        self.runs: list[tuple[str, str]] = []

    async def _wait(self, helper: str) -> dict[str, Any]:
        if self.waits in ("times out", "looks"):
            seconds = 0
            if self.waits == "times out":
                # The wait runs out at once: no real second is spent.
                runtime = sessions_tool._task_runtime

                async def _too_late(*_args: Any, **_kwargs: Any) -> Any:
                    raise TimeoutError

                seconds, runtime.wait_inline = 1, _too_late
            return json.loads(
                await sessions_tool.sessions_yield(session_key=helper, timeout_seconds=seconds)
            )
        if self.waits == "early history":
            return json.loads(await sessions_tool.sessions_history(helper))
        if self.waits == "yield":
            self.gate.set()
            return json.loads(await sessions_tool.sessions_yield(session_key=helper))
        self.gate.set()
        await self.go_on.wait()
        if self.waits == "late yield":
            return json.loads(await sessions_tool.sessions_yield(session_key=helper))
        offset = {"last page": 0, "first page": 0}.get(self.waits)
        return json.loads(await sessions_tool.sessions_history(helper, answer_offset=offset))

    async def _stream(self, run: Any, event: Any) -> None:
        """One event of the turn, as the gateway's stream loop passes it on."""
        run.stream_observer(event)
        if run.stream_event_sink is not None:
            await run.stream_event_sink(event)

    async def _answer(self, run: Any) -> str:
        """What main does after its wait; the text it leaves in the transcript."""
        target = {"messages": CHAT, "messages elsewhere": "9999", "messages by name": "@you"}.get(
            self.ends
        )
        if target is not None:
            await self._stream(
                run,
                ToolResultEvent(
                    tool_use_id="m1",
                    tool_name="message",
                    result='{"ok": true}',
                    arguments={"channel": "tg", "target": target, "text": "It says 42."},
                ),
            )
        text = {"answers": "The helper says 42.", "blank": " \n", "no reply": "`NO_REPLY`"}.get(
            self.ends, ""
        )
        if text:
            await self._stream(run, TextDeltaEvent(text=text))
        reply = text if self.ends == "answers" else ""
        await self._stream(run, DoneEvent(text=reply))
        return reply

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        self.runs.append((run.session_key, run.task_id))
        try:
            if self.roles.get(run.session_key) == "first helper":
                reply = "FIRST-DONE"
            elif run.session_key != MAIN:
                await self.gate.wait()
                reply = self.helper_says
            elif self.in_wake and [key for key, _ in self.runs].count(MAIN) == 1:
                first = json.loads(await sessions_tool.sessions_spawn(task="start"))["session_key"]
                self.roles[first] = "first helper"
                await sessions_tool.sessions_yield()
                reply = "Waiting for the first helper."
            else:
                helper = json.loads(await sessions_tool.sessions_spawn(task="dig"))["session_key"]
                self.roles[helper] = "helper"
                if self.ends == "preamble":
                    await self._stream(run, TextDeltaEvent(text="Let me ask a helper."))
                self.waited = await self._wait(helper)
                await self._stream(
                    run,
                    ToolResultEvent(
                        tool_use_id="w1",
                        tool_name="sessions_history"
                        if "history" in self.waits
                        else "sessions_yield",
                        result=json.dumps(self.waited),
                        arguments={"session_key": helper},
                    ),
                )
                self.gate.set()
                if self.ends == "fails":
                    raise RuntimeError("main broke after its wait")
                reply = await self._answer(run)
            if reply:
                await self.manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


@pytest.mark.parametrize(
    "waits,told",
    [
        ("yield", False),
        ("late yield", False),
        ("history", False),
        ("last page", False),
        ("times out", True),
        ("looks", True),
        ("early history", True),
        ("long history", True),
        ("first page", True),
    ],
)
async def test_a_helper_main_waited_for_in_its_own_turn_sends_no_notice(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    waits: str,
    told: bool,
) -> None:
    """#4162 item 3: main's answer already carries the result; unless it never got it."""
    says = "HELPER-DONE: 42" + ("." * 5000 if waits in ("long history", "first page") else "")
    team = _Waiting(SessionManager(storage, inject_time_prefix=False), waits, helper_says=says)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    if waits in ("late yield", "history", "long history", "last page", "first page"):
        await _helpers_reported(rig)
        team.go_on.set()
    record = await rig.runtime.wait(main_task, timeout=_PATIENCE)
    assert str(record.status) == "succeeded"
    if told:
        await _until(lambda: bool(chat.sent), "the notice")
    await _helpers_reported(rig)
    await _settled(rig)

    assert len(_helper_notices(chat)) == (1 if told else 0), chat.texts()
    if waits in ("yield", "late yield"):
        assert (team.waited["status"], team.waited["waited"]) == ("succeeded", True)
    # Only the chat line goes: the completion is recorded on main either way.
    assert len(await rig.completions_on(MAIN)) == 1
    assert await rig.wake_rows() == {}


async def test_a_helper_main_waited_for_still_tells_your_chat_when_main_then_fails(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """Main heard the result and broke before it answered: the notice is all there is."""
    team = _Waiting(
        SessionManager(storage, inject_time_prefix=False),
        "yield",
        ends="fails",
        helper_says="HELPER-DONE: 42",
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    record = await rig.runtime.wait(main_task, timeout=_PATIENCE)
    assert str(record.status) == "failed"
    await _until(lambda: bool(chat.sent), "the notice")
    await _settled(rig)
    assert _helper_notices(chat) == [
        "Subagent main completed with status succeeded.\nHELPER-DONE: 42"
    ]


async def test_another_chat_gets_no_line_for_a_helper_whose_result_your_chat_was_told(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """Main answered your chat with the result; the chat that spoke last did not ask for it."""
    team = _Waiting(
        SessionManager(storage, inject_time_prefix=False),
        "yield",
        ends="answers",
        helper_says="HELPER-DONE: 42",
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.manager.get_or_create(MAIN, last_channel="tg", last_to="another-chat")
    main_task = await rig.ask("look into the numbers")
    await rig.runtime.wait(main_task, timeout=_PATIENCE)
    await _settled(rig)

    assert _helper_notices(chat) == []


#: How a turn that waited for its helper can end, and whether the helper's line
#: is still needed: only an answer that reached your chat makes up for it.
_ENDS = [
    ("answers", False),
    ("messages", False),
    ("silent", True),
    ("blank", True),
    ("preamble", True),
    ("no reply", True),
    ("messages elsewhere", True),
    ("messages by name", True),
]


@pytest.mark.parametrize("report", ["held", "late"])
@pytest.mark.parametrize("ends,told", _ENDS)
async def test_a_turn_that_waited_for_its_helper_and_gave_no_answer_tells_your_chat(
    rigs: Callable[[Any, _Chat], _Rig],
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
    told: bool,
    report: str,
) -> None:
    """Main took the result in, and your chat heard nothing of it: the helper's line goes.

    The run's end reaches main's wait before its report is made, so the
    report can find main's turn still running (its line is ``held``) or over
    (``late``).
    """
    team = _Waiting(
        SessionManager(storage, inject_time_prefix=False),
        "late yield" if report == "held" else "yield",
        ends=ends,
        helper_says="HELPER-DONE: 42",
    )
    chat = _Chat()
    rig = rigs(team, chat)
    main_over = asyncio.Event()
    if report == "late":
        notify = subagent_announce._notify_parent_chat

        async def _late(*args: Any, **kwargs: Any) -> None:
            await main_over.wait()
            await notify(*args, **kwargs)

        monkeypatch.setattr(subagent_announce, "_notify_parent_chat", _late)
    main_task = await rig.ask("look into the numbers")
    if report == "held":
        await _helpers_reported(rig)
        assert chat.sent == []
        team.go_on.set()
    record = await rig.runtime.wait(main_task, timeout=_PATIENCE)
    assert str(record.status) == "succeeded"
    assert not rig.runtime.is_task_active(main_task)
    main_over.set()
    if told:
        await _until(lambda: bool(chat.sent), "the notice")
    await _settled(rig)
    line = "Subagent main completed with status succeeded.\nHELPER-DONE: 42"
    assert chat.texts() == ([line] if told else [])
    assert rig.announce_errors == []


@pytest.mark.parametrize("ends,told", [end for end in _ENDS if end[0] != "preamble"])
async def test_a_wake_turn_that_waited_for_a_helper_tells_your_chat_exactly_once(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage, ends: str, told: bool
) -> None:
    """Its answer, or the helper's line: never the fixed notice as well, never neither."""
    team = _Waiting(
        SessionManager(storage, inject_time_prefix=False),
        "late yield",
        ends=ends,
        helper_says="HELPER-DONE: 42",
        in_wake=True,
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("look into the numbers")
    await _helpers_reported(rig, 2)
    team.go_on.set()
    await _until(
        lambda: ends == "messages" or bool(chat.sent),
        "your chat",
    )
    await _settled(rig)

    line = "Subagent main completed with status succeeded.\nHELPER-DONE: 42"
    # A message-tool answer went out through the tool, which the rig only reports.
    answer = [] if ends == "messages" else ["The helper says 42."]
    assert chat.texts() == ([line] if told else answer)
    assert [key for key, _ in team.runs].count(MAIN) == 2
    assert rig.announce_errors == []


async def test_a_heard_run_covers_neither_a_later_run_nor_another_turn() -> None:
    """A later run of the same helper is news again, and so is one another turn waited for."""
    note = subagent_announce.note_child_heard
    note(MAIN, "turn-1", child_task_id="run-1", status="succeeded")
    note(MAIN, "turn-1", child_task_id="run-3", status="running")
    here = ("tg", CHAT, None)

    def heard(turn: str, run: str, *, answered: Any = here, asks: Any = here) -> bool:
        payload = {"parent_session_key": MAIN, "parent_task_id": turn, "task_id": run}
        runtime = SimpleNamespace(answered_chat=lambda _task_id: answered)
        return subagent_announce._heard_by_its_turn(payload, asks, task_runtime=runtime)

    assert heard("turn-1", "run-1")
    assert not heard("turn-1", "run-2")
    assert not heard("turn-1", "run-3")  # it had not ended when it was looked at
    assert not heard("turn-2", "run-1")
    # The answer is another chat's, or there is none on record.
    for answered in (None, ("tg", "9999", None), ("tg", CHAT, "7"), ("slack", CHAT, None)):
        assert not heard("turn-1", "run-1", answered=answered)
    payload = {"parent_session_key": MAIN, "parent_task_id": "turn-1", "task_id": "run-1"}
    assert not subagent_announce._heard_by_its_turn(payload, here, task_runtime=object())


async def test_a_held_line_still_goes_when_your_next_message_replaces_the_turn(
    rigs: Callable[[Any, _Chat], _Rig], storage: SessionStorage
) -> None:
    """Your next message interrupts main after its helper succeeded: the helper's line arrives."""
    team = _SlowParent(SessionManager(storage, inject_time_prefix=False), yields=False)
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("look into the numbers")
    await _helpers_reported(rig)
    assert chat.sent == []

    await rig.ask("never mind, something else", mode="interrupt")
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    record = await rig.runtime.status(main_task)
    assert (record.status, _task_cancel_source(record)) == ("cancelled", "queue_interrupt")
    (notice,) = chat.texts()
    assert notice.startswith("Subagent ") and notice.endswith("HELPER-DONE: 42")
    assert rig.announce_errors == []


async def test_a_wake_the_outbox_gives_up_on_tells_your_chat_in_fixed_words(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#4149: with no notice and no wake turn, your chat is told the answer is not coming."""
    team = _Team(SessionManager(storage, inject_time_prefix=False), {"main": ["writer"]})
    chat = _Chat()
    rig = rigs(team, chat)
    main_task = await rig.ask("write the note")
    await _specialists_working(rig, "writer")

    async def _send(session_key: str, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the runtime does not take it: WRITER-DONE")

    monkeypatch.setattr(rig.runtime, "send", _send)
    team.gate.set()
    await _wake_row_is(rig, group_key(MAIN, main_task), "pending")
    await _settled(rig)
    assert chat.sent == []

    await _outbox_gives_up(rig)
    await _settled(rig)

    assert chat.texts() == [WAKE_FAILED_NOTICE]
    assert chat.sent[0].reply_to == CHAT
    assert len(team.turns_of("main")) == 1


async def test_a_stopped_childs_report_that_outlasts_a_reset_stays_out_of_the_new_chat(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report of a child the reset stopped lands after the reset's wait: it is dropped."""
    monkeypatch.setattr(run_abort, "ABORT_WAIT_TIMEOUT_S", 0.2)
    team = _Team(
        SessionManager(storage, inject_time_prefix=False), {"main": ["writer", "designer"]}
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("write and draw the note")
    await _specialists_working(rig, "writer", "designer")
    report_gate = asyncio.Event()
    announce = rig.runtime._terminal_listener
    assert announce is not None

    async def _slow_report(event: Any) -> None:
        await report_gate.wait()
        await announce(event)

    rig.runtime._terminal_listener = _slow_report
    old_session_id = (await rig.manager.get_session(MAIN)).session_id

    answer = await _handle_sessions_reset({"key": MAIN}, rig.rpc())
    assert answer["reset"] is True
    assert (await rig.manager.get_session(MAIN)).session_id != old_session_id
    report_gate.set()
    await _settled(rig)

    for role in ("writer", "designer"):
        report = await storage.get_child_report(team.key(role))
        assert report is not None and report["cancel_source"] == "parent_abort", role
    assert await rig.completions_on(MAIN) == []
    assert len(team.turns_of("main")) == 1
    assert chat.sent == []
    assert rig.announce_errors == []


async def test_a_hold_whose_recovery_never_settles_is_settled_by_the_next_boot(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """A wake held for a recovery that never ends is sent by a later boot, once."""
    team = _team(SessionManager(storage, inject_time_prefix=False), hold_asides=True)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    await rig.runtime.send(coordinator, f"{ASIDE} how is it going?")
    await _until(lambda: len(team.asides) == 1, "the typed turn")
    rebooted = await _reboot(rig, rigs, storage, _Recovering(coordinator))
    await _settled(rebooted)
    row = await wake_row(storage, group_key(coordinator, yield_task.task_id))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERING_REASON)
    team.aside_gate.set()

    # That recovery never settles (its turn was no longer the newest); three
    # more boots run with no recovery of the coordinator.
    for _ in range(3):
        _forget_spawn_groups()
        await _recover(rebooted)
        await _settled(rebooted)
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rebooted)

    assert [kind for kind, _meta in team.turns_of("coordinator")] == [run_kinds.SUBAGENT] * 2
    (reported,) = await rebooted.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (coordinator, "succeeded")
    assert (await rebooted.manager.get_session(coordinator)).status == "done"
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    assert rebooted.announce_errors == []
    await _nothing_left_over(rebooted)


async def _orphaned_hold(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> tuple[_Rig, str, str]:
    """A coordinator's wake held for a recovery that the reboot never settles."""
    team = _team(SessionManager(storage, inject_time_prefix=False), hold_asides=True)
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    await _specialists_working(rig)
    await rig.runtime.send(coordinator, f"{ASIDE} how is it going?")
    await _until(lambda: len(team.asides) == 1, "the typed turn")
    rebooted = await _reboot(rig, rigs, storage, _Recovering(coordinator))
    await _settled(rebooted)
    team.aside_gate.set()
    await _settled(rebooted)
    key = group_key(coordinator, yield_task.task_id)
    row = await wake_row(storage, key)
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERING_REASON)
    return rebooted, coordinator, key


async def test_an_orphaned_hold_older_than_the_recovery_age_is_dropped_without_a_wake(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """A hold from days ago wakes nobody into your chat; it is given a final reason.

    The coordinator was last touched then too: the other boot sweeps leave it.
    """
    rebooted, coordinator, key = await _orphaned_hold(rigs, storage)
    turns = len(rebooted.team.turns)
    long_ago = int(time.time() * 1000) - 2 * 24 * 60 * 60 * 1000
    await storage.conn.execute(
        "UPDATE turn_deliveries SET created_at = ?, updated_at = ? WHERE delivery_id = ?",
        (long_ago, long_ago, subagent_wake_delivery_id(key)),
    )
    await storage.conn.execute(
        "UPDATE sessions SET updated_at = ? WHERE session_key = ?", (long_ago, coordinator)
    )
    await storage.conn.commit()

    _forget_spawn_groups()
    await _recover(rebooted)
    await _settled(rebooted)

    row = await wake_row(storage, key)
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERY_EXPIRED_REASON)
    assert len(rebooted.team.turns) == turns
    assert rebooted.chat.sent == []
    assert await rebooted.completions_on(MAIN) == []
    assert rebooted.announce_errors == []


async def test_an_expired_hold_that_cannot_be_dropped_is_not_woken_with_a_newer_one(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its final reason fails to stick: the session's newer hold waits for a later boot too.

    Settling the session would send every wake still held on it, the old one included.
    """
    rebooted, coordinator, key = await _orphaned_hold(rigs, storage)
    turns = len(rebooted.team.turns)
    long_ago = int(time.time() * 1000) - 2 * 24 * 60 * 60 * 1000
    await storage.conn.execute(
        "UPDATE turn_deliveries SET created_at = ?, updated_at = ? WHERE delivery_id = ?",
        (long_ago, long_ago, subagent_wake_delivery_id(key)),
    )
    now = int(time.time() * 1000)
    newer = group_key(coordinator, "a-later-turn")
    await storage.conn.commit()
    await SubagentWakeOutbox(storage, clock=lambda: now).drop(
        parent_session_key=coordinator,
        parent_task_id="a-later-turn",
        reason=PARENT_RECOVERING_REASON,
    )

    async def _locked(**_kwargs: Any) -> None:
        raise RuntimeError("the outbox is locked")

    monkeypatch.setattr(rebooted.outbox, "redrop", _locked)
    _forget_spawn_groups()
    await _recover(rebooted)
    await _settled(rebooted)

    for group in (key, newer):
        row = await wake_row(storage, group)
        assert row is not None
        assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERING_REASON), group
    assert len(rebooted.team.turns) == turns
    assert rebooted.chat.sent == []
    assert rebooted.announce_errors == []


async def test_the_boot_sweep_leaves_a_hold_to_a_recovery_that_just_resumed(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    """The recovery ended ``resumed`` and settles the hold next: the sweep does not wake too."""
    rebooted, coordinator, key = await _orphaned_hold(rigs, storage)
    turns = len(rebooted.team.turns)

    _forget_spawn_groups()
    await _recover(rebooted, _Recovering(just_resumed=(coordinator,)))
    await _settled(rebooted)

    row = await wake_row(storage, key)
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_RECOVERING_REASON)
    assert len(rebooted.team.turns) == turns
    assert rebooted.chat.sent == []
