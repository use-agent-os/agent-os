"""A restart does not lose a message one session sent another.

A message still queued when the gateway stops is queued again on the next
boot, from the task ledger (text and envelope), and answered as if nothing
happened. One whose turn had started is not run twice: its sender is told how
it ended. The recovery of a person's interrupted turn stays clear of both.

The rig of ``test_turn_recovery``: a SQLite file, a real session manager and
task runtime with the gateway's own turn dispatch; only the turn runner is a
stub.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_turn_recovery as rig
from test_turn_recovery import _Env, _interrupted_session

from agentos.gateway.peer_replies import PeerReplies, build_peer_replies
from agentos.gateway.peer_requeue import REQUEUED_AS_KEY
from agentos.gateway.routing import build_web_route_envelope
from agentos.gateway.task_runtime import (
    DEFERRED_USER_TEXT_KEY,
    HARNESS_BINDING_KEY,
    PEER_MESSAGE_TEXT_KEY,
)
from agentos.session.models import AgentTaskRecord, AgentTaskStatus
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import service
from agentos.tools.authority import ToolAuthority

# The same environment: a database file that outlives a "process".
env = rig.env

ASKER = "agent:main:webchat:asker"
ASKED = "agent:main:webchat:asked"


def _peers(environment: _Env, **kwargs: Any) -> PeerReplies:
    assert environment.runtime is not None
    peers = build_peer_replies(
        storage=environment.storage,
        session_manager=environment.manager,
        task_runtime=environment.runtime,
        completion_manager=None,
        **kwargs,
    )
    environment.runtime.set_turn_end_listener(peers.on_turn_end)
    return peers


async def _until(done: Any, *, seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


async def _nothing_live(environment: _Env, session_key: str) -> None:
    """Until no turn is queued or running on *session_key*."""
    assert environment.runtime is not None
    for _ in range(500):
        rows = await environment.runtime.list(session_key=session_key)
        live = [
            row
            for row in rows
            if str(getattr(row.status, "value", row.status)) in ("queued", "running")
        ]
        if not live:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"turns still live on {session_key}")


async def _restart(environment: _Env) -> PeerReplies:
    """Stop the gateway under whatever runs, and start it again on the same database."""
    assert environment.runtime is not None and environment.storage is not None
    await environment.runtime.shutdown(cancel=True, timeout=1.0)
    await environment.storage.close()
    await environment.open()
    peers = _peers(environment)
    # A new process has its own outbox owner and takes back what the last one
    # held (``DurableOutbox.recover``). Here both "processes" share one owner.
    await environment.storage.release_turn_delivery_leases(
        peers.router.outbox.kind, "the-new-process", int(time.time() * 1000)
    )
    return peers


async def _ask(environment: _Env, peers: PeerReplies, text: str, **kwargs: Any) -> Any:
    assert environment.storage is not None
    kwargs.setdefault("expect_reply", True)
    return await service.send(
        sessions=environment.manager,
        runtime=environment.runtime,
        session_key=ASKED,
        message=text,
        authority=kwargs.pop("authority", None),
        sender=service.Sender(session_key=ASKER, agent_id="main"),
        wait_seconds=0.0,
        exchange=service.Exchange(replies=peers.router, counter=environment.storage),
        **kwargs,
    )


async def _busy(environment: _Env) -> None:
    """A turn of its own running on ASKED, until the gateway stops."""
    assert environment.runtime is not None and environment.runner is not None
    environment.runner.release = asyncio.Event()
    await environment.runtime.enqueue(build_web_route_envelope(session_key=ASKED), "busy")
    await _until(lambda: environment.runner.turns)


def _turns(environment: _Env, session_key: str) -> list[dict[str, Any]]:
    assert environment.runner is not None
    return [turn for turn in environment.runner.turns if turn["session_key"] == session_key]


def _kind(turn: dict[str, Any]) -> str | None:
    sent = peer_envelope.from_provenance(turn["provenance"])
    return sent.message_kind if sent is not None else None


async def _two_sessions(environment: _Env) -> None:
    assert environment.manager is not None
    for key in (ASKER, ASKED):
        await environment.manager.create(key)


# -- still queued ----------------------------------------------------------------


async def test_a_request_queued_at_shutdown_runs_after_the_restart_and_is_answered(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "what is the status?")
    assert sent.status == "pending"

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKER))
    await peers.router.drain()

    [asked] = _turns(env, ASKED)
    assert asked["message"] == "what is the status?" and _kind(asked) == peer_envelope.REQUEST
    [wake] = _turns(env, ASKER)
    assert _kind(wake) == peer_envelope.REPLY
    assert wake["message"] == "Picked it back up."
    assert env.storage is not None
    old = await env.storage.get_agent_task(sent.task_id)
    assert old.status == AgentTaskStatus.ABANDONED and old.details[REQUEUED_AS_KEY]


async def test_a_requeued_message_runs_with_the_ceiling_it_was_sent_under(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    ceiling = ToolAuthority(caller_kind="channel", restricted=True, allowed_tools={"read"})
    await _ask(env, peers, "tell them", expect_reply=False, authority=ceiling)

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKED))

    [turn] = _turns(env, ASKED)
    assert turn["allowed_tools"] is not None and turn["allowed_tools"] <= {"read"}


@pytest.mark.parametrize("skips", [True, False])
async def test_a_requeued_message_skips_memory_capture_when_it_did_before(
    env: _Env, skips: bool
) -> None:
    await _two_sessions(env)
    _peers(env)
    await _busy(env)
    notify = service.new_envelope(
        service.Sender(session_key=ASKER, agent_id="main"),
        target_session_key=ASKED,
        target_session_id=None,
        source_tool="sessions_send",
    )
    assert env.runtime is not None
    await env.runtime.enqueue(
        replace(
            build_web_route_envelope(session_key=ASKED), input_provenance=notify.to_provenance()
        ),
        "tell them",
        no_memory_capture=skips,
    )

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKED))

    [turn] = _turns(env, ASKED)
    assert (turn["message"], turn["no_memory_capture"]) == ("tell them", skips)


async def test_a_requeued_message_to_a_harness_keeps_who_sent_it(env: _Env) -> None:
    """The harness session's row may name another sender by the time the gateway is back."""
    binding = {
        "sender_agent": "coordinator",
        "attended": True,
        "requested_by": ["coordinator", "k"],
    }
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    assert env.runtime is not None
    sent = await service.queue_turn(
        env.runtime,
        ASKED,
        "carry on",
        envelope=service.new_envelope(
            service.Sender(session_key=ASKER, agent_id="main"),
            target_session_key=ASKED,
            target_session_id=None,
            source_tool="sessions_send",
        ),
        authority=ToolAuthority(caller_kind="channel", restricted=True),
        harness_binding=binding,
    )

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKED))

    assert env.storage is not None
    old = await env.storage.get_agent_task(sent.task_id)
    replacement = await env.storage.get_agent_task(old.details[REQUEUED_AS_KEY])
    assert replacement.details[HARNESS_BINDING_KEY] == binding


