"""A completion notice held for a running turn survives a restart (#4162).

The line is held until the turn that spawned the child ends. When the gateway
stops first, the next boot settles it by the same rules, after the restart
recovery of that turn: the resumed turn may still answer with the result.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.types import DoneEvent, TextDeltaEvent
from agentos.gateway import subagent_announce
from agentos.gateway.boot import _recover_subagent_wakes
from agentos.gateway.subagent_announce import (
    _tracker,
    announce_subagent_completion,
    drain_held_notices,
    record_child_heard,
    reset_held_notices,
)
from agentos.gateway.subagent_notices import SUBAGENT_NOTICE_KIND
from agentos.gateway.subagent_wakes import SubagentWakeOutbox, set_wake_outbox
from agentos.gateway.task_runtime import SubagentCompletionEvent
from agentos.gateway.turn_recovery import MAX_AGE_MS, TurnRecovery
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.tools.builtin import agents as agents_tool
from tests.test_gateway.test_turn_recovery import (
    _CALL,
    _RESULT,
    KEY,
    _Env,
    _interrupted_session,
    _record,
)
from tests.test_gateway.test_turn_recovery_subagent_wake import _abandoned_child

CHILD = "agent:main:subagent:held-child"
CHILD_RUN = "task-held-child"
CHAT = "chat-9"
ROUTE = {
    "channel_name": "tg",
    "channel_id": CHAT,
    "reply_target": {"kind": "channel", "channel_name": "tg", "to": CHAT},
}


class _Chat:
    """Your chat; the resumed turn's own reply goes through ``resolve_delivery_target``."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def get(self, name: str) -> Any:
        return self if name == "tg" else None

    async def send(self, message: Any) -> None:
        assert (message.reply_to or message.metadata.get("channel")) == CHAT
        self.lines.append(str(message.content))


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(agents_tool, "_agent_registry", None)
    _tracker.evict(KEY)
    yield
    set_wake_outbox(None)
    _tracker.evict(KEY)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[_Env]:
    environment = _Env(tmp_path)
    await environment.open()
    set_wake_outbox(SubagentWakeOutbox(environment.storage))
    yield environment
    await drain_held_notices(timeout=5)
    await environment.close()


