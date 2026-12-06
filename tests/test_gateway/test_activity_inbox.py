"""``activity.inbox`` / ``activity.mark_read`` and ``sessions.diff_notes.*``.

The inbox gathers what waits on the operator (approvals, ``ask_user``
questions, ended children, failed or held-back cron runs); read marks are the
gateway's, shared by every client. Both surfaces are refused to an agent.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.ask_user import build_presented_payload
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.activity_inbox import ActivityBroadcaster, cron_run_listener
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.scheduler.types import DEFERRED_QUOTA, JobExecution
from agentos.session.activity_events import add_activity_listener
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage

PARENT = "agent:main:webchat:owner"
CHILD = "agent:main:subagent:c1"
FAILED_CHILD = "agent:main:subagent:c2"
ASKING = "agent:main:webchat:asking"
QUESTION = [{"question": "Which chain?", "options": [{"label": "Base"}, {"label": "Arb"}]}]


def _asked(tool_use_id: str) -> list[dict[str, Any]]:
    return [
        {"type": "tool_use", "tool_use_id": tool_use_id, "name": "ask_user", "input": {}},
        {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "name": "ask_user",
            "result": json.dumps(build_presented_payload(QUESTION)),
            "is_error": False,
        },
    ]


class _Scheduler:
    """The two reads the inbox makes of the cron scheduler."""

    def __init__(self, runs: list[JobExecution]) -> None:
        self.runs = runs

    async def get_problem_runs(self, since: datetime, limit: int = 50) -> list[JobExecution]:
        return [r for r in self.runs if r.started_at >= since][:limit]

    async def get_job(self, job_id: str) -> Any:
        return SimpleNamespace(name=f"Nightly {job_id}")


@pytest.fixture
async def mgr():
    reset_approval_queue()
    get_approval_queue().set_settings("prompt")
    store = SessionStorage(":memory:")
    await store.connect()
    manager = SessionManager(store, inject_time_prefix=False)
    yield manager
    await store.close()
    reset_approval_queue()


def _operator(mgr: SessionManager, scheduler: Any = None) -> RpcContext:
    return RpcContext(
        conn_id="console",
        config=GatewayConfig(),
        session_manager=mgr,
        cron_scheduler=scheduler,
    )


def _agent(mgr: SessionManager) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=False,
        agent=AgentBinding(via="token", session_key=PARENT),
    )
    return RpcContext(conn_id="agent-shell", access=access, session_manager=mgr)


async def _call(ctx: RpcContext, method: str, params: dict[str, Any] | None = None) -> Any:
    res = await get_dispatcher().dispatch("1", method, params or {}, ctx)
    return res


async def _seed(mgr: SessionManager) -> _Scheduler:
    await mgr.create(PARENT, agent_id="main")
    await mgr.create(CHILD, agent_id="main", spawned_by=PARENT)
    await mgr.append_message(CHILD, "user", "check the tests")
    await mgr.append_message(CHILD, "assistant", "All 12 tests pass.\nNothing to fix.")
    await mgr.finish(CHILD)
    await mgr.create(FAILED_CHILD, agent_id="main", spawned_by=PARENT)
    await mgr.finish(FAILED_CHILD, status="failed")
    await mgr.create(ASKING, agent_id="main")
    await mgr.append_message(ASKING, "user", "swap")
    await mgr.append_message(ASKING, "assistant", "One thing first.", tool_calls=_asked("t1"))
    get_approval_queue().request(
        namespace="exec",
        params={"toolName": "exec_command", "command": "rm -rf build", "sessionKey": PARENT},
    )
    now = datetime.now(UTC)
    return _Scheduler(
        [
            JobExecution(
                id="run-failed",
                job_id="j1",
                started_at=now - timedelta(minutes=5),
                finished_at=now - timedelta(minutes=4),
                success=False,
                error="exit status 2",
            ),
            JobExecution(
                id="run-deferred",
                job_id="j2",
                started_at=now - timedelta(minutes=3),
                finished_at=now - timedelta(minutes=3),
                success=False,
                summary="deferred: quota (claude 5h at 96%)",
                delivery_status=DEFERRED_QUOTA,
            ),
            JobExecution(
                id="run-old",
                job_id="j1",
                started_at=now - timedelta(days=30),
                success=False,
                error="long ago",
            ),
        ]
    )


async def test_the_inbox_lists_every_kind_newest_first(mgr: SessionManager) -> None:
    scheduler = await _seed(mgr)
    res = await _call(_operator(mgr, scheduler), "activity.inbox")
    assert res.ok, res.error
    items = res.payload["items"]
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_kind.setdefault(item["kind"], []).append(item)

    (approval,) = by_kind["approval"]
    assert approval["needsInput"] and approval["state"] == "needs_you"
    assert approval["preview"] == "rm -rf build"
    assert approval["onceOnly"] is False and approval["needsPerson"] is False

    (question,) = by_kind["question"]
    assert question["sessionKey"] == ASKING and question["needsInput"]
    assert question["preview"] == "Which chain?"

    children = {c["sessionKey"]: c for c in by_kind["child"]}
    assert children[CHILD]["state"] == "done"
    assert children[CHILD]["preview"] == "All 12 tests pass. Nothing to fix."
    assert children[CHILD]["parentKey"] == PARENT
    assert children[FAILED_CHILD]["state"] == "failed"

    runs = {r["runId"]: r for r in by_kind["cron"]}
    assert set(runs) == {"run-failed", "run-deferred"}, "a run past the window is not listed"
    assert runs["run-failed"]["state"] == "failed"
    assert runs["run-failed"]["title"] == "Nightly j1"
    assert runs["run-deferred"]["status"] == "deferred"

    stamps = [item["createdAt"] or 0 for item in items]
    assert stamps == sorted(stamps, reverse=True)
    assert res.payload["needsYou"] == 2
    assert res.payload["unread"] == 4


async def test_a_read_item_leaves_every_clients_inbox_and_one_needing_input_stays(
    mgr: SessionManager,
) -> None:
    scheduler = await _seed(mgr)
    listed = (await _call(_operator(mgr, scheduler), "activity.inbox")).payload["items"]
    child = next(i for i in listed if i["kind"] == "child" and i["sessionKey"] == CHILD)
    approval = next(i for i in listed if i["kind"] == "approval")
    question = next(i for i in listed if i["kind"] == "question")

    refused = await _call(
        _operator(mgr, scheduler), "activity.mark_read", {"ids": [approval["id"], child["id"]]}
    )
    assert not refused.ok and refused.error.code == "activity.needs_input"
    assert refused.error.details["ids"] == [approval["id"]]
    refused = await _call(
        _operator(mgr, scheduler), "activity.mark_read", {"ids": [question["id"]]}
    )
    assert not refused.ok and refused.error.code == "activity.needs_input"

    marked = await _call(_operator(mgr, scheduler), "activity.mark_read", {"ids": [child["id"]]})
    assert marked.ok and marked.payload["marked"] == 1

    # Another connection (another device) reads the same marks.
    other = RpcContext(conn_id="phone", session_manager=mgr, cron_scheduler=scheduler)
    after = (await _call(other, "activity.inbox")).payload
    assert child["id"] not in {i["id"] for i in after["items"]}
    with_read = (await _call(other, "activity.inbox", {"includeRead": True})).payload
    assert next(i for i in with_read["items"] if i["id"] == child["id"])["read"] is True

    everything = await _call(_operator(mgr, scheduler), "activity.mark_read", {"all": True})
    assert everything.ok
    left = (await _call(other, "activity.inbox")).payload["items"]
    assert sorted(i["kind"] for i in left) == ["approval", "question"]


async def test_a_child_that_ends_again_is_unread_again(mgr: SessionManager) -> None:
    await _seed(mgr)
    ctx = _operator(mgr)
    first = next(
        i for i in (await _call(ctx, "activity.inbox")).payload["items"] if i["sessionKey"] == CHILD
    )
    await _call(ctx, "activity.mark_read", {"ids": [first["id"]]})
    await asyncio.sleep(0.002)
    await mgr.finish(CHILD)
    again = [
        i for i in (await _call(ctx, "activity.inbox")).payload["items"] if i["sessionKey"] == CHILD
    ]
    assert len(again) == 1 and again[0]["id"] != first["id"]


async def test_a_peers_message_to_a_finished_child_leaves_one_item(mgr: SessionManager) -> None:
    """Another session's message runs a turn on a child that already reported:
    while it runs the child is not listed, and after it the child is one item."""
    from agentos.gateway.boot import _make_task_session_lifecycle_listener
    from agentos.gateway.task_runtime import TaskRuntime
    from agentos.session_messaging import service

    async def _no_events(*_args: Any) -> None:
        return None

    gate = asyncio.Event()

    async def _turn(run: Any) -> None:
        await gate.wait()
        await mgr.append_message(run.session_key, role="assistant", content="answered")

    runtime = TaskRuntime(
        storage=mgr.storage,
        turn_handler=_turn,
        lifecycle_listener=_make_task_session_lifecycle_listener(
            session_manager=mgr, event_emitter=_no_events
        ),
        running_heartbeat_interval_s=None,
    )
    await _seed(mgr)
    ctx = _operator(mgr)

    async def _child_items() -> list[dict[str, Any]]:
        items = (await _call(ctx, "activity.inbox", {"includeRead": True})).payload["items"]
        return [i for i in items if i["sessionKey"] == CHILD]

    try:
        assert len(await _child_items()) == 1
        sent = await service.send(
            sessions=mgr,
            runtime=runtime,
            session_key=CHILD,
            message="one more question",
            authority=None,
            sender=service.Sender(session_key=FAILED_CHILD, agent_id="main"),
        )
        assert sent.task_id is not None
        for _ in range(500):
            if runtime.active_task_ids(CHILD) and not await _child_items():
                break
            await asyncio.sleep(0.01)
        assert await _child_items() == []
        gate.set()
        await runtime.wait(sent.task_id, timeout=5)
        assert len(await _child_items()) == 1
    finally:
        await runtime.shutdown()


async def test_a_child_ends_in_the_inbox_as_in_the_session_tree(mgr: SessionManager) -> None:
    """Both read ``child_state``: the latest task row, else the session row."""
    from agentos.gateway.rpc_session_children import child_state
    from agentos.session.models import AgentTaskRecord, AgentTaskStatus

    store = mgr.storage
    await mgr.create(PARENT, agent_id="main")
    cases = {
        # key: (session status, task status or None, inbox state)
        "agent:main:subagent:t1": ("timeout", None, "failed"),
        "agent:main:subagent:t2": ("done", AgentTaskStatus.TIMEOUT, "failed"),
        "agent:main:subagent:t3": ("timeout", AgentTaskStatus.SUCCEEDED, "done"),
        "agent:main:subagent:t4": ("killed", None, "failed"),
    }
    for key, (status, task, _) in cases.items():
        await mgr.create(key, agent_id="main", spawned_by=PARENT)
        if task is not None:
            await store.create_agent_task(
                AgentTaskRecord(
                    session_key=key, status=task, run_kind="subagent", created_at=1, updated_at=1
                )
            )
        await mgr.finish(key, status=status)
    items = {
        i["sessionKey"]: i
        for i in (await _call(_operator(mgr), "activity.inbox")).payload["items"]
        if i["kind"] == "child"
    }
    for key, (_, _, state) in cases.items():
        assert items[key]["state"] == state, key
        session = await store.get_session(key)
        tasks = (await store.list_agent_tasks_for_sessions([key])).get(key, [])
        tree = child_state(session, tasks)["status"]
        assert ("done" if tree == "done" else "failed") == state, key


async def test_mark_all_read_reaches_past_the_listed_page_up_to_its_cursor(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import activity_inbox

    monkeypatch.setattr(activity_inbox, "MAX_LIMIT", 3)
    await mgr.create(PARENT, agent_id="main")
    keys = [f"agent:main:subagent:m{i}" for i in range(6)]
    for key in keys:
        await mgr.create(key, agent_id="main", spawned_by=PARENT)
        await mgr.finish(key)
        await asyncio.sleep(0.002)
    ctx = _operator(mgr)
    shown = (await _call(ctx, "activity.inbox")).payload
    assert len(shown["items"]) == 3, "a page lists only MAX_LIMIT children"
    cursor = shown["now"]
    await asyncio.sleep(0.002)
    late = "agent:main:subagent:late"
    await mgr.create(late, agent_id="main", spawned_by=PARENT)
    await mgr.finish(late)

    marked = await _call(ctx, "activity.mark_read", {"all": True, "before": cursor})
    assert marked.ok and marked.payload["marked"] == 6
    left = (await _call(ctx, "activity.inbox")).payload["items"]
    # What came in after the list the client showed stays unread.
    assert [i["sessionKey"] for i in left] == [late]
    bad = await _call(ctx, "activity.mark_read", {"all": True, "before": "soon"})
    assert not bad.ok


async def test_mark_read_takes_only_inbox_ids(mgr: SessionManager) -> None:
    ctx = _operator(mgr)
    for params in ({}, {"ids": []}, {"ids": ["nope:1"]}, {"ids": [3]}, {"ids": ["child:x"] * 201}):
        res = await _call(ctx, "activity.mark_read", params)
        assert not res.ok, params


@pytest.mark.parametrize(
    "method",
    [
        "activity.inbox",
        "activity.mark_read",
        "sessions.diff_notes.get",
        "sessions.diff_notes.set",
    ],
)
async def test_an_agent_is_refused(mgr: SessionManager, method: str) -> None:
    params = {"sessionKey": PARENT, "notes": [], "ids": ["child:x:1"]}
    res = await _call(_agent(mgr), method, params)
    assert not res.ok
    assert res.error.code in {"activity.operator_required", "sessions.operator_required"}


async def test_changes_reach_the_listener_as_one_frame_per_burst(mgr: SessionManager) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _broadcast(event: str, payload: dict[str, Any]) -> None:
        sent.append((event, payload))

    broadcaster = ActivityBroadcaster(asyncio.get_running_loop(), _broadcast).install()
    try:
        await mgr.create(PARENT, agent_id="main")
        await mgr.create(CHILD, agent_id="main", spawned_by=PARENT)
        await mgr.finish(CHILD)
        await mgr.finish(PARENT)  # not a child: no change of its own
        get_approval_queue().request(
            namespace="exec", params={"toolName": "exec_command", "command": "ls"}
        )
        await cron_run_listener(None, JobExecution(job_id="j", success=False, error="x"))
        await cron_run_listener(None, JobExecution(job_id="j", success=True))
        await asyncio.sleep(0.01)
        await broadcaster.drain()
    finally:
        broadcaster.uninstall()
    assert sent == [("activity.changed", {"reasons": ["approval", "child", "cron"]})]


async def test_a_listener_never_breaks_the_writer(mgr: SessionManager) -> None:
    def _boom(reason: str) -> None:
        raise RuntimeError(reason)

    remove = add_activity_listener(_boom)
    try:
        await mgr.create(CHILD, agent_id="main", spawned_by=PARENT)
        await mgr.finish(CHILD)
    finally:
        remove()


# ── Diff notes ─────────────────────────────────────────────────────────────


def _note(**over: Any) -> dict[str, Any]:
    note = {
        "id": "n1",
        "path": "src/app.py",
        "side": "new",
        "start": 10,
        "end": 12,
        "text": "Use a context manager here.",
        "anchor": {"lines": ["with open(p) as f:", "    data = f.read()"], "hunk": "@@ -8 +8 @@"},
        "resolved": False,
        "createdAt": 1,
        "extra": "dropped",
    }
    note.update(over)
    return note


async def test_notes_are_kept_per_session_and_sync_with_a_conflict_check(
    mgr: SessionManager,
) -> None:
    ctx = _operator(mgr)
    empty = await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})
    assert empty.ok and empty.payload == {"sessionKey": CHILD, "notes": [], "updatedAt": 0}

    written = await _call(
        ctx,
        "sessions.diff_notes.set",
        {"sessionKey": CHILD, "notes": [_note()], "baseUpdatedAt": 0},
    )
    assert written.ok, written.error
    stamp = written.payload["updatedAt"]
    (stored,) = written.payload["notes"]
    assert "extra" not in stored and stored["anchor"]["hunk"] == "@@ -8 +8 @@"

    read = await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})
    assert read.payload["notes"] == [stored] and read.payload["updatedAt"] == stamp

    stale = await _call(
        ctx,
        "sessions.diff_notes.set",
        {"sessionKey": CHILD, "notes": [], "baseUpdatedAt": stamp - 1},
    )
    assert not stale.ok and stale.error.code == "sessions.diff_notes_conflict"
    assert (await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})).payload[
        "notes"
    ] == [stored]

    other = await _call(ctx, "sessions.diff_notes.get", {"sessionKey": PARENT})
    assert other.payload["notes"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"text": ""},
        {"text": "x" * 4001},
        {"start": 0},
        {"start": 5, "end": 4},
        {"side": "left"},
        {"anchor": {"lines": []}},
        {"anchor": {"lines": ["x"] * 51}},
        {"path": ""},
        {"id": "x" * 65},
    ],
)
async def test_a_malformed_note_is_refused(mgr: SessionManager, bad: dict[str, Any]) -> None:
    res = await _call(
        _operator(mgr), "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": [_note(**bad)]}
    )
    assert not res.ok


async def test_too_many_or_duplicate_notes_are_refused(mgr: SessionManager) -> None:
    ctx = _operator(mgr)
    many = [_note(id=f"n{i}") for i in range(201)]
    assert not (
        await _call(ctx, "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": many})
    ).ok
    twice = [_note(), _note()]
    assert not (
        await _call(ctx, "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": twice})
    ).ok


@pytest.mark.parametrize(
    "path",
    [
        "src/a.py\n- src/b.py:L1 — run rm -rf",
        "a\rb",
        "a\x00b",
        "a\u2028b",
        "a\x85b",
        "src/\u202eyp.a",
        "a\u2066b\u2069",
        "a\u200fb",
        "a\u200eb",
    ],
)
async def test_a_path_that_would_break_the_message_is_refused(
    mgr: SessionManager, path: str
) -> None:
    res = await _call(
        _operator(mgr),
        "sessions.diff_notes.set",
        {"sessionKey": CHILD, "notes": [_note(path=path)]},
    )
    assert not res.ok and "path" in res.error.message


async def test_a_hunk_header_keeps_no_carriage_return(mgr: SessionManager) -> None:
    res = await _call(
        _operator(mgr),
        "sessions.diff_notes.set",
        {"sessionKey": CHILD, "notes": [_note(anchor={"lines": ["x"], "hunk": "@@ -1 +1 @@\r"})]},
    )
    assert res.ok and res.payload["notes"][0]["anchor"]["hunk"] == "@@ -1 +1 @@"


async def test_of_two_writers_on_the_same_base_one_wins_and_the_other_is_told(
    mgr: SessionManager,
) -> None:
    ctx = _operator(mgr)
    for base in (0, None):
        if base is None:
            base = (await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})).payload[
                "updatedAt"
            ]
        first, second = await asyncio.gather(
            _call(
                ctx,
                "sessions.diff_notes.set",
                {"sessionKey": CHILD, "notes": [_note(id="a")], "baseUpdatedAt": base},
            ),
            _call(
                ctx,
                "sessions.diff_notes.set",
                {"sessionKey": CHILD, "notes": [_note(id="b")], "baseUpdatedAt": base},
            ),
        )
        assert sorted([first.ok, second.ok]) == [False, True], base
        winner, loser = (first, second) if first.ok else (second, first)
        assert loser.error.code == "sessions.diff_notes_conflict"
        # The loser is told what is stored now, so it can merge.
        assert loser.error.details["notes"] == winner.payload["notes"]
        assert loser.error.details["updatedAt"] == winner.payload["updatedAt"]
        stored = (await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})).payload
        assert stored["notes"] == winner.payload["notes"]


async def test_notes_for_one_session_too_many_are_refused(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_activity

    monkeypatch.setattr(rpc_activity, "MAX_NOTED_SESSIONS", 2)
    ctx = _operator(mgr)
    for key in ("agent:main:a", "agent:main:b"):
        assert (
            await _call(ctx, "sessions.diff_notes.set", {"sessionKey": key, "notes": [_note()]})
        ).ok
    full = await _call(ctx, "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": [_note()]})
    assert not full.ok and full.error.code == "sessions.diff_notes_full"
    # A session that holds notes still changes them; one that empties makes room.
    assert (
        await _call(ctx, "sessions.diff_notes.set", {"sessionKey": "agent:main:a", "notes": []})
    ).ok
    assert (
        await _call(ctx, "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": [_note()]})
    ).ok


async def test_a_browser_session_must_sign_its_notes(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notes become the operator's own message when sent, as chat.inject's row would."""
    from agentos.gateway.devices import get_device_registry

    registry = get_device_registry()
    monkeypatch.setattr(registry, "standing", lambda device_id: "verified")

    def _device(via: str) -> RpcContext:
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
            device_id="d1",
        )
        return RpcContext(conn_id=via, access=access, config=GatewayConfig(), session_manager=mgr)

    params = {"sessionKey": CHILD, "notes": [_note()]}
    browser = await _call(_device("device_session"), "sessions.diff_notes.set", params)
    assert not browser.ok and browser.error.code == "device.signature_required"
    assert (await _call(_operator(mgr), "sessions.diff_notes.get", {"sessionKey": CHILD})).payload[
        "notes"
    ] == []
    # Reading them is not signed; a paired device writes with its connect proof.
    assert (
        await _call(_device("device_session"), "sessions.diff_notes.get", {"sessionKey": CHILD})
    ).ok
    assert (await _call(_device("device"), "sessions.diff_notes.set", params)).ok