async def test_a_requeued_message_is_not_queued_again_on_a_later_boot(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    await _ask(env, peers, "tell them", expect_reply=False)

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKED))
    await _nothing_live(env, ASKED)
    peers = await _restart(env)
    await peers.recover()
    # Whatever the third process queued has run by now.
    await _nothing_live(env, ASKED)

    # One turn in the second process, none in the third (a fresh runner each time).
    assert _turns(env, ASKED) == []


async def test_a_request_whose_turn_had_started_is_not_run_again(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    assert env.runner is not None
    env.runner.release = asyncio.Event()
    sent = await _ask(env, peers, "start the long job")
    await _until(lambda: _turns(env, ASKED))

    peers = await _restart(env)
    await peers.recover()
    # The reply was staged when the shutdown ended the turn; the worker hands it over.
    peers.worker.start()
    try:
        await _until(lambda: _turns(env, ASKER))
    finally:
        await peers.worker.stop()

    assert _turns(env, ASKED) == []
    [wake] = _turns(env, ASKER)
    assert _kind(wake) == peer_envelope.REPLY
    assert "abandoned" in wake["message"]
    assert env.storage is not None
    old = await env.storage.get_agent_task(sent.task_id)
    assert REQUEUED_AS_KEY not in old.details


async def test_a_message_to_a_session_closed_meanwhile_is_not_queued_again(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    await _ask(env, peers, "what is the status?")
    assert env.manager is not None
    await env.manager.set_lifecycle(ASKED, "closed")

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKER))

    assert _turns(env, ASKED) == []
    assert _kind(_turns(env, ASKER)[0]) == peer_envelope.REPLY


