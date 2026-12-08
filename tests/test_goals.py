"""Session goals: command parsing, judge verdicts and the continuation loop."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos import goals
from agentos.goals import GoalError, GoalService, parse_goal_command, parse_verdict
from agentos.session.storage import SessionStorage

KEY = "agent:main:webchat:direct:goal-test"


class FakeStorage:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_session_goal(self, session_key: str) -> dict[str, Any] | None:
        row = self.rows.get(session_key)
        return json.loads(json.dumps(row)) if row else None

    async def put_session_goal(self, session_key: str, goal: dict[str, Any]) -> None:
        self.rows[session_key] = json.loads(json.dumps(goal))

    async def delete_session_goal(self, session_key: str) -> None:
        self.rows.pop(session_key, None)

    async def pause_active_session_goals(self, reason: str) -> list[str]:
        paused = [k for k, g in self.rows.items() if g["status"] == "active"]
        for key in paused:
            self.rows[key].update(status="paused", stop_reason=reason)
        return paused


class Harness:
    """A GoalService wired to fakes; ``replies`` feeds the judge in order."""

    def __init__(self, storage: Any = None, **service_kwargs: Any) -> None:
        self.storage = storage or FakeStorage()
        self.replies: list[Any] = []
        self.sent: list[tuple[str, str, dict[str, Any], str]] = []
        #: ``follows`` of each queued turn, ``None`` when the service gave none.
        self.followed: list[Any] = []
        self.said: list[str] = []
        self.judged: list[tuple[goals.Goal, str]] = []
        self.sleeps: list[float] = []
        self.busy = False
        self.tokens = 0
        self.send_error: Exception | None = None
        self.service = GoalService(
            self.storage,
            judge=self._judge,
            send=self._send,
            notify=self._notify,
            read_transcript=self._transcript,
            session_tokens=self._tokens,
            has_other_work=lambda _key: self.busy,
            sleep=self._sleep,
            **service_kwargs,
        )

    async def _judge(self, goal: goals.Goal, transcript: str, _key: str) -> str:
        self.judged.append((goal, transcript))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)

    async def _send(
        self, key: str, text: str, provenance: dict[str, Any], idem: str, **extra: Any
    ) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((key, text, provenance, idem))
        self.followed.append(extra.get("follows"))

    async def _notify(self, _key: str, text: str, _goal: goals.Goal) -> None:
        self.said.append(text)

    async def _transcript(self, _key: str, _n: int) -> list[dict[str, Any]]:
        return [
            {"role": "user", "content": "please build the thing"},
            {"role": "assistant", "content": "built it"},
        ]

    async def _tokens(self, _key: str) -> int | None:
        return self.tokens

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    async def finish_turn(self, **kwargs: Any) -> None:
        kwargs.setdefault("succeeded", True)
        self.service.on_turn_finished(KEY, **kwargs)
        await self.service.drain()


def verdict(kind: str, reason: str = "r", next_step: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"verdict": kind, "reason": reason}
    if next_step:
        out["next_step"] = next_step
    return out


# -- parsing ------------------------------------------------------------------


def test_parse_bare_and_control_words() -> None:
    assert parse_goal_command("").action == "show"
    assert parse_goal_command("  Pause ").action == "pause"
    assert parse_goal_command("resume").action == "resume"
    assert parse_goal_command("clear").action == "clear"


def test_parse_objective_with_flags_anywhere() -> None:
    cmd = parse_goal_command("--max-turns 5 ship the release --budget-tokens=1000")
    assert (cmd.action, cmd.objective) == ("set", "ship the release")
    assert (cmd.max_turns, cmd.budget_tokens) == (5, 1000)


def test_pause_inside_a_sentence_is_an_objective() -> None:
    cmd = parse_goal_command("pause the cron jobs")
    assert (cmd.action, cmd.objective) == ("set", "pause the cron jobs")


@pytest.mark.parametrize("args", ["--max-turns", "--max-turns x do it", "--budget-tokens 0 do it"])
def test_parse_rejects_bad_flag_values(args: str) -> None:
    with pytest.raises(GoalError):
        parse_goal_command(args)


def test_parse_flags_without_objective_is_usage_error() -> None:
    with pytest.raises(GoalError, match="Usage"):
        parse_goal_command("--max-turns 3")


# -- verdict parsing ----------------------------------------------------------


def test_parse_verdict_accepts_fenced_json() -> None:
    v = parse_verdict('```json\n{"verdict": "Continue", "reason": "x", "next_step": "y"}\n```')
    assert (v.verdict, v.reason, v.next_step) == ("continue", "x", "y")


@pytest.mark.parametrize(
    "text", ["", "done", "[1]", '{"verdict": "maybe"}', '{"reason": "no verdict"}', "{broken"]
)
def test_parse_verdict_rejects_non_strict_replies(text: str) -> None:
    with pytest.raises(GoalError):
        parse_verdict(text)


def test_transcript_is_bounded() -> None:
    entries = [{"role": "assistant", "content": "x" * 10_000} for _ in range(30)]
    text = goals.format_transcript(entries)
    assert len(text) <= goals.TRANSCRIPT_CHARS
    assert goals.format_transcript([{"role": "system", "content": "skip me"}]) == ""


# -- the loop -----------------------------------------------------------------


async def test_set_goal_queues_first_turn_as_internal_message() -> None:
    h = Harness()
    reply, goal = await h.service.handle_command(KEY, "ship it --max-turns 3")
    assert goal is not None and goal.max_turns == 3
    assert "Goal set" in reply
    (key, text, provenance, _idem) = h.sent[0]
    assert key == KEY and "ship it" in text
    assert provenance["kind"] == "internal_system"


async def test_continue_queues_a_turn_with_the_judges_next_step() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    h.replies.append(verdict("continue", "tests missing", "write the tests"))
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.ACTIVE and goal.turns_used == 1
    assert len(h.sent) == 2
    assert "write the tests" in h.sent[1][1] and "tests missing" in h.sent[1][1]
    # The judge saw the goal and the transcript, as data.
    assert "please build the thing" in h.judged[0][1]


async def test_done_stops_and_reports() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    h.replies.append(verdict("done", "shipped"))
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.DONE
    assert len(h.sent) == 1
    assert h.said == ["Goal done. shipped"]


async def test_blocked_stops_and_asks_the_user() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    h.replies.append(verdict("blocked", "need the API key"))
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.BLOCKED
    assert len(h.sent) == 1
    assert "need the API key" in h.said[0] and "/goal resume" in h.said[0]


async def test_turn_cap_stops_the_loop_and_resume_grants_a_fresh_allowance() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it", max_turns=2)
    h.replies += [verdict("continue"), verdict("continue"), verdict("continue")]
    await h.finish_turn()
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.EXHAUSTED
    assert len(h.sent) == 2  # first turn + one continuation; the cap stopped the rest
    assert "2-turn limit" in h.said[-1]
    # Nothing more happens for an exhausted goal.
    await h.finish_turn()
    assert len(h.judged) == 2

    await h.service.resume(KEY)
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.ACTIVE and goal.turns_used == 0
    assert len(h.sent) == 3


async def test_token_budget_stops_the_loop() -> None:
    h = Harness()
    h.tokens = 100
    await h.service.set_goal(KEY, "ship it", budget_tokens=500)
    h.tokens = 700
    h.replies.append(verdict("continue"))
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.EXHAUSTED
    assert goal.tokens_used == 600
    assert "600 of 500 tokens" in h.said[-1]
    assert len(h.sent) == 1


async def test_pause_stops_the_loop_and_resume_continues() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    reply, _ = await h.service.handle_command(KEY, "pause")
    assert "paused" in reply
    await h.finish_turn()
    assert h.judged == []  # a paused goal is not judged

    await h.service.handle_command(KEY, "resume")
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.ACTIVE
    assert len(h.sent) == 2


async def test_user_message_queued_behind_the_turn_goes_first() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    # The turn ended but the user's own message is already queued: no judge call,
    # no stacked continuation. Its completion decides what happens next.
    await h.finish_turn(has_followup=True)
    assert h.judged == [] and len(h.sent) == 1
    # A user message that arrives while the judge runs also goes first.
    h.busy = True
    h.replies.append(verdict("continue"))
    await h.finish_turn()
    goal = await h.service.get(KEY)
    assert goal is not None and goal.turns_used == 1
    assert len(h.sent) == 1


async def test_aborted_turn_pauses_the_goal() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    await h.finish_turn(succeeded=False, cancelled=True)
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.PAUSED
    assert "aborted" in h.said[-1]
    assert h.judged == []


async def test_judge_errors_back_off_then_pause() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    h.replies += [RuntimeError("down"), "not json", RuntimeError("still down")]
    await h.finish_turn()
    goal = await h.service.get(KEY)
    # Two retries ran (5 s then 20 s), the third failure paused the goal.
    assert h.sleeps == [5.0, 20.0]
    assert goal is not None and goal.status == goals.PAUSED and goal.stop_reason == "errors"
    assert goal.turns_used == 0  # failed judging does not spend the turn budget
    assert "repeated errors" in h.said[-1]
    assert len(h.sent) == 1


async def test_failed_turn_is_retried_after_a_backoff_then_pauses() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    await h.finish_turn(succeeded=False)
    # The failed turn is queued again (not judged) once the backoff elapsed.
    assert h.sleeps == [5.0] and len(h.sent) == 2 and h.judged == []
    await h.finish_turn(succeeded=False)
    await h.finish_turn(succeeded=False)
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.PAUSED and goal.stop_reason == "errors"


async def test_send_failure_pauses_instead_of_looping() -> None:
    h = Harness()
    h.send_error = RuntimeError("queue full")
    await h.service.set_goal(KEY, "ship it")
    goal = await h.service.get(KEY)
    assert goal is not None and goal.status == goals.PAUSED
    assert "could not be queued" in h.said[-1]


async def test_clear_removes_goal_and_cancels_retry() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    assert (await h.service.handle_command(KEY, "clear"))[0] == "Goal cleared."
    assert await h.service.get(KEY) is None
    assert KEY not in h.storage.rows
    assert (await h.service.handle_command(KEY, ""))[1] is None


async def test_agent_complete_stops_the_loop_without_the_judge() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    done = await h.service.agent_complete(KEY, "all shipped")
    assert done.status == goals.DONE
    await h.finish_turn()
    assert h.judged == []


async def test_agent_update_refines_objective_and_note() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it", start=False)
    goal = await h.service.agent_update(KEY, objective="ship it v2", note="start with tests")
    assert goal.objective == "ship it v2" and goal.next_step == "start with tests"
    assert h.sent == []


async def test_each_turn_follows_the_turn_that_ended_before_it() -> None:
    """What a goal's turn follows from decides its standing (``TaskRuntime.send``).

    The first turn follows what ``/goal`` was typed on; each later one the turn
    that just ended, whoever ran it; a turn nobody named follows nothing.
    """
    h = Harness()
    typed_on = object()
    await h.service.handle_command(KEY, "ship it", follows=typed_on)
    h.replies = [verdict("continue"), verdict("continue"), verdict("continue")]
    await h.finish_turn(task_id="turn-1")
    await h.finish_turn(task_id="turn-2")
    await h.finish_turn()

    assert h.followed == [typed_on, "turn-1", "turn-2", None]


async def test_a_goal_set_or_resumed_follows_only_what_the_command_gave() -> None:
    """Never the turn that ended on the session before someone else's ``/goal``."""
    h = Harness()
    await h.service.set_goal(KEY, "ship it", start=False)
    h.replies = [verdict("continue")]
    await h.finish_turn(task_id="your-turn")
    assert h.followed == ["your-turn"]

    await h.service.pause(KEY)
    await h.finish_turn(task_id="your-next-turn")
    await h.service.handle_command(KEY, "resume")
    await h.service.handle_command(KEY, "something else")

    assert h.followed == ["your-turn", None, None]


