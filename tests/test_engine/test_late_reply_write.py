"""A stop during a reply write the store stalls on, and what the store then does.

The store here stalls where a cancel cannot reach it (a statement already
handed to the database thread) and completes later, long after the stop's
budget ran out. Whatever it does then, the stop's view and the store's view
must agree: the reply is in history and counted, or it is absent and stays
absent.

Each test drives a real ``TurnRunner`` under a real ``TaskRuntime`` over an
in-memory session store. Nothing sleeps: the stall is an event the test
releases, and the stop budget is zero.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskStatus, SessionIntent
from agentos.session.storage import SessionStorage
from agentos.tools.types import CallerKind, ToolContext
from tests.fakes import ScriptedProvider, done, text
from tests.test_engine.test_harness_terminal_paths import _rows, _runner, _texts, _user_texts
from tests.test_gateway.test_task_runtime_cooperative_cancel import _Storage

KEY = "agent:main:webchat:late-reply-write"


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
def _no_stop_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop budget is over the moment the stop arrives."""
    from agentos.engine.turn_runner import turn_finalizer_stage

    monkeypatch.setattr(turn_finalizer_stage, "_APPEND_CANCEL_GRACE_S", 0.0)


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def manager(storage: SessionStorage, tmp_path: Path) -> SessionManager:
    return SessionManager(storage, inject_time_prefix=False, checkpoint_workspace_dir=tmp_path)


class _StalledStore:
    """Stalls one step of the first reply write out of a cancel's reach.

    ``step`` is where the store hangs until :attr:`release` is set:

    * ``"insert"`` -- before the row's transaction begins: nothing is
      committed while it hangs;
    * ``"statement"`` -- inside the transaction, in the INSERT itself;
    * ``"commit"`` -- inside the commit of the row;
    * ``"touch"`` -- the row is committed, the append's next step (the
      session touch) hangs.

    The stalled step runs in a task of its own behind a shield, the way a
    statement handed to the database thread does: cancelling the writer does
    not stop it, and it completes once released.
    """

    def __init__(
        self, storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, *, step: str
    ) -> None:
        self.step = step
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.error: BaseException | None = None
        self._armed = step == "insert"
        self._used = False
        self._real_append = storage.append_transcript_entry
        self._real_touch = storage.touch_session
        self._real_commit = storage.conn.commit
        monkeypatch.setattr(storage, "append_transcript_entry", self._append)
        if step == "touch":
            monkeypatch.setattr(storage, "touch_session", self._touch)
        if step == "commit":
            monkeypatch.setattr(storage.conn, "commit", self._commit)
        if step == "statement":
            self._real_execute = storage.conn.execute
            monkeypatch.setattr(storage.conn, "execute", self._execute)

    async def _out_of_reach(self, work: Any) -> Any:
        self._used = True

        async def stalled() -> Any:
            self.started.set()
            await self.release.wait()
            try:
                return await work()
            except BaseException as exc:
                self.error = exc
                raise
            finally:
                self.finished.set()

        task = asyncio.ensure_future(stalled())
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    async def _append(self, entry: Any, **kwargs: Any) -> Any:
        if entry.role != "assistant" or self._used:
            return await self._real_append(entry, **kwargs)
        if self.step == "insert":
            return await self._out_of_reach(lambda: self._real_append(entry, **kwargs))
        self._armed = True
        return await self._real_append(entry, **kwargs)

    async def _touch(self, *args: Any, **kwargs: Any) -> Any:
        if not self._armed or self._used:
            return await self._real_touch(*args, **kwargs)
        return await self._out_of_reach(lambda: self._real_touch(*args, **kwargs))

    def _execute(self, sql: str, *args: Any) -> Any:
        statement = self._real_execute(sql, *args)
        if not self._armed or self._used or not sql.startswith("INSERT INTO transcript_entries"):
            return statement
        return _StalledStatement(statement, self._out_of_reach)

    async def _commit(self) -> Any:
        if not self._armed or self._used:
            return await self._real_commit()
        return await self._out_of_reach(self._real_commit)

    async def let_go(self) -> None:
        """Let the stalled step complete, and whatever was left to it."""
        self.release.set()
        await asyncio.wait_for(self.finished.wait(), 5)
        try:
            from agentos.engine.turn_runner.turn_finalizer_stage import settle_detached_writes
        except ImportError:  # a tree without the fix has nothing detached
            await asyncio.sleep(0)
            return
        await asyncio.wait_for(settle_detached_writes(), 5)