class _Recovering:
    """A turn recovery that is still resuming a person's turn on one session."""

    def __init__(self, session_key: str) -> None:
        self.session_key = session_key
        self.settled = asyncio.Event()
        self.awaited = asyncio.Event()

    def is_recovering(self, session_key: str) -> bool:
        return session_key == self.session_key and not self.settled.is_set()

    async def wait_scanned(self) -> None:
        return None

    async def wait_settled(self, session_key: str) -> None:
        if session_key == self.session_key:
            self.awaited.set()
            await self.settled.wait()


async def test_a_queued_message_waits_for_the_resume_of_the_turn_it_was_behind(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    await _ask(env, peers, "what is the status?")

    assert env.runtime is not None and env.storage is not None
    await env.runtime.shutdown(cancel=True, timeout=1.0)
    await env.storage.close()
    await env.open()
    recovering = _Recovering(ASKED)
    peers = _peers(env, turn_recovery_ref=lambda: recovering)
    await peers.recover()
    # The message is now waiting for that resume, and for nothing else.
    await _until(recovering.awaited.is_set)
    await peers.router.drain()

    # Neither run ahead of the person's turn, nor answered as abandoned meanwhile.
    assert _turns(env, ASKED) == [] and _turns(env, ASKER) == []

    recovering.settled.set()
    await _until(lambda: _turns(env, ASKER))
    assert [turn["message"] for turn in _turns(env, ASKED)] == ["what is the status?"]
    assert _turns(env, ASKER)[0]["message"] == "Picked it back up."


# -- the recovery of a person's turn keeps clear ---------------------------------


def _request_provenance(text: str = "what is the status?") -> dict[str, Any]:
    return peer_envelope.PeerEnvelope(
        source_session_key=ASKER,
        target_session_key=rig.KEY,
        conversation_id="conv-1",
        idempotency_key=f"peer:t:{text}",
        message_kind=peer_envelope.REQUEST,
    ).to_provenance()


async def test_a_turn_another_session_started_is_not_resumed_as_the_persons(
    env: _Env,
) -> None:
    await _interrupted_session(
        env, tail="round_complete", details={"input_provenance": _request_provenance()}
    )

    recovery = env.recovery()
    await recovery.scan()
    await recovery.wait_idle(timeout=rig.RECOVERY_IDLE_TIMEOUT_S)

    assert recovery.snapshot()["found"] == 0
    assert env.runner is not None and env.runner.turns == []


async def _queued_behind(environment: _Env, *, details: dict[str, Any]) -> AgentTaskRecord:
    """A message from ASKER the restart found queued on the interrupted session."""
    assert environment.storage is not None
    now = int(time.time() * 1000)
    record = AgentTaskRecord(
        session_key=rig.KEY,
        source_kind="web",
        status=AgentTaskStatus.ABANDONED,
        terminal_reason="process_restart",
        created_at=now - 500,
        details={
            "source_name": "test",
            "metadata": {},
            "route": {"interaction_mode": "interactive"},
            "input_provenance": _request_provenance("and one more thing"),
            PEER_MESSAGE_TEXT_KEY: "and one more thing",
            **details,
        },
    )
    await environment.storage.create_agent_task(record)
    return record


async def test_a_message_queued_behind_an_interrupted_turn_does_not_hide_it(
    env: _Env,
) -> None:
    interrupted = await _interrupted_session(env, tail="round_complete")
    await _queued_behind(env, details={})

    recovery = env.recovery()
    await recovery.scan()
    await recovery.wait_idle(timeout=rig.RECOVERY_IDLE_TIMEOUT_S)

    assert (await rig._state(env, interrupted.task_id))["state"] == "resumed"


async def test_an_untaken_steer_from_a_session_is_not_written_as_the_persons_message(
    env: _Env,
) -> None:
    await _interrupted_session(env, tail="round_complete")
    await _queued_behind(
        env,
        details={"deferred_user_message": True, DEFERRED_USER_TEXT_KEY: "and one more thing"},
    )

    recovery = env.recovery()
    await recovery.scan()
    await recovery.wait_idle(timeout=rig.RECOVERY_IDLE_TIMEOUT_S)

    assert env.manager is not None
    rows = await env.manager.read_recent_transcript(rig.KEY, 50)
    unframed = [
        row
        for row in rows
        if row.get("role") == "user"
        and row.get("content") == "and one more thing"
        and not row.get("provenance_envelope")
    ]
    assert unframed == []


async def test_the_queue_survives_a_crash_too(tmp_path: Path) -> None:
    """No shutdown at all: the rows are swept on open, and the message still runs."""
    environment = _Env(tmp_path)
    await environment.open()
    try:
        await _two_sessions(environment)
        assert environment.storage is not None
        queued = AgentTaskRecord(
            session_key=ASKED,
            source_kind="web",
            status=AgentTaskStatus.QUEUED,
            details={
                "source_name": "test",
                "metadata": {},
                "route": {"interaction_mode": "interactive"},
                "input_provenance": peer_envelope.PeerEnvelope(
                    source_session_key=ASKER,
                    target_session_key=ASKED,
                    conversation_id="conv-2",
                    idempotency_key="peer:t:crash",
                    message_kind=peer_envelope.NOTIFY,
                ).to_provenance(),
                PEER_MESSAGE_TEXT_KEY: "the build is green",
            },
        )
        await environment.storage.create_agent_task(queued)
        await environment.storage.close()
        await environment.open()
        peers = _peers(environment)

        await peers.recover()
        await _until(lambda: _turns(environment, ASKED))

        [turn] = _turns(environment, ASKED)
        assert turn["message"] == "the build is green" and _kind(turn) == peer_envelope.NOTIFY
    finally:
        await environment.close()


# -- review round ----------------------------------------------------------------


async def _pass(peers: PeerReplies) -> None:
    """One pass of the reply worker, and what it started."""
    await peers.router.drain()
    await peers.worker.run_once()
    await peers.router.drain()


async def test_a_request_the_boot_could_not_queue_again_is_not_answered_meanwhile(
    env: _Env,
) -> None:
    """The gateway is stopping again while it queues the message: its sender is
    not told "abandoned" for a request the next boot still runs."""
    from agentos.gateway.task_runtime import TaskRuntimeNotAdmittingError

    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    await _ask(env, peers, "what is the status?")

    peers = await _restart(env)
    assert env.runtime is not None
    real = env.runtime.enqueue

    async def stopping(route: Any, message: str, *args: Any, **kwargs: Any) -> Any:
        if message == "what is the status?":
            raise TaskRuntimeNotAdmittingError()
        return await real(route, message, *args, **kwargs)

    env.runtime.enqueue = stopping  # type: ignore[method-assign]
    await peers.recover()
    await _pass(peers)
    assert _turns(env, ASKED) == [] and _turns(env, ASKER) == []

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKER))
    await _pass(peers)

    assert [turn["message"] for turn in _turns(env, ASKED)] == ["what is the status?"]
    assert [turn["message"] for turn in _turns(env, ASKER)] == ["Picked it back up."]


