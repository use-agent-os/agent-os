"""A scheduled run collects its subagents inside its own turn.

A cron run is one-shot: once its turn ends the run is recorded and delivered,
so a subagent completion cannot be pushed back to it later the way it is to a
chat session. ``sessions_yield`` in a cron turn therefore waits for the
children that turn spawned and returns their results, and the spawn group is
never closed, so no parent wake is recorded or sent.

Nothing here waits on a wall-clock timer: a child finishes when the test says
so, and the settle poll is set to zero.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway import subagent_announce
from agentos.gateway.subagent_announce import (
    _tracker,
    announce_subagent_completion,
    await_spawn_group,
    set_background_completion_manager,
    spawn_group_pending,
)
from agentos.gateway.task_runtime import SubagentCompletionEvent
from agentos.session.models import AgentTaskStatus, SessionStatus
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import CallerKind, InteractionMode, ToolContext, current_tool_context

PARENT = "cron:job-1:run:abcd1234"
PARENT_TASK = "task-cron-turn"


class _Row:
    def __init__(self, session_key: str, *, parent_task_id: str = PARENT_TASK) -> None:
        self.session_key = session_key
        self.spawned_by = PARENT
        self.parent_session_key = PARENT
        self.agent_id = "reviewer"
        self.status = "running"
        self.origin = {"kind": "subagent", "parent_task_id": parent_task_id}


class _Manager:
    """The slice of the session manager the announce and the wait read."""

    def __init__(self, rows: list[_Row], transcripts: dict[str, str]) -> None:
        self.rows = rows
        self.transcripts = transcripts
        self.messages: list[tuple[str, str]] = []

    async def list_sessions(
        self, agent_id=None, status=None, limit=100, offset=0, spawned_by=None
    ) -> list[_Row]:
        rows = [row for row in self.rows if spawned_by is None or row.spawned_by == spawned_by]
        return rows[offset : offset + limit]

    async def read_transcript(self, session_key: str, limit: int = 50) -> list[Any]:
        text = self.transcripts.get(session_key, "")
        return [SimpleNamespace(role="assistant", content=text)] if text else []

    async def append_message(self, key: str, *, role: str, content: str, **_: Any) -> None:
        self.messages.append((key, role))

    async def get_session(self, key: str) -> Any:
        return SimpleNamespace(session_key=key, last_channel=None, last_to=None)

    async def get_current_session(self) -> Any:
        return None

    async def finish(self, session_key: str, *, status: SessionStatus) -> None:
        for row in self.rows:
            if row.session_key == session_key:
                row.status = str(status)


class _Runtime:
    """Children run until the test finishes them; a wake would be recorded."""

    def __init__(self, manager: _Manager) -> None:
        self.manager = manager
        self.done: dict[str, asyncio.Event] = {}
        self.sent: list[str] = []
        self.inline_waiters: list[str | None] = []

    def start(self, child: str) -> None:
        self.done[child] = asyncio.Event()

    def active_task_ids(self, session_key: str) -> list[str]:
        event = self.done.get(session_key)
        return [f"task:{session_key}"] if event is not None and not event.is_set() else []

    async def wait(self, task_id: str, timeout: float | None = None) -> Any:
        await asyncio.wait_for(self.done[task_id.removeprefix("task:")].wait(), timeout)
        return SimpleNamespace(task_id=task_id)

    async def wait_inline(
        self, task_id: str, *, waiter_task_id: str | None, timeout: float | None = None
    ) -> Any:
        self.inline_waiters.append(waiter_task_id)
        return await self.wait(task_id, timeout)

    async def send(self, session_key: str, message: str, *_: Any, **__: Any) -> Any:
        self.sent.append(session_key)
        return SimpleNamespace(task_id="wake")

    async def finish(self, child: str) -> None:
        """The child's run ends, then its completion is announced, as in the gateway."""
        self.done[child].set()
        await announce_subagent_completion(
            SubagentCompletionEvent(
                parent_session_key=PARENT,
                child_session_key=child,
                task_id=f"task:{child}",
                status=AgentTaskStatus.SUCCEEDED,
                terminal_reason="completed",
                agent_id="reviewer",
                parent_task_id=PARENT_TASK,
            ),
            session_manager=self.manager,
            task_runtime=self,
        )


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch):
    _tracker.evict(PARENT)
    set_background_completion_manager(None)
    monkeypatch.setattr(subagent_announce, "_INLINE_SETTLE_POLL_S", 0.0)
    yield
    _tracker.evict(PARENT)
    set_background_completion_manager(None)


def _group(*children: str) -> tuple[_Manager, _Runtime]:
    manager = _Manager(
        [_Row(child) for child in children],
        {child: f"findings of {child}" for child in children},
    )
    runtime = _Runtime(manager)
    for child in children:
        runtime.start(child)
    return manager, runtime


def _cron_ctx() -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.CRON,
        interaction_mode=InteractionMode.UNATTENDED,
        session_key=PARENT,
        task_id=PARENT_TASK,
    )


