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
  turn) reports it to main exactly once.

The rig runs the production session lifecycle listener, so session statuses
are asserted as the gateway writes them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos import run_kinds
from agentos.agents.limits import MAX_SPAWN_DEPTH
from agentos.gateway import subagent_announce
from agentos.gateway.background_completion import BackgroundCompletionManager
from agentos.gateway.boot import _make_task_session_lifecycle_listener
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    ReplyTarget,
    RouteEnvelope,
    SourceKind,
    tool_context_from_envelope,
)
from agentos.gateway.run_abort import abort_session_runs
from agentos.gateway.subagent_announce import (
    PARENT_FINISHED_REASON,
    _tracker,
    announce_restart_abandoned_children,
    announce_subagent_completion,
    reconcile_awaiting_wakes,
)
from agentos.gateway.subagent_wakes import SubagentWakeOutbox, group_key, set_wake_outbox
from agentos.gateway.task_runtime import TERMINAL_STATUSES, TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.authority import AUTHORITY_METADATA_KEY
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import current_tool_context

MAIN = "agent:main:webchat:team-flow"
CRON = "cron:job-1:run:r1"
CHAT = "4242"


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


async def _until(predicate: Callable[[], bool], what: str, timeout: float = 5.0) -> None:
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
        self.roles: dict[str, str] = {top: "main"}
        self.turns: list[tuple[str, str, str, dict[str, Any]]] = []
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
        await announce_subagent_completion(
            event, session_manager=self.manager, task_runtime=self.runtime
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_wake_outbox(self.outbox)
        subagent_announce.set_background_completion_manager(self.completion)
        monkeypatch.setattr(sessions_tool, "_session_manager", self.manager)
        monkeypatch.setattr(sessions_tool, "_task_runtime", self.runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())

    async def ask(self, text: str, *, cron: bool = False) -> str:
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
            handle = await self.runtime.enqueue(envelope, text, run_kind=run_kinds.CHANNEL_TURN)
        return handle.task_id

    async def close(self) -> None:
        await self.completion.close(timeout=5)
        await self.runtime.shutdown()

    async def crash(self) -> None:
        """The process dies: its turns end without a trace in the store."""
        self.ledger.dead = True
        self.runtime._terminal_listener = None
        self.runtime._lifecycle_listener = None
        await self.runtime.shutdown(timeout=1)
        await self.completion.close(timeout=1)

    async def stop_main(self) -> Any:
        """You press Stop on main's chat."""
        return await abort_session_runs(
            self.runtime, MAIN, session_manager=self.manager, source="user_abort"
        )

    async def wake_rows(self) -> dict[str, str]:
        rows: dict[str, str] = {}
        for state in ("awaiting", "pending", "delivered", "dropped"):
            for row in await self.storage.list_subagent_wakes(state):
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
        set_wake_outbox(None)
        subagent_announce.set_background_completion_manager(None)
        _forget_spawn_groups()


def _forget_spawn_groups() -> None:
    """What a process restart does to the in-memory group marks."""
    for parent, _task in list(_tracker._closed | _tracker._woken):
        _tracker.evict(parent)


async def _settled(rig: _Rig) -> None:
    """Every turn has ended and every wake hand-off is done."""
    for _ in range(3):
        await rig.completion.drain(timeout=5)
        for task in await rig.runtime.list():
            if task.status not in TERMINAL_STATUSES:
                await rig.runtime.wait(task.task_id, timeout=5)
        await asyncio.sleep(0.05)


async def _yielded(rig: _Rig, role: str) -> str:
    """Wait for *role*'s yielding turn to end; return its session key."""
    team = rig.team
    await _until(lambda: len(team.keys(role)) == 1, f"{role} to be spawned")
    key = team.key(role)
    await _until(lambda: len(team.turns_of(role)) == 1, f"{role}'s turn")
    (task,) = await rig.runtime.list(session_key=key)
    await rig.runtime.wait(task.task_id, timeout=5)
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

    async def _dies(parent_session_key: str, *args: Any, **kwargs: Any) -> Any:
        if parent_session_key == coordinator:
            raise RuntimeError("process killed")
        return await real_prepare(parent_session_key, *args, **kwargs)

    monkeypatch.setattr(subagent_announce, "_prepare_parent_wake", _dies)
    team.gate.set()
    for role in ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(team.turns_of(r)) == 1, role)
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
    await rig.runtime.wait(run_task, timeout=10)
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
    await rig.runtime.wait(main_task, timeout=5)

    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)

    assert [kind for kind, _meta in team.turns_of("main")][1] == run_kinds.DEFAULT
    assert "Subagents: 2/2 succeeded" in team.messages_of("main")[1]
    assert len(await rig.completions_on(MAIN)) == 2
    assert len(chat.sent) == 1
    assert await rig.wake_rows() == {group_key(MAIN, main_task): "delivered"}


async def test_a_coordinator_you_stop_while_it_waits_is_not_woken_again(
    rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage
) -> None:
    team = _team(SessionManager(storage, inject_time_prefix=False))
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("plan the launch with the team")
    coordinator = await _yielded(rig, "coordinator")
    (yield_task,) = await rig.runtime.list(session_key=coordinator)
    for role in ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(team.turns_of(r)) == 1, role)

    rig.manager.attach_task_runtime(rig.runtime)
    await rig.manager.kill_session(coordinator)  # its specialists are stopped with it
    await _settled(rig)

    assert len(team.turns_of("coordinator")) == 1
    rows = await rig.wake_rows()
    assert rows[group_key(coordinator, yield_task.task_id)] == "dropped"
    assert chat.sent == []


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
    row = await storage.get_subagent_wake(group_key(coordinator, yield_task.task_id))
    assert row is not None
    assert (row["state"], row["reason"]) == ("dropped", PARENT_FINISHED_REASON)
    assert len(team.turns_of("coordinator")) == 1
    assert len(chat.sent) == 1


async def _reboot(rig: _Rig, rigs: Callable[[_Team, _Chat], _Rig], storage: SessionStorage) -> _Rig:
    """Kill *rig*'s process and boot a new one on the same store, as the gateway does."""
    await rig.crash()
    await storage.mark_abandoned_agent_tasks()
    _forget_spawn_groups()
    team = rig.team
    team.manager = SessionManager(storage, inject_time_prefix=False)
    rebooted = rigs(team, rig.chat)
    await announce_restart_abandoned_children(
        storage=storage, listener=rebooted._announce, max_age_ms=10 * 60 * 1000
    )
    await reconcile_awaiting_wakes(session_manager=rebooted.manager, task_runtime=rebooted.runtime)
    return rebooted


async def _specialists_working(rig: _Rig, *roles: str) -> None:
    for role in roles or ("writer", "designer", "analyst"):
        await _until(lambda r=role: len(rig.team.turns_of(r)) == 1, role)


@pytest.mark.xfail(strict=True, reason="stop does not reach a waiting coordinator yet")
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


@pytest.mark.xfail(strict=True, reason="stop does not reach a waiting coordinator yet")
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


@pytest.mark.xfail(strict=True, reason="stop does not reach a waiting coordinator yet")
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
    row = await storage.get_subagent_wake(group_key(coordinator, yield_task.task_id))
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