def _resumed_turn_says(env: _Env, text: str, *, reads_child: bool = False) -> None:
    async def run(message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        assert env.manager is not None and env.runner is not None
        env.runner.turns.append({"session_key": session_key, "message": message})
        if env.runner.release is not None:
            await env.runner.release.wait()
        if reads_child:
            await _hears(env, kwargs["tool_context"].task_id)
        if text:
            await env.manager.append_message(session_key, "assistant", text)
            yield TextDeltaEvent(text=text)
        yield DoneEvent(text=text)

    assert env.runner is not None
    env.runner.run = run  # type: ignore[method-assign]


async def _hears(env: _Env, turn: str) -> None:
    await record_child_heard(
        KEY,
        turn,
        child_task_id=CHILD_RUN,
        status=AgentTaskStatus.SUCCEEDED,
        session_manager=env.manager,
    )


async def _held_line(env: _Env, *, heard: bool = False) -> str:
    """Your chat's turn spawned a child that ended; then the process died under the turn.

    Returns the turn's id.
    """
    assert env.manager is not None and env.storage is not None
    parent = await _interrupted_session(
        env,
        tail="round_complete",
        source_kind="channel",
        run_kind="channel_turn",
        details={"route": ROUTE},
    )
    await env.manager.update(KEY, last_channel="tg", last_to=CHAT)
    await env.manager.create(
        CHILD, spawned_by=KEY, origin={"kind": "subagent", "parent_task_id": parent.task_id}
    )
    await env.manager.append_message(CHILD, "assistant", "42")
    await env.storage.create_agent_task(
        AgentTaskRecord(
            task_id=CHILD_RUN,
            session_key=CHILD,
            run_kind="subagent",
            status=AgentTaskStatus.SUCCEEDED,
            terminal_reason="completed",
        )
    )
    session = await env.manager.get_session(KEY)
    assert session is not None

    async def _never(_task_id: str) -> None:
        await asyncio.Event().wait()

    await announce_subagent_completion(
        SubagentCompletionEvent(
            parent_session_key=KEY,
            child_session_key=CHILD,
            task_id=CHILD_RUN,
            status=AgentTaskStatus.SUCCEEDED,
            terminal_reason="completed",
            agent_id="main",
            parent_task_id=parent.task_id,
            parent_session_id=session.session_id,
        ),
        session_manager=env.manager,
        channel_manager=_Chat(),
        task_runtime=SimpleNamespace(is_task_active=lambda _task: True, wait=_never),
    )
    if heard:
        await _hears(env, parent.task_id)
    assert await _states(env) == ["awaiting"]
    # The turn made another round before the process died.
    await env.manager.write_turn_progress(
        KEY,
        message_id="progress-1",
        tool_calls=None,
        provider_messages=_record([_CALL, _RESULT], round_index=2, phase="round_complete"),
    )
    await env.storage.update_agent_task(parent.task_id, finished_at=int(time.time() * 1000))
    await asyncio.sleep(0.002)  # the boot comes later than what the dead process wrote
    reset_held_notices()
    _tracker.evict(KEY)
    return parent.task_id


async def _states(env: _Env) -> list[str]:
    assert env.storage is not None
    async with env.storage.conn.execute(
        "SELECT state FROM turn_deliveries WHERE kind = ?", (SUBAGENT_NOTICE_KIND,)
    ) as cur:
        return [str(row[0]) for row in await cur.fetchall()]


async def _boot(env: _Env, chat: _Chat, **recovery: Any) -> TurnRecovery:
    turn_recovery = env.recovery(**recovery)
    turn_recovery.start()

    async def listener(event: Any) -> None:
        await announce_subagent_completion(
            event,
            session_manager=env.manager,
            channel_manager=chat,
            task_runtime=env.runtime,
        )

    await _recover_subagent_wakes(
        SimpleNamespace(session_manager=env.manager, turn_recovery=turn_recovery),
        listener=listener,
        task_runtime=env.runtime,
        channel_manager=chat,
    )
    return turn_recovery


async def _over(recovery: TurnRecovery) -> None:
    await recovery.wait_idle(timeout=10)
    assert await drain_held_notices(timeout=10)


LINE = "Subagent main completed with status succeeded.\n42"


async def test_the_line_waits_for_the_resumed_turn_and_goes_once(env: _Env) -> None:
    await _held_line(env)
    _resumed_turn_says(env, "Still on it.")
    assert env.runner is not None
    env.runner.release = asyncio.Event()
    chat = _Chat()

    recovery = await _boot(env, chat)
    for _ in range(500):
        if env.runner.turns:
            break
        await asyncio.sleep(0.01)
    assert env.runner.turns and chat.lines == []
    env.runner.release.set()
    await _over(recovery)

    # It never took the child's result in: the line is the chat's only word of it.
    assert chat.lines == [LINE]
    assert await _states(env) == ["claimed"]
    await _over(await _boot(env, chat))
    assert chat.lines == [LINE]


@pytest.mark.parametrize("where", ["before the restart", "in the resumed turn"])
async def test_a_resumed_turn_that_answers_with_the_result_replaces_the_line(
    env: _Env, where: str
) -> None:
    await _held_line(env, heard=where == "before the restart")
    _resumed_turn_says(env, "The helper says 42.", reads_child=where == "in the resumed turn")
    chat = _Chat()

    await _over(await _boot(env, chat))

    assert chat.lines == []
    assert await _states(env) == ["dropped"]


async def test_a_resumed_turn_that_says_nothing_leaves_the_line(env: _Env) -> None:
    await _held_line(env, heard=True)
    _resumed_turn_says(env, "")
    chat = _Chat()

    await _over(await _boot(env, chat))

    assert chat.lines == [LINE]


async def test_the_line_goes_when_no_turn_is_resumed(env: _Env) -> None:
    await _held_line(env, heard=True)
    chat = _Chat()

    await _over(await _boot(env, chat, auto_resume=False))

    assert chat.lines == [LINE]


async def test_a_second_stop_during_the_resume_leaves_the_line_for_the_next_boot(
    env: _Env,
) -> None:
    await _held_line(env)
    chat = _Chat()
    recovery = await _boot(env, chat, backoff_s=(60.0,))
    await recovery.stop()
    assert await drain_held_notices(timeout=10)
    assert chat.lines == []
    assert await _states(env) == ["awaiting"]

    _resumed_turn_says(env, "Still on it.")
    await _over(await _boot(env, chat))
    assert chat.lines == [LINE]


async def test_a_line_of_a_turn_you_stopped_is_dropped(env: _Env) -> None:
    turn = await _held_line(env)
    assert env.storage is not None
    await env.storage.update_agent_task(
        turn,
        status=AgentTaskStatus.CANCELLED,
        terminal_reason="cancelled",
        details={"route": ROUTE, "cancellation": {"source": "user_abort"}},
    )
    chat = _Chat()

    await _over(await _boot(env, chat))

    assert chat.lines == []
    assert await _states(env) == ["dropped"]


async def test_a_line_stays_out_of_a_reset_chat(env: _Env) -> None:
    await _held_line(env)
    assert env.manager is not None
    await env.manager.rotate_session_id_archive_only(KEY)
    chat = _Chat()

    await _over(await _boot(env, chat, auto_resume=False))

    assert chat.lines == []
    assert await _states(env) == ["dropped"]


async def test_a_line_goes_to_the_chat_it_was_held_for(env: _Env) -> None:
    await _held_line(env)
    assert env.manager is not None
    await env.manager.update(KEY, last_channel="tg", last_to="another-chat")
    chat = _Chat()  # refuses any other chat

    await _over(await _boot(env, chat, auto_resume=False))

    assert chat.lines == [LINE]


async def test_a_line_older_than_the_age_limit_is_dropped(env: _Env) -> None:
    await _held_line(env)
    assert env.storage is not None
    await env.storage.conn.execute(
        "UPDATE turn_deliveries SET created_at = created_at - ?, updated_at = updated_at - ?",
        (MAX_AGE_MS + 60_000, MAX_AGE_MS + 60_000),
    )
    await env.storage.conn.commit()
    chat = _Chat()

    await _over(await _boot(env, chat, auto_resume=False))

    assert chat.lines == []
    assert await _states(env) == ["dropped"]


async def test_the_wake_of_a_group_the_restart_cut_off_replaces_the_line(env: _Env) -> None:
    """A sibling still ran: its group wakes the parent, with this child's result too."""
    turn = await _held_line(env)
    await _abandoned_child(env, turn)
    chat = _Chat()

    await _over(await _boot(env, chat, auto_resume=False))

    assert LINE not in chat.lines
    assert await _states(env) == ["dropped"]


async def test_the_line_goes_when_the_resumed_turn_ends_that_wake(env: _Env) -> None:
    """The sibling's wake is dropped once a resumed turn completed: nobody else tells the chat."""
    turn = await _held_line(env)
    await _abandoned_child(env, turn)
    _resumed_turn_says(env, "Still on it.")
    chat = _Chat()

    await _over(await _boot(env, chat))

    # Numbered: the turn started two subagents of this agent.
    (line,) = chat.lines
    assert line.endswith("completed with status succeeded.\n42")


async def test_a_line_whose_group_was_yielded_to_is_dropped(env: _Env) -> None:
    turn = await _held_line(env)
    outbox = subagent_announce.get_wake_outbox()
    assert outbox is not None
    # Yielded to before the crash; the resumed turn then ends that wake.
    await outbox.await_group(parent_session_key=KEY, parent_task_id=turn)
    assert env.storage is not None
    await env.storage.update_agent_task(turn, finished_at=int(time.time() * 1000) + 1)
    _resumed_turn_says(env, "Still on it.")
    chat = _Chat()

    await _over(await _boot(env, chat))

    assert chat.lines == []
    assert await _states(env) == ["dropped"]