async def test_a_request_queued_again_but_not_marked_is_answered_once_by_its_turn(
    env: _Env,
) -> None:
    """The write that marks the old row fails after the message was queued
    again: the sender hears the replacement's answer, never "abandoned"."""
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    await _ask(env, peers, "what is the status?")

    peers = await _restart(env)
    assert env.storage is not None and env.runner is not None
    env.runner.release = asyncio.Event()
    real_update = env.storage.update_agent_task
    failed: list[str] = []

    async def update(task_id: str, **fields: Any) -> Any:
        if REQUEUED_AS_KEY in (fields.get("details") or {}) and not failed:
            failed.append(task_id)
            raise RuntimeError("the write failed")
        return await real_update(task_id, **fields)

    env.storage.update_agent_task = update  # type: ignore[method-assign]
    await peers.recover()
    await _until(lambda: _turns(env, ASKED))
    await _pass(peers)
    assert failed and _turns(env, ASKER) == []

    env.runner.release.set()
    await _until(lambda: _turns(env, ASKER))
    await _pass(peers)
    assert [turn["message"] for turn in _turns(env, ASKER)] == ["Picked it back up."]
    assert [turn["message"] for turn in _turns(env, ASKED)] == ["what is the status?"]


async def _not_requeued(environment: _Env, task_id: str) -> str:
    assert environment.storage is not None
    old = await environment.storage.get_agent_task(task_id)
    return str(old.details.get(REQUEUED_AS_KEY) or "")