class _StalledStatement:
    """A statement of the connection (``async with conn.execute(...)``) that stalls."""

    def __init__(self, statement: Any, out_of_reach: Any) -> None:
        self._statement = statement
        self._out_of_reach = out_of_reach

    async def __aenter__(self) -> Any:
        return await self._out_of_reach(self._statement.__aenter__)

    async def __aexit__(self, *exc_info: Any) -> Any:
        return await self._statement.__aexit__(*exc_info)


class _Gateway:
    """A real ``TaskRuntime`` over the runner, sharing its session write lock."""

    def __init__(self, runner: TurnRunner, manager: SessionManager) -> None:
        self.tasks = _Storage({})
        self.events: list[tuple[str, dict[str, Any]]] = []

        async def handler(run: Any) -> None:
            await manager.append_message(KEY, "user", run.message)
            ctx = ToolContext(caller_kind=CallerKind.WEB)
            async for _event in runner.run(
                run.message, KEY, tool_context=ctx, history_has_persisted_user=True
            ):
                pass

        async def emit(_session_key: str, event: str, payload: dict[str, Any]) -> None:
            self.events.append((event, payload))

        self.runtime = TaskRuntime(
            storage=self.tasks, turn_handler=handler, event_emitter=emit, cancel_grace_s=5.0
        )
        runner.set_session_lock_provider(self.runtime._get_session_lock_for_turn)

    async def send(self, message: str) -> str:
        handle = await self.runtime.enqueue(
            RouteEnvelope(
                source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=KEY
            ),
            message,
            run_kind="default",
        )
        return str(handle.task_id)

    async def stop(self, task_id: str, *, times: int = 1) -> Any:
        for _ in range(times):
            await self.runtime.cancel(task_id=task_id, source="user")
        return await self.finish(task_id)

    async def finish(self, task_id: str) -> Any:
        await self.runtime.wait(task_id, timeout=10)
        return self.tasks.records[task_id]

    def event(self, name: str) -> dict[str, Any]:
        return next(payload for event, payload in reversed(self.events) if event == name)


async def _stopped_first_turn(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    step: str,
    stops: int = 1,
) -> tuple[_Gateway, _StalledStore, ScriptedProvider, Any]:
    """Run "Say hello." until its reply write stalls at *step*, then stop it."""
    provider = ScriptedProvider(
        [
            [text("Hello there."), done(input_tokens=40, output_tokens=6)],
            [text("Still here."), done(input_tokens=50, output_tokens=7)],
        ]
    )
    runner = _runner(manager, provider, tmp_path)
    await manager.create(KEY)
    store = _StalledStore(storage, monkeypatch, step=step)
    gateway = _Gateway(runner, manager)
    task_id = await gateway.send("Say hello.")
    await asyncio.wait_for(store.started.wait(), 5)
    record = await gateway.stop(task_id, times=stops)
    return gateway, store, provider, record


def _contents(rows: list[tuple[str, str, bool]]) -> list[tuple[str, str]]:
    return [(role, content) for role, content, _ in rows]


async def _totals(storage: SessionStorage) -> tuple[int, int]:
    session = await storage.get_session(KEY)
    assert session is not None
    return (session.input_tokens or 0, session.output_tokens or 0)


