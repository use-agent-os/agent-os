"""``output_schema`` on a spawned child: validation, one retry, exposed fields."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway import subagent_announce as announce
from agentos.gateway.task_runtime import SubagentCompletionEvent
from agentos.session.models import AgentTaskStatus
from agentos.tools import output_schema as os_

PARENT = "agent:main:webchat:parent"
CHILD = "agent:worker:subagent:c1"
SCHEMA = {
    "type": "object",
    "properties": {"n": {"type": "integer"}},
    "required": ["n"],
}


class _Mgr:
    def __init__(self, *, answers: list[str], schema: dict | None = SCHEMA) -> None:
        origin: dict[str, Any] = {"kind": "subagent", "parent_task_id": "pt"}
        if schema is not None:
            origin[os_.ORIGIN_KEY] = schema
        self.row = SimpleNamespace(
            session_key=CHILD,
            spawned_by=PARENT,
            agent_id="worker",
            status="running",
            spawn_depth=1,
            origin=origin,
        )
        self.rows: list[Any] = [SimpleNamespace(role="user", content="task")] + [
            SimpleNamespace(role="assistant", content=a) for a in answers
        ]
        self.parent_messages: list[dict] = []

    async def get_session(self, key: str):
        if key == CHILD:
            return self.row
        return SimpleNamespace(session_key=key, last_channel=None, last_to=None)

    async def read_recent_transcript(self, key: str, limit: int):
        return list(self.rows)[-limit:] if key == CHILD else []

    async def append_message(self, key: str, *, role: str, content: str, provenance=None):
        if key == CHILD:
            self.rows.append(SimpleNamespace(role=role, content=content))
            return SimpleNamespace(message_id="m-retry")
        if key == PARENT:
            self.parent_messages.append(json.loads(content))

    async def finish(self, key: str, *, status):
        self.row.status = "done"

    async def list_sessions(self, **kwargs):
        return [self.row]


class _Runtime:
    def __init__(self) -> None:
        self.enqueued: list[tuple[Any, str, dict]] = []

    async def enqueue(self, envelope, message, **kwargs):
        self.enqueued.append((envelope, message, kwargs))
        return SimpleNamespace(task_id="retry-task")


def _event(status: AgentTaskStatus = AgentTaskStatus.SUCCEEDED) -> SubagentCompletionEvent:
    return SubagentCompletionEvent(
        parent_session_key=PARENT,
        child_session_key=CHILD,
        task_id="t1",
        status=status,
        terminal_reason="done",
        agent_id="worker",
        parent_task_id="pt",
    )


@pytest.fixture(autouse=True)
def _clean():
    announce._schema_retried.discard(CHILD)
    announce._tracker.evict(PARENT)
    announce.set_background_completion_manager(None)
    yield
    announce._schema_retried.discard(CHILD)
    announce._tracker.evict(PARENT)


@pytest.mark.asyncio
async def test_valid_result_is_announced_with_structured_fields() -> None:
    mgr = _Mgr(answers=['Done.\n```json\n{"n": 4}\n```'])
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    assert runtime.enqueued == []
    (payload,) = mgr.parent_messages
    assert payload["schema_valid"] is True
    assert payload["structured_result"] == {"n": 4}
    assert "schema_errors" not in payload
    assert payload["result"]["text"].startswith("Done.")


@pytest.mark.asyncio
async def test_invalid_result_queues_one_correction_turn_and_holds_the_announce() -> None:
    mgr = _Mgr(answers=['{"n": "four"}'])
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)

    assert mgr.parent_messages == []  # nothing announced yet
    assert mgr.row.status == "running"  # not marked finished
    ((envelope, message, kwargs),) = runtime.enqueued
    assert message.startswith(os_.RETRY_MARKER) and "/n:" in message
    assert kwargs["run_kind"] == "subagent" and kwargs["update_envelope_cache"] is False
    # the request is written to the child transcript and not written twice
    assert kwargs["persisted_user_message_id"] == "m-retry"
    assert mgr.rows[-1].role == "user" and mgr.rows[-1].content == message
    assert envelope.session_key == CHILD
    assert envelope.metadata["parent_session_key"] == PARENT
    assert envelope.metadata["parent_task_id"] == "pt"
    # the correction reply gets no tools
    assert envelope.metadata["caller_authority"]["allowed_tools"] == []


@pytest.mark.asyncio
async def test_corrected_answer_after_retry_is_valid() -> None:
    mgr = _Mgr(answers=['{"n": "four"}'])
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    mgr.rows += [SimpleNamespace(role="assistant", content='{"n": 4}')]
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    assert len(runtime.enqueued) == 1
    (payload,) = mgr.parent_messages
    assert payload["schema_valid"] is True and payload["structured_result"] == {"n": 4}


@pytest.mark.asyncio
async def test_still_invalid_after_retry_delivers_raw_text_with_errors() -> None:
    mgr = _Mgr(answers=['{"n": "four"}'])
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    mgr.rows += [SimpleNamespace(role="assistant", content="still not json")]
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    assert len(runtime.enqueued) == 1  # never a second retry
    (payload,) = mgr.parent_messages
    assert payload["schema_valid"] is False
    assert payload["structured_result"] is None
    assert payload["schema_errors"] == ["no JSON value found in the final message"]
    assert payload["result"]["text"] == "still not json"


@pytest.mark.asyncio
async def test_retry_already_in_transcript_survives_a_restart() -> None:
    mgr = _Mgr(answers=["nope"])
    mgr.rows.insert(1, SimpleNamespace(role="user", content=os_.retry_message(["x"])))
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    assert runtime.enqueued == []
    assert mgr.parent_messages[0]["schema_valid"] is False


@pytest.mark.asyncio
async def test_failed_child_reports_schema_invalid_without_retry() -> None:
    mgr = _Mgr(answers=['{"n": 1}'])
    runtime = _Runtime()
    await announce.announce_subagent_completion(
        _event(AgentTaskStatus.FAILED), session_manager=mgr, task_runtime=runtime
    )
    assert runtime.enqueued == []
    (payload,) = mgr.parent_messages
    assert payload["schema_valid"] is False
    assert "failed" in payload["schema_errors"][0]


@pytest.mark.asyncio
async def test_no_runtime_means_no_retry() -> None:
    mgr = _Mgr(answers=["nope"])
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=None)
    assert mgr.parent_messages[0]["schema_valid"] is False


@pytest.mark.asyncio
async def test_children_without_a_schema_are_untouched() -> None:
    mgr = _Mgr(answers=["plain text"], schema=None)
    runtime = _Runtime()
    await announce.announce_subagent_completion(_event(), session_manager=mgr, task_runtime=runtime)
    (payload,) = mgr.parent_messages
    assert "schema_valid" not in payload and runtime.enqueued == []


@pytest.mark.asyncio
async def test_structured_output_fields_for_listing_and_history() -> None:
    mgr = _Mgr(answers=['{"n": 2}'])
    assert await announce.structured_output_fields(mgr.row, session_manager=mgr) == {}  # running
    mgr.row.status = "done"
    fields = await announce.structured_output_fields(mgr.row, session_manager=mgr)
    assert fields == {"schema_valid": True, "structured_result": {"n": 2}}
    mgr.row.status = "failed"
    failed = await announce.structured_output_fields(mgr.row, session_manager=mgr)
    assert failed["schema_valid"] is False


def test_wake_message_shows_validated_json_and_errors() -> None:
    ok = {
        "child_session_key": "c-ok",
        "status": "succeeded",
        "result": {"text": 'prose {"n": 1}'},
        "schema_valid": True,
        "structured_result": {"n": 1},
    }
    bad = {
        "child_session_key": "c-bad",
        "status": "succeeded",
        "result": {"text": "raw words"},
        "schema_valid": False,
        "structured_result": None,
        "schema_errors": ["/n: bad"],
    }
    message = announce._format_parent_wake_message("pt", [ok, bad])
    assert "schema_valid=true" in message and '{"n": 1}' in message
    assert "prose" not in message
    assert "schema_valid=false" in message and "schema_errors=/n: bad" in message
    assert "raw words" in message