async def test_a_request_nobody_can_take_the_answer_to_is_not_run(env: _Env) -> None:
    """Its asker could only take the answer inside a run that ended with the process."""
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await service.send(
        sessions=env.manager,
        runtime=env.runtime,
        session_key=ASKED,
        message="a subagent asks",
        authority=None,
        sender=service.Sender(
            session_key=ASKER, agent_id="main", task_id="t-sub", inline_only=True
        ),
        wait_seconds=0.0,
        expect_reply=True,
        exchange=service.Exchange(replies=peers.router, counter=env.storage),
    )

    peers = await _restart(env)
    await peers.recover()
    await _pass(peers)

    assert _turns(env, ASKED) == [] and _turns(env, ASKER) == []
    assert await _not_requeued(env, sent.task_id) == "not_requeued:requester_run_ended"


async def test_a_request_whose_asker_closed_meanwhile_is_not_run(env: _Env) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "ask, then leave")
    assert env.manager is not None
    await env.manager.set_lifecycle(ASKER, "closed")

    peers = await _restart(env)
    await peers.recover()
    await _pass(peers)

    assert _turns(env, ASKED) == [] and _turns(env, ASKER) == []
    assert await _not_requeued(env, sent.task_id) == "not_requeued:requester_closed"


async def _replaced_by_a_retry(environment: _Env, session_key: str) -> None:
    """What claiming a retry writes on the child it replaces, before its close."""
    from agentos.tools.builtin import spawn_retry

    await spawn_retry.write_attempt(
        environment.manager,
        session_key,
        {"id": "attempt-1", "number": 1, "superseded_by": "attempt-2"},
    )


async def test_a_message_to_an_attempt_a_retry_replaced_is_not_run_there_after_a_restart(
    env: _Env,
) -> None:
    """The restart came between the retry's spawn and the old attempt's close."""
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "what is the status?")
    await _replaced_by_a_retry(env, ASKED)

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKER))

    assert env.manager is not None and await env.manager.is_open(ASKED)
    assert _turns(env, ASKED) == []
    assert await _not_requeued(env, sent.task_id) == "not_requeued:target_superseded"
    # Its sender is told the message was abandoned.
    assert _kind(_turns(env, ASKER)[0]) == peer_envelope.REPLY


async def test_a_request_whose_asker_a_retry_replaced_is_not_run(env: _Env) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "ask, then get replaced")
    await _replaced_by_a_retry(env, ASKER)

    peers = await _restart(env)
    await peers.recover()
    await _pass(peers)

    assert _turns(env, ASKED) == [] and _turns(env, ASKER) == []
    assert await _not_requeued(env, sent.task_id) == "not_requeued:requester_superseded"