# ---------------------------------------------------------------------------
# The budget ran out before the row was committed: the reply is not kept
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stops", [1, 2], ids=["one-stop", "two-stops"])
async def test_a_reply_write_given_up_by_a_stop_never_lands_after_the_next_turn(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stops: int,
) -> None:
    gateway, store, provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step="insert", stops=stops
    )
    assert record.status == AgentTaskStatus.CANCELLED
    assert _contents(await _rows(storage)) == [("user", "Say hello.")]

    # The next message is sent at once, and its turn runs to its end.
    second = await gateway.finish(await gateway.send("And now?"))
    assert second.status == AgentTaskStatus.SUCCEEDED
    request = provider.calls[-1].messages
    assert _user_texts(request) == ["Say hello.", "And now?"]
    assert _texts(request, "assistant") == []

    # The store comes back and completes the write it was handed.
    await store.let_go()

    # The transcript is what the second request was built from, plus its reply.
    assert _contents(await _rows(storage)) == [
        ("user", "Say hello."),
        ("user", "And now?"),
        ("assistant", "Still here."),
    ]
    # Only the second turn's usage is in the totals: the first reply is not kept.
    assert await _totals(storage) == (50, 7)


async def test_a_refused_late_write_is_a_distinct_outcome_not_a_failed_insert(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.session.turn_write import TurnWriteRefusedError

    _gateway, store, _provider, _record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step="insert"
    )
    await store.let_go()

    assert isinstance(store.error, TurnWriteRefusedError)
    assert _contents(await _rows(storage)) == [("user", "Say hello.")]


async def test_a_stop_that_gives_up_on_the_reply_write_says_the_reply_was_not_saved(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, store, _provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step="insert"
    )

    # The client streamed the whole reply; the run's end says it is not in
    # history, on the task record and on both terminal events.
    assert record.status == AgentTaskStatus.CANCELLED
    assert record.terminal_reason == "cancelled"
    assert record.error_class == "reply_not_saved"
    assert "not saved" in record.error_message
    assert "not saved" in gateway.event("task.cancelled")["terminal_message"]
    frame = gateway.event("session.event.done")
    assert frame["state"] == "aborted"
    assert frame["code"] == "reply_not_saved"
    assert "not saved" in frame["terminal_message"]

    await store.let_go()
    assert _contents(await _rows(storage)) == [("user", "Say hello.")]