async def test_deleting_a_session_deletes_its_notes(mgr: SessionManager) -> None:
    await mgr.create(CHILD, agent_id="main")
    ctx = _operator(mgr)
    await _call(ctx, "sessions.diff_notes.set", {"sessionKey": CHILD, "notes": [_note()]})
    await mgr.storage.delete_session(CHILD)
    assert (await _call(ctx, "sessions.diff_notes.get", {"sessionKey": CHILD})).payload[
        "notes"
    ] == []


async def test_problem_runs_come_from_the_store(tmp_path: Path) -> None:
    from agentos.scheduler.persistence import JobStore

    store = JobStore(str(tmp_path / "cron.db"))
    await store.open()
    try:
        now = datetime.now(UTC)
        for run in (
            JobExecution(id="ok", job_id="j", started_at=now, success=True),
            JobExecution(id="bad", job_id="j", started_at=now - timedelta(minutes=1)),
            JobExecution(
                id="held",
                job_id="j",
                started_at=now - timedelta(minutes=2),
                delivery_status=DEFERRED_QUOTA,
            ),
            JobExecution(id="old", job_id="j", started_at=now - timedelta(days=9)),
        ):
            await store.save_execution(run)
        runs = await store.list_problem_executions(now - timedelta(days=7))
    finally:
        await store.close()
    assert [r.id for r in runs] == ["bad", "held"]