async def _settled(task: asyncio.Task[Any]) -> bool:
    for _ in range(50):
        if task.done():
            return True
        await asyncio.sleep(0)
    return task.done()


async def test_wait_returns_every_childs_result_and_sends_no_wake() -> None:
    manager, runtime = _group("agent:reviewer:subagent:a", "agent:reviewer:subagent:b")

    waiting = asyncio.create_task(
        await_spawn_group(
            PARENT,
            PARENT_TASK,
            session_manager=manager,
            task_runtime=runtime,
            timeout=3600,
            waiter_task_id=PARENT_TASK,
        )
    )
    assert not await _settled(waiting)
    await runtime.finish("agent:reviewer:subagent:a")
    assert not await _settled(waiting)  # one child is still running
    await runtime.finish("agent:reviewer:subagent:b")
    result = await asyncio.wait_for(waiting, timeout=5)

    assert result.pending == []
    assert [payload["child_session_key"] for payload in result.payloads] == [
        "agent:reviewer:subagent:a",
        "agent:reviewer:subagent:b",
    ]
    assert result.payloads[0]["result"]["text"] == "findings of agent:reviewer:subagent:a"
    message = result.message()
    assert "Subagents: 2/2 succeeded" in message
    assert "findings of agent:reviewer:subagent:b" in message
    assert "<untrusted_subagent_result>" in message
    # The waiting turn gave its slot back while it waited.
    assert runtime.inline_waiters and set(runtime.inline_waiters) == {PARENT_TASK}
    # The group was never closed: nothing is pushed to the run's session.
    assert runtime.sent == []
    assert not _tracker.is_closed(PARENT, PARENT_TASK)


async def test_wait_reports_children_still_running_at_the_deadline() -> None:
    manager, runtime = _group("agent:reviewer:subagent:slow")

    result = await await_spawn_group(
        PARENT, PARENT_TASK, session_manager=manager, task_runtime=runtime, timeout=0
    )

    assert result.payloads == []
    assert result.pending == ["agent:reviewer:subagent:slow"]
    assert await spawn_group_pending(PARENT, PARENT_TASK, session_manager=manager) == [
        "agent:reviewer:subagent:slow"
    ]


async def test_wait_ignores_children_of_another_turn() -> None:
    manager = _Manager([_Row("agent:reviewer:subagent:other", parent_task_id="task-older")], {})
    runtime = _Runtime(manager)
    runtime.start("agent:reviewer:subagent:other")

    result = await await_spawn_group(
        PARENT, PARENT_TASK, session_manager=manager, task_runtime=runtime, timeout=3600
    )

    assert result.payloads == []
    assert result.pending == []


async def test_a_child_whose_completion_is_still_being_recorded_is_not_done() -> None:
    """The run ends just before its completion is announced: wait for the announce."""
    manager, runtime = _group("agent:reviewer:subagent:a")
    runtime.done["agent:reviewer:subagent:a"].set()  # run ended, not yet announced

    waiting = asyncio.create_task(
        await_spawn_group(
            PARENT, PARENT_TASK, session_manager=manager, task_runtime=runtime, timeout=3600
        )
    )
    assert not await _settled(waiting)
    await runtime.finish("agent:reviewer:subagent:a")
    result = await asyncio.wait_for(waiting, timeout=5)

    assert [payload["status"] for payload in result.payloads] == ["succeeded"]


async def _yield(ctx: ToolContext, **kwargs: Any) -> str:
    token = current_tool_context.set(ctx)
    try:
        return await sessions_tool.sessions_yield(**kwargs)
    finally:
        current_tool_context.reset(token)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch):
    def _wire(manager: Any, runtime: Any) -> None:
        monkeypatch.setattr(sessions_tool, "_session_manager", manager)
        monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)

    return _wire


async def test_cron_yield_returns_the_results_in_the_same_turn(wired) -> None:
    manager, runtime = _group("agent:reviewer:subagent:a")
    wired(manager, runtime)

    yielding = asyncio.create_task(_yield(_cron_ctx()))
    assert not await _settled(yielding)
    await runtime.finish("agent:reviewer:subagent:a")
    text = await asyncio.wait_for(yielding, timeout=5)

    assert "findings of agent:reviewer:subagent:a" in text
    assert "Subagents: 1/1 succeeded" in text
    # Not the ``yielded`` payload that ends a turn: the run goes on to answer.
    assert '"status": "yielded"' not in text
    assert runtime.sent == []
    assert not _tracker.is_closed(PARENT, PARENT_TASK)


async def test_cron_yield_says_what_is_still_running_when_it_times_out(wired) -> None:
    manager, runtime = _group("agent:reviewer:subagent:slow")
    wired(manager, runtime)

    payload = json.loads(await _yield(_cron_ctx(), timeout_seconds=0))

    assert payload["status"] == "waiting"
    assert payload["timed_out"] is True
    assert payload["pending"] == ["agent:reviewer:subagent:slow"]


async def test_cron_yield_with_no_subagents_does_not_end_the_turn(wired) -> None:
    manager = _Manager([], {})
    wired(manager, _Runtime(manager))

    payload = json.loads(await _yield(_cron_ctx()))

    assert payload["status"] == "completed"
    assert payload["waited"] is False