async def test_a_write_revoked_inside_its_transaction_is_rolled_back_by_the_store(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The INSERT is on the database thread when the stop gives up on it."""
    gateway, store, provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step="statement"
    )
    assert record.status == AgentTaskStatus.CANCELLED
    assert record.error_class == "reply_not_saved"

    # The statement completes; the store finds the token revoked before it
    # commits and rolls the insert back itself (the writer was not cancelled
    # away from it, so no half-done transaction is left for the next commit).
    await store.let_go()
    assert storage.conn.in_transaction is False
    assert _contents(await _rows(storage)) == [("user", "Say hello.")]

    second = await gateway.finish(await gateway.send("And now?"))
    assert second.status == AgentTaskStatus.SUCCEEDED
    assert _texts(provider.calls[-1].messages, "assistant") == []
    assert _contents(await _rows(storage)) == [
        ("user", "Say hello."),
        ("user", "And now?"),
        ("assistant", "Still here."),
    ]


async def test_a_stop_before_any_reply_does_not_claim_a_lost_reply(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
) -> None:
    """A plain stop keeps its plain ending: nothing was shown, nothing is lost."""
    entered = asyncio.Event()

    async def handler(_run: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    tasks = _Storage({})
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(_session_key: str, event: str, payload: dict[str, Any]) -> None:
        events.append((event, payload))

    runtime = TaskRuntime(storage=tasks, turn_handler=handler, event_emitter=emit)
    handle = await runtime.enqueue(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=KEY
        ),
        "Say hello.",
        run_kind="default",
    )
    await asyncio.wait_for(entered.wait(), 5)
    await runtime.cancel(task_id=handle.task_id, source="user")
    await runtime.wait(handle.task_id, timeout=10)

    record = tasks.records[handle.task_id]
    assert (record.status, record.terminal_reason) == (AgentTaskStatus.CANCELLED, "cancelled")
    assert record.error_class is None
    frame = next(payload for event, payload in events if event == "session.event.done")
    assert "code" not in frame and "terminal_message" not in frame


# ---------------------------------------------------------------------------
# The row was committed (or its commit had begun): the reply is kept
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stops", [1, 2], ids=["one-stop", "two-stops"])
@pytest.mark.parametrize("step", ["commit", "touch"])
async def test_a_reply_the_store_committed_is_kept_completed_and_counted(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    stops: int,
) -> None:
    gateway, store, provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step=step, stops=stops
    )

    # The stop did not wait for the store, and the run is the completed one
    # its history shows: the whole reply was produced and is (being) stored.
    assert record.status == AgentTaskStatus.SUCCEEDED
    assert record.terminal_reason == "completed"
    assert record.error_class is None

    await store.let_go()

    assert store.error is None
    assert _contents(await _rows(storage)) == [
        ("user", "Say hello."),
        ("assistant", "Hello there."),
    ]
    # Its usage reached the session totals, once.
    assert await _totals(storage) == (40, 6)

    second = await gateway.finish(await gateway.send("And now?"))
    assert second.status == AgentTaskStatus.SUCCEEDED
    request = provider.calls[-1].messages
    assert _user_texts(request) == ["Say hello.", "And now?"]
    assert _texts(request, "assistant") == ["Hello there."]
    assert await _totals(storage) == (90, 13)


async def test_the_next_turn_waits_for_a_kept_reply_whose_append_is_unfinished(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop, then the next message at once, while the first append still hangs."""
    gateway, store, provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step="touch"
    )
    assert record.status == AgentTaskStatus.SUCCEEDED

    second_id = await gateway.send("And now?")
    # The append the stop left running still holds the session's write lock,
    # and a turn is admitted only once that lock is free: nothing of the
    # second turn is written or sent before the first append is over.
    for _ in range(50):
        await asyncio.sleep(0)
    assert len(provider.calls) == 1
    assert _contents(await _rows(storage)) == [
        ("user", "Say hello."),
        ("assistant", "Hello there."),
    ]

    await store.let_go()
    second = await gateway.finish(second_id)
    assert second.status == AgentTaskStatus.SUCCEEDED
    request = provider.calls[-1].messages
    assert _user_texts(request) == ["Say hello.", "And now?"]
    assert _texts(request, "assistant") == ["Hello there."]
    assert _contents(await _rows(storage)) == [
        ("user", "Say hello."),
        ("assistant", "Hello there."),
        ("user", "And now?"),
        ("assistant", "Still here."),
    ]
    assert await _totals(storage) == (90, 13)


@pytest.mark.parametrize("step", ["commit", "touch"])
async def test_a_reset_before_the_store_resumes_keeps_the_old_turn_out_of_the_new_totals(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    """The stop's wait ran out, the session was reset, then the store resumed.

    The kept reply belongs to the session identity that was reset away, so
    its usage must not land in the new session's totals.
    """
    _gateway, store, _provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step=step
    )
    assert record.status == AgentTaskStatus.SUCCEEDED

    # Reset the same key while the commit (or the append after it) is still
    # stalled: a new session identity with zeroed totals. A reset whose
    # writes queue behind the stalled commit finishes once the store
    # resumes, still ahead of the detached roll-up.
    before = await storage.get_session(KEY)
    assert before is not None
    resetting = asyncio.ensure_future(manager.apply_intent(KEY, SessionIntent.RESET_SAME_KEY))
    if step == "touch":
        # The row is committed and only the append after it hangs, so the
        # reset completes while the store is still stalled.
        reset, rotated = await asyncio.wait_for(asyncio.shield(resetting), 5)
        assert await _totals(storage) == (0, 0)
    else:
        for _ in range(50):
            await asyncio.sleep(0)

    # The store resumes and finishes the old turn's write and roll-up.
    await store.let_go()
    reset, rotated = await asyncio.wait_for(resetting, 5)
    assert rotated and reset.session_id != before.session_id

    assert store.error is None
    assert await _totals(storage) == (0, 0)


# ---------------------------------------------------------------------------
# The session was reset while the kept reply's write was still stalled
# ---------------------------------------------------------------------------