class _Pairings:
    """A turn recovery that knows whether a channel pairing grant still stands."""

    def __init__(self, *, stands: bool) -> None:
        self.stands = stands
        self.asked: list[dict[str, Any]] = []

    def is_recovering(self, session_key: str) -> bool:
        return False

    async def wait_scanned(self) -> None:
        return None

    def revalidate_admission(self, grant: dict[str, Any]) -> tuple[Any, Any]:
        self.asked.append(grant)
        return ("admission", lambda _admission: True) if self.stands else (None, None)


async def _queued_on_a_paired_chat(environment: _Env, peers: PeerReplies) -> Any:
    """A message the restart finds queued on a session a chat pairing admitted."""
    await _busy(environment)
    sent = await _ask(environment, peers, "tell the chat", expect_reply=False)
    assert environment.runtime is not None and environment.storage is not None
    await environment.runtime.shutdown(cancel=True, timeout=1.0)
    old = await environment.storage.get_agent_task(sent.task_id)
    details = dict(old.details)
    details["route"] = {
        **(details.get("route") or {}),
        "channel_admission": {
            "channel_name": "telegram",
            "sender_id": "42",
            "grant_id": "g-1",
            "grant_version": 1,
        },
    }
    await environment.storage.update_agent_task(sent.task_id, details=details)
    await environment.storage.close()
    await environment.open()
    return sent


@pytest.mark.parametrize("stands", [True, False])
async def test_a_message_on_a_paired_chat_runs_only_while_the_pairing_stands(
    env: _Env, stands: bool
) -> None:
    await _two_sessions(env)
    sent = await _queued_on_a_paired_chat(env, _peers(env))
    pairings = _Pairings(stands=stands)
    peers = _peers(env, turn_recovery_ref=lambda: pairings)

    await peers.recover()
    await _pass(peers)

    assert pairings.asked and pairings.asked[0]["grant_id"] == "g-1"
    if stands:
        await _until(lambda: _turns(env, ASKED))
        assert [turn["message"] for turn in _turns(env, ASKED)] == ["tell the chat"]
    else:
        assert _turns(env, ASKED) == []
        assert await _not_requeued(env, sent.task_id) == "not_requeued:pairing_revoked"


async def test_a_message_on_a_paired_chat_is_not_run_when_nothing_can_check_the_pairing(
    env: _Env,
) -> None:
    await _two_sessions(env)
    sent = await _queued_on_a_paired_chat(env, _peers(env))
    peers = _peers(env)

    await peers.recover()
    await _pass(peers)

    assert _turns(env, ASKED) == []
    assert await _not_requeued(env, sent.task_id) == "not_requeued:pairing_revoked"


async def test_a_replys_wake_queued_before_the_scan_does_not_hide_an_interrupted_turn(
    env: _Env,
) -> None:
    interrupted = await _interrupted_session(env, tail="round_complete")
    assert env.storage is not None
    wake = AgentTaskRecord(
        session_key=rig.KEY,
        source_kind="web",
        status=AgentTaskStatus.QUEUED,
        created_at=int(time.time() * 1000),
        details={
            "source_name": "test",
            "metadata": {},
            "route": {"interaction_mode": "interactive"},
            "input_provenance": peer_envelope.PeerEnvelope(
                source_session_key=ASKED,
                target_session_key=rig.KEY,
                conversation_id="conv-3",
                idempotency_key="peer_reply:peer:x",
                message_kind=peer_envelope.REPLY,
            ).to_provenance(),
        },
    )
    await env.storage.create_agent_task(wake)

    recovery = env.recovery()
    await recovery.scan()
    await recovery.wait_idle(timeout=rig.RECOVERY_IDLE_TIMEOUT_S)

    assert recovery.snapshot()["found"] == 1
    assert (await rig._state(env, interrupted.task_id))["state"] == "resumed"


class _Scanning(_Recovering):
    """A turn recovery whose boot scan is still running."""

    def __init__(self) -> None:
        super().__init__("")
        self.scanned = asyncio.Event()

    async def wait_scanned(self) -> None:
        await self.scanned.wait()