async def test_a_chat_turn_still_yields_and_closes_its_group(wired) -> None:
    manager, runtime = _group("agent:reviewer:subagent:a")
    wired(manager, runtime)
    chat = ToolContext(caller_kind=CallerKind.WEB, session_key=PARENT, task_id=PARENT_TASK)

    payload = json.loads(await _yield(chat))

    assert payload["status"] == "yielded"
    assert _tracker.is_closed(PARENT, PARENT_TASK)


def _event(child: str, *, parent_collects: bool, status: AgentTaskStatus) -> Any:
    return SubagentCompletionEvent(
        parent_session_key=PARENT,
        child_session_key=child,
        task_id=f"task:{child}",
        status=status,
        terminal_reason="completed" if status is AgentTaskStatus.SUCCEEDED else "process_restart",
        agent_id="reviewer",
        parent_task_id=PARENT_TASK,
        parent_collects=parent_collects,
    )


@pytest.mark.parametrize("parent_collects", [True, False])
async def test_a_scheduled_run_is_never_woken_even_when_its_group_reads_as_closed(
    parent_collects: bool,
) -> None:
    """The wake would start a turn on the run's session after the run is over,
    with none of the cron turn's limits: the runtime's cron route is gone by
    then. The marker on the child decides, not whether the group was closed."""
    manager, runtime = _group("agent:reviewer:subagent:a")
    _tracker.mark_closed(PARENT, PARENT_TASK)

    await announce_subagent_completion(
        _event(
            "agent:reviewer:subagent:a",
            parent_collects=parent_collects,
            status=AgentTaskStatus.SUCCEEDED,
        ),
        session_manager=manager,
        task_runtime=runtime,
    )

    assert manager.rows[0].status == "done"  # recorded either way
    assert runtime.sent == ([] if parent_collects else [PARENT])


async def test_a_restart_does_not_wake_the_run_whose_children_it_abandoned() -> None:
    manager, runtime = _group("agent:reviewer:subagent:a")
    abandoned = SimpleNamespace(
        task_id="task:agent:reviewer:subagent:a",
        session_key="agent:reviewer:subagent:a",
        agent_id="reviewer",
        run_kind="subagent",
        status=AgentTaskStatus.ABANDONED,
        terminal_reason="process_restart",
        created_at=1,
        details={
            "metadata": {
                "parent_session_key": PARENT,
                "parent_task_id": PARENT_TASK,
                "parent_collects": True,
            }
        },
    )

    class _Storage:
        async def list_interrupted_agent_tasks(self, reasons: list[str], **_: Any) -> list[Any]:
            return [abandoned]

        async def update_agent_task(self, task_id: str, **fields: Any) -> None:
            abandoned.details = fields["details"]

    async def listener(event: Any) -> None:
        await announce_subagent_completion(event, session_manager=manager, task_runtime=runtime)

    announced = await subagent_announce.announce_restart_abandoned_children(
        storage=_Storage(), listener=listener, max_age_ms=1000, now_ms=10_000
    )

    assert announced == 1
    assert manager.rows[0].status != "running"  # the child is closed out
    assert runtime.sent == []
    assert not _tracker.is_closed(PARENT, PARENT_TASK)


class _SpawnManager:
    has_agent_registry = False

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return None

    async def list_sessions(self, **_: Any) -> list:
        return []

    async def create(self, **_: Any) -> None:
        return None

    async def append_message(self, *_: Any, **__: Any) -> None:
        return None


class _SpawnRuntime:
    def __init__(self) -> None:
        self.envelopes: list[Any] = []

    async def enqueue(self, envelope: Any, _task: str, **_: Any) -> Any:
        self.envelopes.append(envelope)
        return SimpleNamespace(task_id="t-child")


async def test_only_a_cron_turns_children_are_marked_for_inline_collection(wired) -> None:
    runtime = _SpawnRuntime()
    wired(_SpawnManager(), runtime)
    chat = ToolContext(caller_kind=CallerKind.WEB, session_key="agent:main:main", task_id="t")

    for ctx in (_cron_ctx(), chat):
        token = current_tool_context.set(ctx)
        try:
            await sessions_tool.sessions_spawn(task="check the facts")
        finally:
            current_tool_context.reset(token)

    cron_child, chat_child = runtime.envelopes
    assert cron_child.metadata["parent_collects"] is True
    assert "parent_collects" not in chat_child.metadata


def test_spawn_result_tells_a_cron_turn_to_collect_its_children() -> None:
    cron = sessions_tool.completion_hint(_cron_ctx(), pushed="pushed text")
    chat = sessions_tool.completion_hint(
        ToolContext(caller_kind=CallerKind.WEB, session_key="agent:main:main"),
        pushed="pushed text",
    )

    assert cron["completion_delivery"] == "returned_by_sessions_yield"
    assert "sessions_yield" in cron["yield_instruction"]
    assert chat == {
        "completion_delivery": "pushed_to_parent_session",
        "yield_instruction": "pushed text",
    }