async def test_resume_of_a_done_goal_is_refused() -> None:
    h = Harness()
    await h.service.set_goal(KEY, "ship it")
    await h.service.agent_complete(KEY)
    with pytest.raises(GoalError, match="already done"):
        await h.service.resume(KEY)


# -- persistence --------------------------------------------------------------


async def test_goal_survives_a_new_service_and_restart_pauses_it() -> None:
    storage = FakeStorage()
    first = Harness(storage)
    await first.service.set_goal(KEY, "ship it", max_turns=7)

    second = Harness(storage)
    assert await second.service.restore() == 1
    goal = await second.service.get(KEY)
    assert goal is not None
    assert (goal.objective, goal.max_turns) == ("ship it", 7)
    assert goal.status == goals.PAUSED and goal.stop_reason == "gateway_restart"
    # Paused-safe: finishing a turn after the restart does not auto-continue.
    await second.finish_turn()
    assert second.sent == [] and second.judged == []


async def test_resume_after_restart_setting_keeps_the_goal_active() -> None:
    storage = FakeStorage()
    await Harness(storage).service.set_goal(KEY, "ship it")
    again = Harness(storage, resume_after_restart=True)
    assert await again.service.restore() == 0
    goal = await again.service.get(KEY)
    assert goal is not None and goal.status == goals.ACTIVE
    again.replies.append(verdict("continue", "more", "next"))
    await again.finish_turn()
    assert len(again.sent) == 1


@pytest.fixture
async def real_storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


async def test_sqlite_storage_roundtrip(real_storage: SessionStorage) -> None:
    h = Harness(real_storage)
    await h.service.set_goal(KEY, "ship it", budget_tokens=900)
    raw = await real_storage.get_session_goal(KEY)
    assert raw is not None and raw["objective"] == "ship it" and raw["budget_tokens"] == 900

    assert await real_storage.pause_active_session_goals("gateway_restart") == [KEY]
    raw = await real_storage.get_session_goal(KEY)
    assert raw is not None and raw["status"] == "paused"
    assert await real_storage.pause_active_session_goals("gateway_restart") == []

    await real_storage.delete_session_goal(KEY)
    assert await real_storage.get_session_goal(KEY) is None