async def test_the_reply_worker_starts_once_the_recovery_scan_is_over(env: _Env) -> None:
    await _two_sessions(env)
    scanning = _Scanning()
    peers = _peers(env, turn_recovery_ref=lambda: scanning)

    starting = asyncio.ensure_future(peers.start())
    for _ in range(20):
        await asyncio.sleep(0)
    assert peers.worker._task is None

    scanning.scanned.set()
    await asyncio.wait_for(starting, timeout=5)
    try:
        assert peers.worker._task is not None
    finally:
        await peers.worker.stop()


async def test_a_wake_is_held_while_its_session_resumes_an_interrupted_turn(
    env: _Env,
) -> None:
    """The answer to a request is a turn on the asker: it does not run ahead of
    the resume of the turn a restart interrupted there."""
    await _two_sessions(env)
    peers = _peers(env)
    assert env.runner is not None and env.runtime is not None and env.storage is not None
    env.runner.release = asyncio.Event()
    await _ask(env, peers, "start the long job")
    await _until(lambda: _turns(env, ASKED))

    await env.runtime.shutdown(cancel=True, timeout=1.0)
    await env.storage.close()
    await env.open()
    resuming = _Recovering(ASKER)
    peers = _peers(env, turn_recovery_ref=lambda: resuming)
    await env.storage.release_turn_delivery_leases(
        peers.router.outbox.kind, "the-new-process", int(time.time() * 1000)
    )
    await peers.recover()
    await _pass(peers)
    assert _turns(env, ASKER) == []
    [row] = await env.storage.conn.execute_fetchall("SELECT state, last_error FROM turn_deliveries")
    assert row[0] == "pending" and "resuming a turn" in str(row[1])

    resuming.settled.set()
    peers.worker.start()
    try:
        await _until(lambda: _turns(env, ASKER), seconds=15)
    finally:
        await peers.worker.stop()
    assert "abandoned" in _turns(env, ASKER)[0]["message"]


async def test_a_request_whose_task_is_on_no_record_is_answered_as_unknown(env: _Env) -> None:
    """The ledger no longer has the request's task: its asker is told once that
    the outcome is not known, instead of waiting until the row is pruned."""
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "what is the status?")

    peers = await _restart(env)
    assert env.storage is not None
    await env.storage.conn.execute("DELETE FROM agent_tasks WHERE task_id = ?", (sent.task_id,))
    await env.storage.conn.commit()
    await peers.recover()
    await _pass(peers)
    await _until(lambda: _turns(env, ASKER))

    [wake] = _turns(env, ASKER)
    assert _kind(wake) == peer_envelope.REPLY
    assert "ended as unknown" in wake["message"] and "no record" in wake["message"]
    assert _turns(env, ASKED) == []


async def test_a_message_queued_again_survives_a_second_restart_before_it_runs(
    env: _Env,
) -> None:
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    first = await _ask(env, peers, "what is the status?")

    peers = await _restart(env)
    await _busy(env)  # the target is busy again: the message waits once more
    await peers.recover()
    assert env.storage is not None
    second_id = (await env.storage.get_agent_task(first.task_id)).details[REQUEUED_AS_KEY]
    assert [turn["message"] for turn in _turns(env, ASKED)] == ["busy"]

    peers = await _restart(env)
    await peers.recover()
    await _until(lambda: _turns(env, ASKER))
    await _pass(peers)

    assert [turn["message"] for turn in _turns(env, ASKED)] == ["what is the status?"]
    assert [turn["message"] for turn in _turns(env, ASKER)] == ["Picked it back up."]
    second = await env.storage.get_agent_task(second_id)
    assert second.status == AgentTaskStatus.ABANDONED and not second.started_at
    third_id = second.details[REQUEUED_AS_KEY]
    assert third_id not in (first.task_id, second_id)
    assert (await env.storage.get_agent_task(third_id)).status == AgentTaskStatus.SUCCEEDED


