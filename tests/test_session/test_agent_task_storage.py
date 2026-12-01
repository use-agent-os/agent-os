from __future__ import annotations

import pytest

from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session.storage import SessionStorage


@pytest.mark.asyncio
async def test_agent_task_ledger_marks_active_tasks_abandoned_after_restart(tmp_path) -> None:
    db_path = tmp_path / "sessions.db"
    key = "agent:main:webchat:restart-ledger"

    storage = SessionStorage(str(db_path))
    await storage.connect()
    try:
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="queued-task",
                session_key=key,
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.QUEUED,
                created_at=100,
                updated_at=100,
            )
        )
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="running-task",
                session_key=key,
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.RUNNING,
                created_at=110,
                updated_at=120,
                started_at=120,
            )
        )
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="done-task",
                session_key=key,
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.SUCCEEDED,
                created_at=130,
                updated_at=140,
                started_at=135,
                finished_at=140,
            )
        )
    finally:
        await storage.close()

    restarted = SessionStorage(str(db_path))
    await restarted.connect()
    try:
        rows = await restarted.list_agent_tasks(session_key=key)
    finally:
        await restarted.close()

    by_id = {row.task_id: row for row in rows}
    assert by_id["queued-task"].status == AgentTaskStatus.ABANDONED
    assert by_id["queued-task"].terminal_reason == "process_restart"
    assert by_id["queued-task"].finished_at is not None
    assert by_id["running-task"].status == AgentTaskStatus.ABANDONED
    assert by_id["running-task"].terminal_reason == "process_restart"
    assert by_id["running-task"].finished_at is not None
    assert by_id["done-task"].status == AgentTaskStatus.SUCCEEDED
    assert by_id["done-task"].terminal_reason is None


@pytest.mark.asyncio
async def test_list_agent_tasks_for_sessions_groups_visible_session_tasks(tmp_path) -> None:
    storage = SessionStorage(str(tmp_path / "sessions.db"))
    await storage.connect()
    try:
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="one-old",
                session_key="agent:main:webchat:one",
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.SUCCEEDED,
                created_at=100,
                updated_at=100,
            )
        )
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="one-new",
                session_key="agent:main:webchat:one",
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.RUNNING,
                created_at=200,
                updated_at=200,
            )
        )
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="two-task",
                session_key="agent:main:webchat:two",
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.QUEUED,
                created_at=150,
                updated_at=150,
            )
        )
        await storage.create_agent_task(
            AgentTaskRecord(
                task_id="hidden-task",
                session_key="agent:main:webchat:hidden",
                source_kind="webui",
                queue_mode="followup",
                run_kind="web_turn",
                status=AgentTaskStatus.QUEUED,
                created_at=50,
                updated_at=50,
            )
        )

        grouped = await storage.list_agent_tasks_for_sessions(
            ["agent:main:webchat:one", "agent:main:webchat:two"],
            limit_per_session=1,
        )
    finally:
        await storage.close()

    assert set(grouped) == {"agent:main:webchat:one", "agent:main:webchat:two"}
    assert [row.task_id for row in grouped["agent:main:webchat:one"]] == ["one-new"]
    assert [row.task_id for row in grouped["agent:main:webchat:two"]] == ["two-task"]


def _child_task(task_id: str, session_key: str, *, run_kind: str = "subagent") -> AgentTaskRecord:
    return AgentTaskRecord(
        task_id=task_id,
        session_key=session_key,
        source_kind="system",
        queue_mode="followup",
        run_kind=run_kind,
        status=AgentTaskStatus.SUCCEEDED,
        created_at=100,
        updated_at=100,
        details={"metadata": {"parent_session_key": "agent:main:webchat:parent"}},
    )


@pytest.mark.asyncio
async def test_a_subagent_session_is_reported_to_its_parent_once_across_restarts(tmp_path) -> None:
    db_path = tmp_path / "sessions.db"
    child = "agent:main:subagent:reported-once"
    report = {"status": "cancelled", "terminal_reason": "cancelled"}

    storage = SessionStorage(str(db_path))
    await storage.connect()
    try:
        await storage.create_agent_task(_child_task("yield-turn", child))
        await storage.create_agent_task(_child_task("wake-turn", child))
        assert await storage.get_child_report(child) is None

        assert await storage.record_child_report(
            session_key=child, task_id="yield-turn", report=report, once_per_session=True
        )
        # The same run again, and a later turn of the same spawned run.
        for task_id in ("yield-turn", "wake-turn"):
            assert not await storage.record_child_report(
                session_key=child, task_id=task_id, report=report, once_per_session=True
            )
        row = await storage.get_agent_task("yield-turn")
        assert row is not None
        # The mark is added to the row's details, not written over them.
        assert row.details is not None
        assert row.details["metadata"] == {"parent_session_key": "agent:main:webchat:parent"}
    finally:
        await storage.close()

    reopened = SessionStorage(str(db_path))
    await reopened.connect()
    try:
        assert await reopened.get_child_report(child) == {**report, "task_id": "yield-turn"}
        assert not await reopened.record_child_report(
            session_key=child, task_id="wake-turn", report=report, once_per_session=True
        )
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_a_harness_session_reports_each_turn_once(tmp_path) -> None:
    child = "agent:main:acp:many-turns"
    report = {"status": "succeeded", "terminal_reason": "completed"}
    storage = SessionStorage(str(tmp_path / "sessions.db"))
    await storage.connect()
    try:
        await storage.create_agent_task(_child_task("turn-1", child, run_kind="acp"))
        await storage.create_agent_task(_child_task("turn-2", child, run_kind="acp"))
        for task_id in ("turn-1", "turn-2"):
            assert await storage.record_child_report(
                session_key=child, task_id=task_id, report=report, once_per_session=False
            )
            assert not await storage.record_child_report(
                session_key=child, task_id=task_id, report=report, once_per_session=False
            )
        # A run the ledger does not know has nothing to be marked on: never refused.
        assert await storage.record_child_report(
            session_key=child, task_id="no-such-run", report=report, once_per_session=False
        )
    finally:
        await storage.close()
