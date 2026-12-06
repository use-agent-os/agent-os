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
from pathlib import Path
from typing import Any

import test_turn_recovery as rig
from test_turn_recovery import _Env, _interrupted_session

from agentos.gateway.peer_replies import PeerReplies, build_peer_replies
from agentos.gateway.peer_requeue import REQUEUED_AS_KEY
from agentos.gateway.routing import build_web_route_envelope
from agentos.gateway.task_runtime import DEFERRED_USER_TEXT_KEY, PEER_MESSAGE_TEXT_KEY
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
    await asyncio.sleep(0.05)
    peers = await _restart(env)
    await peers.recover()
    await asyncio.sleep(0.1)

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

    def is_recovering(self, session_key: str) -> bool:
        return session_key == self.session_key and not self.settled.is_set()

    async def wait_scanned(self) -> None:
        return None

    async def wait_settled(self, session_key: str) -> None:
        if session_key == self.session_key:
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
    await asyncio.sleep(0.1)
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
    await recovery.wait_idle(timeout=5)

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
    await recovery.wait_idle(timeout=5)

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
    await recovery.wait_idle(timeout=5)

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