async def test_a_request_survives_a_crash_and_is_answered(env: _Env) -> None:
    """No shutdown: the request's row is still ``queued`` when the process dies."""
    await _two_sessions(env)
    peers = _peers(env)
    await _busy(env)
    sent = await _ask(env, peers, "what is the status?")
    assert env.runtime is not None and env.storage is not None
    await env.runtime.shutdown(cancel=True, timeout=1.0)
    # As a crash leaves it: nothing recorded how it ended.
    await env.storage.conn.execute(
        "UPDATE agent_tasks SET status = 'queued', terminal_reason = NULL, finished_at = NULL"
        " WHERE task_id = ?",
        (sent.task_id,),
    )
    await env.storage.conn.commit()
    await env.storage.close()
    await env.open()
    peers = _peers(env)
    await env.storage.release_turn_delivery_leases(
        peers.router.outbox.kind, "the-new-process", int(time.time() * 1000)
    )

    await peers.recover()
    await _until(lambda: _turns(env, ASKER))
    await _pass(peers)

    assert [turn["message"] for turn in _turns(env, ASKED)] == ["what is the status?"]
    assert [turn["message"] for turn in _turns(env, ASKER)] == ["Picked it back up."]


async def test_a_queued_message_waits_for_a_real_resume_and_runs_after_it(env: _Env) -> None:
    """The real recovery: the interrupted turn is resumed first, then the
    message another session had queued behind it runs."""
    interrupted = await _interrupted_session(env, tail="round_complete")
    assert env.manager is not None and env.runner is not None
    await env.manager.create(ASKER)
    notify = peer_envelope.PeerEnvelope(
        source_session_key=ASKER,
        target_session_key=rig.KEY,
        conversation_id="conv-4",
        idempotency_key="peer:t:after-the-resume",
        message_kind=peer_envelope.NOTIFY,
    ).to_provenance()
    await _queued_behind(env, details={"input_provenance": notify})
    env.runner.release = asyncio.Event()
    recovery = env.recovery()
    peers = _peers(env, turn_recovery_ref=lambda: recovery)

    await recovery.scan()
    await _until(lambda: _turns(env, rig.KEY))
    assert recovery.is_recovering(rig.KEY)
    await peers.recover()
    await peers.router.drain()
    assert len(_turns(env, rig.KEY)) == 1  # the resume alone, so far

    env.runner.release.set()
    await recovery.wait_idle(timeout=rig.RECOVERY_IDLE_TIMEOUT_S)
    await _until(lambda: len(_turns(env, rig.KEY)) == 2)

    assert _turns(env, rig.KEY)[1]["message"] == "and one more thing"
    assert (await rig._state(env, interrupted.task_id))["state"] == "resumed"


# -- a parent's message to its own child ------------------------------------------


@pytest.mark.parametrize(("run_kind", "requeued"), [("default", True), ("acp", False)])
def test_a_parents_task_for_its_child_is_left_to_the_restart_announce(
    run_kind: str, requeued: bool
) -> None:
    """A parent's message to the harness it spawned is that child's next task:
    cut off by a restart, it is reported to the parent as abandoned
    (``announce_restart_abandoned_children``), so it is not also run again."""
    from types import SimpleNamespace

    from agentos.gateway.peer_requeue import unstarted_peer_message
    from agentos.gateway.task_runtime import PEER_MESSAGE_TEXT_KEY

    sent = service.new_envelope(
        service.Sender(session_key=ASKER, agent_id="main"),
        target_session_key=ASKED,
        target_session_id=None,
        source_tool="sessions_send",
    )
    record = SimpleNamespace(
        task_id="t1",
        session_key=ASKED,
        status=AgentTaskStatus.ABANDONED,
        started_at=None,
        terminal_reason="process_restart",
        run_kind=run_kind,
        details={
            PEER_MESSAGE_TEXT_KEY: "carry on",
            "input_provenance": sent.to_provenance(),
            "metadata": {"parent_session_key": ASKER},
        },
    )

    assert (unstarted_peer_message(record) is not None) is requeued