async def _reset(gateway: _Gateway, manager: SessionManager, *, destructive: bool) -> None:
    """Start the conversation over under the same key, the way ``sessions.reset``
    does: under the session's write lock, by either of its two rotations."""
    from agentos.session.models import SessionIntent

    async with gateway.runtime._get_session_lock_for_turn(KEY):
        if destructive:
            await manager.apply_intent(KEY, SessionIntent.RESET_SAME_KEY)
        else:
            await manager.rotate_session_id_archive_only(KEY)


@pytest.mark.parametrize("destructive", [True, False], ids=["delete", "archive-only"])
@pytest.mark.parametrize("step", ["commit", "touch"])
async def test_a_kept_reply_settled_after_a_reset_is_not_counted_in_the_new_session(
    storage: SessionStorage,
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    destructive: bool,
) -> None:
    gateway, store, provider, record = await _stopped_first_turn(
        storage, manager, tmp_path, monkeypatch, step=step
    )
    assert record.status == AgentTaskStatus.SUCCEEDED
    stopped_in = await storage.get_session(KEY)
    assert stopped_in is not None

    # The conversation is started over while the store still sits on the write.
    # The reset queues behind the append the stop left running and goes through
    # once the store is back. A rollup that waits for the commit runs after
    # it; one whose row was already committed ("touch") was queued before it.
    reset = asyncio.ensure_future(_reset(gateway, manager, destructive=destructive))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not reset.done()
    await store.let_go()
    await asyncio.wait_for(reset, 5)
    assert store.error is None
    fresh = await storage.get_session(KEY)
    assert fresh is not None and fresh.session_id != stopped_in.session_id

    # The old turn's tokens are the old conversation's, not the new one's.
    assert await _totals(storage) == (0, 0)
    assert (fresh.total_tokens or 0, fresh.total_cost_usd or 0.0) == (0, 0.0)
    # And the new conversation holds nothing of the old turn.
    assert await manager.get_transcript(KEY) == []

    # The new conversation counts its own turns from zero.
    second = await gateway.finish(await gateway.send("And now?"))
    assert second.status == AgentTaskStatus.SUCCEEDED
    request = provider.calls[-1].messages
    assert _user_texts(request) == ["And now?"]
    assert _texts(request, "assistant") == []
    assert await _totals(storage) == (50, 7)


# ---------------------------------------------------------------------------
# ReplyPersistence on its own: the verdict at the end of the wait
# ---------------------------------------------------------------------------


async def _cancelled_mid_write(persistence: Any, write: Any) -> None:
    """Start the reply write, then cancel the turn while it runs."""
    entered = asyncio.Event()

    async def factory() -> bool:
        entered.set()
        return bool(await write())

    turn = asyncio.ensure_future(persistence.write(factory))
    await asyncio.wait_for(entered.wait(), 5)
    await asyncio.sleep(0)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn


async def test_a_commit_that_fails_after_the_stop_kept_the_reply_is_not_confirmed() -> None:
    from agentos.engine.turn_runner.turn_finalizer_stage import (
        ReplyPersistence,
        settle_detached_writes,
    )

    persistence = ReplyPersistence(message_id="m1")
    token, release = persistence.token, asyncio.Event()

    async def write() -> bool:
        assert token.enter() and token.seal()
        try:
            await release.wait()
            raise OSError("disk I/O error")
        finally:
            token.leave(committed=False)

    await _cancelled_mid_write(persistence, write)

    # The commit had begun when the wait ended: the turn goes by "stored".
    assert persistence.stored is True and persistence.close() is False

    release.set()
    # What is detached from the turn waits for the commit, and sees it fail.
    assert await persistence.confirmed() is False
    await settle_detached_writes()


async def test_a_write_given_up_before_the_store_saw_it_is_cancelled_and_lost() -> None:
    from agentos.engine.turn_runner.turn_finalizer_stage import ReplyPersistence

    persistence = ReplyPersistence(message_id="m1")
    cancelled = asyncio.Event()

    async def write() -> bool:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    await _cancelled_mid_write(persistence, write)
    await asyncio.wait_for(cancelled.wait(), 5)

    assert persistence.stored is False
    assert persistence.token.revoked is True
    assert persistence.close() is True
    # Nothing starts under a revoked token, whoever asks again.
    assert await persistence.write(write) is False
