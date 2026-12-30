"""A change and its ticket through every state, over a real database file."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import work_change_store
from agentos.gateway.work_change_store import ChangeRefusedError, ChangeStore
from agentos.gateway.work_store import DAY_MS, WorkStore
from agentos.session.storage import SessionStorage
from agentos.work.change import KEEP_LINES_DAYS, ChangedFile, CheckResult, Prepared
from agentos.work.model import MAX_TRIES, ChangePolicy, Policy

ALICE, BOB = 1, 2
FORM = "@helper-bot change: say which port"
PREPARED = Prepared(
    base_branch="main",
    base_sha="b" * 40,
    parent_sha="b" * 40,
    commit_sha="c" * 40,
    head_owner="helper-bot",
    head_owner_id=900,
    branch="agentos/issue-7-t1",
    title="Say which port",
    body="It says which port.",
    reply="Done.",
    commit_message="Say which port",
    summary="I changed README.md.",
    files=(ChangedFile("README.md", "modified", 2, 1),),
    check=CheckResult("failed", ("make", "test"), 1, 5, 6, output="1 failed"),
)
APPROVE = {"by": "desktop", "now_ms": 60}
PULL = {"pull_number": 12, "pull_url": "https://github.invalid/acme/site/pull/12"}


@pytest.fixture
def policy(policy: Policy) -> Policy:
    allowed = frozenset({ALICE, BOB})
    return replace(policy, allowed_ids=allowed, change=ChangePolicy(frozenset({ALICE})))


class Desk:
    """The two stores of one database, with the steps a test takes over and over."""

    def __init__(self, storage: SessionStorage, store: WorkStore, policy: Policy, comment) -> None:
        self.storage, self.store, self.changes = storage, store, ChangeStore(storage)
        self.policy, self.comment = policy, comment
        self.said = 0

    async def say(self, text: str = FORM, *, now: int = 10, **fields: Any) -> str:
        """One comment in the thread; the reason it was decided for."""
        self.said += 1
        ((_comment, decision),) = await self.store.record_page(
            "github",
            repo="acme/site",
            agent_id="helper",
            policy=self.policy,
            comments=[self.comment(self.said, text, **fields)],
            cursors={},
            now_ms=now,
        )
        return decision.reason

    async def claim(self, *, may_change: set[int] | None = frozenset({ALICE})) -> list[str]:
        """Claim the ticket's next run; the comments it answers."""
        _ticket, events, _refused = await self.store.claim_run(
            "t1", allowed_ids={ALICE, BOB}, change_ids=may_change, now_ms=20
        )
        return [event["text"] for event in events]

    async def to(self, state: str) -> ChangeStore:
        """The ticket's first change in *state*."""
        await self.say()
        await self.claim()
        if state == "failed":
            assert await self.store.fail_run("t1", 1, "no_change", now_ms=30)
        if state not in ("writing", "failed"):
            assert await self.changes.ready("t1", 1, PREPARED, now_ms=30) == "ready"
        if state in ("approved", "published"):
            assert await self.approve()
        if state == "published":
            assert await self.changes.published("t1", 1, **PULL, reply="link", now_ms=70)
        if state == "discarded":
            assert await self.changes.discard("t1", 1, now_ms=60)
        if state == "superseded":
            await self.changes.revise("t1", 1, "shorter", now_ms=60)
        assert (await self.changes.get("t1", 1))["state"] == state
        return self.changes

    async def approve(self, attempt: int = 1) -> bool:
        row = await self.changes.get("t1", attempt)
        return await self.changes.approve(
            "t1", attempt, commit=row["commit_sha"], digest=row["digest"], **APPROVE
        )

    async def write(self, attempt: int) -> str:
        """The run for the request that waits finishes a change; its commit."""
        assert await self.claim()
        commit = str(attempt) * 40
        prepared = replace(PREPARED, commit_sha=commit)
        assert await self.changes.ready("t1", attempt, prepared, now_ms=30) == "ready"
        return commit

    async def push(self, attempt: int, *, refused: bool = False) -> None:
        """The owner approves, the commit is pushed, and the pull request is there or refused."""
        assert await self.approve(attempt)
        assert await self.changes.note_pushed("t1", attempt, head_repo="site", now_ms=65)
        if refused:
            reason = "publish_refused"
            assert await self.changes.refuse_publish("t1", attempt, reason, now_ms=70) == "ready"
            return
        assert await self.changes.published("t1", attempt, **PULL, reply="link", now_ms=70)
        done = {"body": "link", "url": "u", "posted_at_ms": 72}
        assert await self.store.record_reply("t1", attempt, **done, now_ms=72)

    async def stands(self) -> tuple[Any, ...]:
        """``(stage, reason, the state of every change)``."""
        ticket = await self.store.ticket("t1")
        rows = await self.changes._rows("SELECT state FROM work_changes ORDER BY attempt", ())
        return (ticket["stage"], ticket["stage_reason"], *(row["state"] for row in rows))


@pytest.fixture
def desk(storage, store, policy, comment) -> Desk:
    return Desk(storage, store, policy, comment)


async def _refused(decision: Awaitable[Any]) -> tuple[str, str | None]:
    with pytest.raises(ChangeRefusedError) as caught:
        await decision
    return caught.value.code, caught.value.state


# ── from a request to a run ──────────────────────────────────────────────────


async def test_a_request_starts_one_change_and_a_question_none(desk: Desk) -> None:
    assert await desk.say() == "change_request"
    assert await desk.say("@helper-bot where?", number=8) == "direct_mention"
    assert await desk.claim() == [FORM]
    await desk.store.claim_run("t2", allowed_ids={ALICE}, change_ids={ALICE}, now_ms=20)
    assert await desk.stands() == ("running", None, "writing")
    assert await desk.changes.latest(["t1", "t2", "nope"]) == {
        "t1": {"attempt": 1, "state": "writing"}
    }


async def test_who_may_not_ask_for_a_change_starts_nothing(desk: Desk) -> None:
    assert await desk.say(actor_id=BOB) == "change_not_allowed"
    assert await desk.store.next_queued("acme/site") is None
    assert await desk.store.tickets(limit=5) == []


async def test_the_limit_for_changes_counts_accepted_requests_only(desk: Desk) -> None:
    desk.policy = replace(desk.policy, change=ChangePolicy(frozenset({ALICE}), max_per_day=2))
    said = [
        await desk.say("@helper-bot where?", now=DAY_MS),
        await desk.say(actor_id=BOB, now=DAY_MS),
        await desk.say(now=DAY_MS),
        await desk.say(number=8, now=DAY_MS),
        await desk.say(now=DAY_MS),
        await desk.say("@helper-bot where?", now=DAY_MS),
    ]
    assert said == [
        "direct_mention",
        "change_not_allowed",
        "change_request",
        "change_request",
        "change_daily_limit",
        "follow_up",
    ]
    # The whole 24 hours count, and not a moment more.
    assert await desk.say(now=2 * DAY_MS - 1) == "change_daily_limit"
    assert await desk.say(now=2 * DAY_MS) == "change_request"


async def test_the_list_is_looked_at_again_when_the_run_is_claimed(desk: Desk) -> None:
    await desk.say()
    assert await desk.claim(may_change={BOB}) == []
    assert await desk.stands() == ("needs_you", "change_not_allowed")
    (event,) = await desk.store.events(limit=5)
    assert (event["decision"], event["reason"]) == ("refused", "change_not_allowed")
    # A question beside it is still answered, and by a run that is not for a change.
    await desk.say()
    await desk.say("@helper-bot where?")
    assert await desk.claim(may_change=set()) == ["@helper-bot where?"]
    assert await desk.stands() == ("running", None)


async def test_while_changes_are_held_the_ticket_waits_and_answers_go_on(desk: Desk) -> None:
    await desk.say()
    await desk.say("@helper-bot where?", number=8)
    before = (await desk.store.ticket("t1"))["updated_at_ms"]
    # The question goes first, although the change was asked for before it.
    assert (await desk.store.next_queued("acme/site"))["ticket_id"] == "t2"
    await desk.store.claim_run("t2", allowed_ids={ALICE}, change_ids=None, now_ms=20)
    assert (await desk.store.next_queued("acme/site"))["ticket_id"] == "t1"
    assert await desk.claim(may_change=None) == []
    assert await desk.stands() == ("queued", "change_held")
    assert await desk.store.next_queued("acme/site") is None
    # Once they are not held any more, its turn comes again.
    waiting = await desk.store.next_queued("acme/site", changes_held=False)
    assert (waiting["ticket_id"], waiting["updated_at_ms"]) == ("t1", before)
    assert await desk.claim() == [FORM]
    assert await desk.stands() == ("running", None, "writing")


WHERE = "@helper-bot where?"


@pytest.mark.parametrize("by", ["somebody", "the owner"])
async def test_a_question_beside_a_held_change_is_answered_without_it(desk: Desk, by: str) -> None:
    """The request stays as it is, and its run comes once changes are not held any more."""
    first = 1
    if by == "the owner":
        await desk.to("superseded")  # by a note, which waits now
        first = 2
    else:
        await desk.say()
    asked = [] if by == "the owner" else [FORM]
    assert await desk.claim(may_change=None) == []
    before = await desk.stands()
    assert before[:2] == ("queued", "change_held")
    await desk.say("thanks for looking")
    await desk.say(WHERE)
    assert (await desk.store.next_queued("acme/site"))["ticket_id"] == "t1"
    assert await desk.claim(may_change=None) == ["thanks for looking", WHERE]
    # An answer: it makes no version, and the owner's words stay out of it.
    assert await desk.stands() == ("running", None, *before[2:])
    ticket = await desk.store.ticket("t1")
    assert await desk.store.owner_notes(ticket, limit=5) == []
    earlier = await desk.store.earlier(ticket, allowed_ids={ALICE, BOB}, limit=20)
    assert "shorter" not in [row["text"] for row in earlier]
    assert await desk.store.save_answer("t1", first, "In config.toml.", now_ms=30)
    posted = {"body": "x", "url": "u", "posted_at_ms": 31}
    assert await desk.store.record_reply("t1", first, **posted, now_ms=31)
    # Nothing else waits, so it is put aside again.
    assert (await desk.store.next_queued("acme/site"))["ticket_id"] == "t1"
    assert await desk.claim(may_change=None) == []
    assert await desk.stands() == before
    assert await desk.store.next_queued("acme/site") is None
    assert await desk.claim() == (asked or ["shorter"])
    assert await desk.stands() == ("running", None, *before[2:], "writing")


async def test_questions_have_their_turn_in_order_while_changes_are_held(desk: Desk) -> None:
    await desk.say()
    await desk.say(WHERE)
    await desk.say(WHERE, number=8, now=11)
    turns = []
    for _ in range(2):
        ticket = await desk.store.next_queued("acme/site")
        turns.append(ticket["ticket_id"])
        await desk.store.claim_run(
            ticket["ticket_id"], allowed_ids={ALICE}, change_ids=None, now_ms=20
        )
    assert turns == ["t1", "t2"]


async def test_a_change_with_a_question_beside_it_waits_like_any_change(desk: Desk) -> None:
    """Changes are not held, so its run is one for the change, which takes long."""
    await desk.say()
    await desk.say(WHERE)
    await desk.say(WHERE, number=8, now=11)
    waiting = await desk.store.next_queued("acme/site", changes_held=False)
    assert waiting["ticket_id"] == "t2"


@pytest.mark.parametrize("fails", ["the run", "the reply"])
async def test_an_answer_that_failed_is_told_although_a_change_waits(
    desk: Desk, fails: str
) -> None:
    """The hold can last for days. Then the change goes on without being asked for again."""
    await desk.say()
    await desk.say(WHERE)
    await desk.claim(may_change=None)
    why = {"now_ms": 30, "changes_held": True}
    if fails == "the run":
        assert await desk.store.fail_run("t1", 1, "run_failed", **why)
    else:
        assert await desk.store.save_answer("t1", 1, "In config.toml.", now_ms=30)
        assert await desk.store.reply_failed("t1", 1, "run_failed", **why)
    assert await desk.stands() == ("needs_you", "run_failed")
    assert not await desk.store.resume_changes("acme/other", now_ms=40)
    assert await desk.store.resume_changes("Acme/Site", now_ms=40)
    assert await desk.stands() == ("queued", None)
    assert (await desk.store.ticket("t1"))["tries"] == 0
    assert await desk.claim() == [FORM]


async def test_a_request_that_waits_for_its_turn_does_not_blame_a_hold_that_is_over(
    desk: Desk,
) -> None:
    await desk.say()
    assert await desk.claim(may_change=None) == []
    before = await desk.store.ticket("t1")
    assert before["stage_reason"] == "change_held"
    assert not await desk.store.resume_changes("acme/other", now_ms=40)
    assert await desk.store.ticket("t1") == before
    assert await desk.store.resume_changes("Acme/Site", now_ms=40)
    # It keeps its place in the queue, and its tries.
    assert await desk.store.ticket("t1") == {**before, "stage_reason": None}
    assert not await desk.store.resume_changes("acme/site", now_ms=41)


async def test_a_question_that_came_in_meanwhile_is_answered_after_a_failure(desk: Desk) -> None:
    await desk.say()
    await desk.say(WHERE)
    await desk.claim(may_change=None)
    await desk.say("@helper-bot and why?")
    assert await desk.store.fail_run("t1", 1, "run_failed", now_ms=30, changes_held=True)
    assert await desk.stands() == ("queued", None)
    assert await desk.claim(may_change=None) == ["@helper-bot and why?"]


async def _tries(desk: Desk) -> int:
    return int((await desk.store.ticket("t1"))["tries"])


@pytest.mark.parametrize("ends", ["answered", "failed", "reply refused", "put back"])
async def test_an_answer_takes_back_its_own_try_and_none_of_the_change(
    desk: Desk, ends: str
) -> None:
    """Two runs for the change were lost. What a question beside it does is not its fault."""
    await desk.say()
    for _ in range(2):
        await desk.claim()
        await desk.store.recover_interrupted(now_ms=22)
    assert await _tries(desk) == 2
    await desk.say(WHERE)
    assert await desk.claim(may_change=None) == [WHERE]
    held = {"now_ms": 30, "changes_held": True}
    if ends == "put back":
        await desk.store.release_run("t1", 3, now_ms=30)
    elif ends == "failed":
        await desk.store.fail_run("t1", 3, "run_failed", **held)
    else:
        await desk.store.save_answer("t1", 3, "In config.toml.", now_ms=30)
        assert await _tries(desk) == 2
        if ends == "answered":
            posted = {"body": "x", "url": "u", "posted_at_ms": 31}
            await desk.store.record_reply("t1", 3, **posted, now_ms=31)
        else:
            await desk.store.reply_failed("t1", 3, "reply_rejected", **held)
    assert await _tries(desk) == 2
    if (await desk.stands())[0] == "needs_you":
        await desk.say(WHERE)  # the next question sets nothing back either
        assert await _tries(desk) == 2
        await desk.claim(may_change=None)
        await desk.store.fail_run("t1", 4, "run_failed", **held)
        await desk.store.resume_changes("acme/site", now_ms=40)
        assert await _tries(desk) == 2


async def test_what_was_not_tried_before_starts_its_count_anew(desk: Desk) -> None:
    # Three answers that were cut off say nothing of the change, whatever goes on after them:
    # the next question, or the change itself.
    await desk.say()
    await desk.say(WHERE)
    for asks in (True, False):
        for _ in range(MAX_TRIES):
            await desk.claim(may_change=None)
            await desk.store.recover_interrupted(now_ms=22)
        assert await desk.stands() == ("needs_you", "interrupted")
        if asks:
            await desk.say(WHERE)
        else:
            assert await desk.store.resume_changes("acme/site", now_ms=40)
        assert (await desk.stands(), await _tries(desk)) == (("queued", None), 0)
    # Nor do the tries of one change count for another request.
    for _ in range(MAX_TRIES):
        await desk.claim()
        await desk.store.recover_interrupted(now_ms=41)
    assert (await desk.stands())[:2] == ("needs_you", "interrupted")
    await desk.say()
    assert await _tries(desk) == 0
    # Neither for one that was written while the change was still being tried,
    await desk.claim()
    await desk.store.recover_interrupted(now_ms=42)
    await desk.claim()
    await desk.say()
    assert await desk.store.fail_run("t1", 3 * MAX_TRIES + 2, "no_change", now_ms=43)
    assert await _tries(desk) == 0
    # nor for one that comes after a question beside it.
    await desk.claim()
    await desk.store.recover_interrupted(now_ms=44)
    await desk.say(WHERE)
    await desk.claim(may_change=None)
    failed = 3 * MAX_TRIES + 4
    await desk.store.fail_run("t1", failed, "run_failed", now_ms=45, changes_held=True)
    assert (await desk.stands())[:2] == ("needs_you", "run_failed")
    assert await _tries(desk) == 1
    await desk.say()
    assert await _tries(desk) == 0


async def test_an_answer_with_no_change_beside_it_ends_the_count(desk: Desk) -> None:
    await desk.say(WHERE)
    await desk.claim()
    await desk.store.recover_interrupted(now_ms=22)
    await desk.claim()
    assert await _tries(desk) == 2
    assert await desk.store.save_answer("t1", 2, "In config.toml.", now_ms=30)
    assert await _tries(desk) == 0


async def test_talk_beside_a_held_change_starts_no_run(desk: Desk) -> None:
    await desk.say()
    assert await desk.say("I think 8080 is right") == "context"
    assert await desk.claim(may_change=None) == []
    assert await desk.store.next_queued("acme/site") is None
    assert await desk.stands() == ("queued", "change_held")


async def test_a_ticket_that_was_stopped_stays_so_when_the_hold_ends(desk: Desk) -> None:
    await desk.say()
    await desk.say(WHERE)
    await desk.claim(may_change=None)
    await desk.store.fail_run("t1", 1, "run_failed", now_ms=30, changes_held=True)
    assert await desk.store.stop("t1", by="owner", now_ms=31)
    assert not await desk.store.resume_changes("acme/site", now_ms=40)
    assert await desk.stands() == ("stopped", None)


async def test_a_change_that_goes_on_takes_its_turn_behind_those_that_wait(desk: Desk) -> None:
    await desk.say()
    await desk.say(WHERE)
    await desk.claim(may_change=None)
    await desk.store.fail_run("t1", 1, "run_failed", now_ms=30, changes_held=True)
    await desk.say(number=8, now=35)
    assert await desk.store.resume_changes("acme/site", now_ms=40)
    waiting = await desk.store.next_queued("acme/site", changes_held=False)
    assert waiting["ticket_id"] == "t2"


async def test_nothing_is_queued_for_a_change_nobody_waits_for(desk: Desk) -> None:
    await desk.to("ready")
    await desk.say(WHERE)
    assert not await desk.store.resume_changes("acme/site", now_ms=40)
    assert await desk.stands() == ("needs_you", "change_ready", "ready")


async def test_a_run_for_a_change_never_saves_an_answer(desk: Desk) -> None:
    await desk.to("writing")
    assert not await desk.store.save_answer("t1", 1, "posted unseen", now_ms=30)
    assert await desk.stands() == ("running", None, "writing")


async def test_a_run_that_is_cut_off_leaves_no_live_change(desk: Desk) -> None:
    await desk.say()
    await desk.claim()
    assert await desk.store.release_run("t1", 1, now_ms=21)
    assert await desk.stands() == ("queued", None, "failed")
    for _ in range(MAX_TRIES):
        assert await desk.claim() == [FORM]
        await desk.store.recover_interrupted(now_ms=22)
    assert await desk.stands() == ("needs_you", "interrupted", *["failed"] * (MAX_TRIES + 1))
    # Each time but the last it started again by itself, and says so.
    rows = await desk.changes._rows("SELECT state_reason FROM work_changes ORDER BY attempt", ())
    assert [row["state_reason"] for row in rows][-1] == "interrupted"
    assert {row["state_reason"] for row in rows[:-1]} == {"change_put_back"}


# ── a change is ready ────────────────────────────────────────────────────────


async def test_a_finished_change_waits_for_the_owner_with_everything_in_it(desk: Desk) -> None:
    changes = await desk.to("ready")
    assert await desk.stands() == ("needs_you", "change_ready", "ready")
    row = await changes.get("t1")
    for name in ("commit_sha", "title", "body", "reply", "summary", "head_owner_id"):
        assert row[name] == getattr(PREPARED, name)
    assert (row["repo"], row["number"], row["latest_attempt"], row["note"]) == (
        "acme/site",
        7,
        1,
        None,
    )
    assert (row["check_state"], row["check_output"]) == ("failed", "1 failed")
    assert row["digest"] == work_change_store.approval_digest(row)
    assert (await desk.store.ticket("t1"))["tries"] == 0


async def test_a_question_waits_for_the_decision_and_a_new_request_does_not(desk: Desk) -> None:
    changes = await desk.to("ready")
    await desk.say("fyi", actor_id=BOB)
    await desk.say("@helper-bot where?", actor_id=BOB)
    assert await desk.stands() == ("needs_you", "change_ready", "ready")
    assert await desk.store.next_queued("acme/site") is None

    await desk.say("@helper-bot change: and the host")
    assert await desk.stands() == ("queued", None, "superseded")
    assert await desk.claim() == ["fyi", "@helper-bot where?", "@helper-bot change: and the host"]
    assert await _refused(desk.approve()) == ("not_ready", "superseded")
    assert (await changes.get("t1"))["state"] == "writing"


async def test_a_request_made_while_one_is_written_goes_first(desk: Desk) -> None:
    changes = await desk.to("writing")
    await desk.say("@helper-bot change: and the host")
    assert await changes.ready("t1", 1, PREPARED, now_ms=30) == "superseded"
    assert await desk.stands() == ("queued", None, "superseded")
    assert (await changes.start_point("t1")) == ("c" * 40, None)


async def test_only_the_current_run_makes_a_change_ready(desk: Desk) -> None:
    changes = await desk.to("writing")
    assert await changes.ready("t1", 2, PREPARED, now_ms=30) is None
    assert await changes.ready("nope", 1, PREPARED, now_ms=30) is None
    assert await changes.ready("t1", 1, PREPARED, now_ms=30) == "ready"
    assert await changes.ready("t1", 1, PREPARED, now_ms=31) is None


# ── the owner decides ────────────────────────────────────────────────────────


async def test_an_approval_moves_both_and_is_the_same_the_second_time(desk: Desk) -> None:
    changes = await desk.to("ready")
    assert await desk.approve() is True
    assert await desk.stands() == ("replying", None, "approved")
    row = await changes.get("t1")
    assert (row["approved_digest"], row["approved_by"], row["approved_at_ms"]) == (
        row["digest"],
        "desktop",
        60,
    )
    assert await desk.approve() is False
    assert await changes.get("t1") == row


@pytest.mark.parametrize("state", ["approved", "published"])
@pytest.mark.parametrize("wrong", [{"commit": "d" * 40}, {"digest": "0" * 64}])
async def test_what_was_approved_before_is_not_an_approval_of_something_else(
    desk: Desk, state: str, wrong: dict[str, str]
) -> None:
    changes = await desk.to(state)
    terms = {"commit": "c" * 40, "digest": (await changes.get("t1"))["digest"]}
    assert await changes.approve("t1", 1, **terms, **APPROVE) is False
    other = changes.approve("t1", 1, **{**terms, **wrong}, **APPROVE)
    assert await _refused(other) == ("terms_changed", state)


@pytest.mark.parametrize(
    ("wrong", "refusal"),
    [
        ({"commit": "d" * 40}, ("terms_changed", "ready")),
        ({"digest": "0" * 64}, ("terms_changed", "ready")),
        ({"attempt": 2}, ("not_found", None)),
        ({"ticket_id": "nope"}, ("not_found", None)),
    ],
)
async def test_an_approval_of_something_else_is_refused(
    desk: Desk, wrong: dict[str, Any], refusal: tuple[str, str | None]
) -> None:
    changes = await desk.to("ready")
    digest = (await changes.get("t1"))["digest"]
    named = {"ticket_id": "t1", "attempt": 1, "commit": "c" * 40, "digest": digest, **wrong}
    assert await _refused(changes.approve(**named, **APPROVE)) == refusal
    assert await desk.stands() == ("needs_you", "change_ready", "ready")


@pytest.mark.parametrize("follow", ["the old digest", "a new one"])
async def test_a_row_that_was_changed_cannot_be_approved(desk: Desk, follow: str) -> None:
    changes = await desk.to("ready")
    digest = (await changes.get("t1"))["digest"]
    async with desk.storage.transaction() as conn:
        await conn.execute("UPDATE work_changes SET check_output = 'all passed'")
    if follow == "a new one":
        digest = work_change_store.approval_digest(await changes.get("t1"))
    approval = changes.approve("t1", 1, commit="c" * 40, digest=digest, **APPROVE)
    assert await _refused(approval) == ("terms_changed", "ready")


async def test_a_note_voids_the_version_and_starts_the_next_run(desk: Desk) -> None:
    changes = await desk.to("ready")
    old = await changes.get("t1")
    await changes.revise("t1", 1, "shorter, please", now_ms=60)
    assert await desk.stands() == ("queued", None, "superseded")
    # The list of people does not refuse the owner, and the daily limit does not count them.
    assert await desk.claim(may_change=set()) == ["shorter, please"]
    assert (await changes.get("t1"))["note"] == "shorter, please"
    assert await changes.ready("t1", 2, replace(PREPARED, commit_sha="d" * 40), now_ms=70)
    approval = changes.approve("t1", 1, commit="c" * 40, digest=old["digest"], **APPROVE)
    assert await _refused(approval) == ("not_ready", "superseded")
    assert await _refused(changes.revise("t1", 1, "again", now_ms=80)) == (
        "not_ready",
        "superseded",
    )
    assert await desk.stands() == ("needs_you", "change_ready", "superseded", "ready")
    (event,) = [e for e in await desk.store.events(limit=9) if e["source"] == "owner"]
    assert (event["kind"], event["decision"], event["reason"], event["actor_id"]) == (
        "owner_note",
        "joined",
        "owner_note",
        None,
    )


async def test_a_note_after_a_failed_run_is_try_again(desk: Desk) -> None:
    changes = await desk.to("failed")
    assert await desk.stands() == ("needs_you", "no_change", "failed")
    await changes.revise("t1", 1, "look in README.md", now_ms=60)
    assert await _refused(changes.revise("t1", 1, "twice", now_ms=61)) == ("not_ready", "failed")
    assert await desk.claim() == ["look in README.md"]
    assert await desk.stands() == ("running", None, "failed", "writing")
    # Not on a failure that a newer attempt has left behind.
    await desk.store.fail_run("t1", 2, "timed_out", now_ms=62)
    assert await _refused(changes.revise("t1", 1, "old", now_ms=63)) == ("not_ready", "failed")


@pytest.mark.parametrize("asked_since", [None, "@helper-bot why?"])
async def test_a_request_that_came_to_nothing_leaves_the_version_to_the_owner(
    desk: Desk, asked_since: str | None
) -> None:
    """Alice's second request replaced a version. Then she is taken off the list."""
    changes = await desk.to("ready")
    await desk.say("@helper-bot change: and the host")
    assert await desk.claim(may_change=set()) == []
    assert await desk.stands() == ("needs_you", "change_not_allowed", "superseded")
    if asked_since:
        await desk.say(asked_since, actor_id=BOB)
        assert await desk.claim(may_change=set()) == [asked_since]
        await desk.store.save_answer("t1", 2, "because", now_ms=40)
        reply = {"body": "because", "url": "u", "posted_at_ms": 41}
        await desk.store.record_reply("t1", 2, **reply, now_ms=41)
        assert await desk.stands() == ("answered", None, "superseded")
    assert await _refused(desk.approve()) == ("not_ready", "superseded")
    await changes.revise("t1", 1, "go on with it", now_ms=60)
    assert await desk.stands() == ("queued", None, "superseded")
    assert await changes.start_point("t1") == ("c" * 40, None)
    assert await desk.claim(may_change=set()) == ["go on with it"]


async def test_a_run_for_a_change_knows_every_note_before_it_and_an_answer_none(
    desk: Desk,
) -> None:
    changes = await desk.to("ready")

    async def notes(limit: int = 20) -> list[str]:
        ticket = await desk.store.ticket("t1")
        return [row["text"] for row in await desk.store.owner_notes(ticket, limit=limit)]

    await changes.revise("t1", 1, "use port 8080, not 80", now_ms=61)
    assert await desk.claim() == ["use port 8080, not 80"]
    assert await notes() == []  # it is this run's own request
    await desk.store.fail_run("t1", 2, "timed_out", now_ms=62)
    await changes.revise("t1", 2, "try again", now_ms=63)
    await desk.write(3)
    assert await notes() == ["use port 8080, not 80"]
    await changes.revise("t1", 3, "and the host", now_ms=64)
    await desk.write(4)
    assert await notes() == ["use port 8080, not 80", "try again"]
    assert await notes(limit=1) == ["try again"]

    # An answer is public: the run that writes one gets none of them, by either way.
    await changes.discard("t1", 4, now_ms=65)
    await desk.say("@helper-bot where?")
    assert await desk.claim() == ["@helper-bot where?"]
    assert await notes() == []
    ticket = await desk.store.ticket("t1")
    earlier = await desk.store.earlier(ticket, allowed_ids={ALICE, BOB}, limit=20)
    assert [row["text"] for row in earlier] == [FORM]


async def test_the_owner_needs_no_list(desk: Desk) -> None:
    changes = await desk.to("ready")
    await changes.revise("t1", 1, "shorter", now_ms=60)
    _ticket, events, refused = await desk.store.claim_run(
        "t1", allowed_ids=set(), change_ids=set(), now_ms=61
    )
    assert ([event["text"] for event in events], refused) == (["shorter"], 0)


async def test_a_discarded_change_is_over_and_no_starting_point(desk: Desk) -> None:
    changes = await desk.to("ready")
    assert await changes.discard("t1", 1, now_ms=60) is True
    assert await desk.stands() == ("answered", "change_discarded", "discarded")
    assert await changes.discard("t1", 1, now_ms=61) is False
    assert await _refused(desk.approve()) == ("not_ready", "discarded")
    assert await changes.start_point("t1") == (None, None)


async def test_a_question_that_waited_is_answered_after_the_discard(desk: Desk) -> None:
    changes = await desk.to("ready")
    await desk.say("@helper-bot where?")
    await changes.discard("t1", 1, now_ms=60)
    assert await desk.stands() == ("queued", None, "discarded")
    assert await desk.claim() == ["@helper-bot where?"]


@pytest.mark.parametrize("state", ["writing", "failed", "approved", "published", "superseded"])
async def test_a_decision_needs_a_change_that_waits_for_it(desk: Desk, state: str) -> None:
    changes = await desk.to(state)
    before = await desk.stands()
    assert await _refused(changes.discard("t1", 1, now_ms=90)) == ("not_ready", state)
    if state != "failed":
        assert await _refused(changes.revise("t1", 1, "x", now_ms=90)) == ("not_ready", state)
    if state not in ("approved", "published"):
        approval = changes.approve("t1", 1, commit="c" * 40, digest="x", **APPROVE)
        assert await _refused(approval) == ("not_ready", state)
    assert await _refused(changes.discard("t1", 9, now_ms=90)) == ("not_found", None)
    assert await desk.stands() == before


async def test_a_note_waits_until_a_reply_that_is_due_is_posted(desk: Desk) -> None:
    changes = await desk.to("failed")
    await desk.say("@helper-bot why?")
    await desk.claim()
    await desk.store.save_answer("t1", 2, "because", now_ms=40)
    assert await _refused(changes.revise("t1", 1, "try again", now_ms=41)) == (
        "not_ready",
        "failed",
    )
    assert await desk.stands() == ("replying", None, "failed")
    reply = {"body": "because", "url": "u", "posted_at_ms": 42}
    assert await desk.store.record_reply("t1", 2, **reply, now_ms=42)
    await changes.revise("t1", 1, "try again", now_ms=43)
    assert await desk.stands() == ("queued", None, "failed")


@pytest.mark.parametrize("state", ["discarded", "published"])
async def test_a_note_does_not_reopen_what_was_decided(desk: Desk, state: str) -> None:
    changes = await desk.to(state)
    if state == "published":
        await desk.store.record_reply("t1", 1, body="link", url="u", posted_at_ms=72, now_ms=72)
    before = await desk.stands()
    assert before[0] == "answered"
    assert await _refused(changes.revise("t1", 1, "x", now_ms=90)) == ("not_ready", state)
    assert await desk.stands() == before


@pytest.mark.parametrize("moved", ["stage = 'answered'", "attempt = 2", "ended_at_ms = 50"])
async def test_no_step_is_taken_without_the_ticket_it_belongs_to(desk: Desk, moved: str) -> None:
    """The two rows disagree, which no step here can bring about: then nothing is decided."""
    changes = await desk.to("ready")
    async with desk.storage.transaction() as conn:
        await conn.execute(f"UPDATE work_tickets SET {moved}")
    ticket = await desk.store.ticket("t1")
    assert await _refused(desk.approve()) == ("not_ready", "ready")
    assert await _refused(changes.discard("t1", 1, now_ms=60)) == ("not_ready", "ready")
    assert await desk.store.ticket("t1") == ticket
    assert (await changes.get("t1"))["state"] == "ready"


@pytest.mark.parametrize("rival", ["discard", "revise", "stop"])
async def test_of_two_decisions_at_once_exactly_one_wins(
    tmp_path: Path, policy: Policy, comment: Callable[..., Any], rival: str
) -> None:
    """Two connections to one database file, as two gateways or two clicks would be."""
    first, second = (SessionStorage(str(tmp_path / "shared.db")) for _ in range(2))
    await first.connect()
    await second.connect()
    try:
        store = WorkStore(first, new_id=lambda: "t1")
        desk = Desk(first, store, policy, comment)
        await desk.to("ready")
        others = ChangeStore(second)
        decisions = {
            "discard": others.discard("t1", 1, now_ms=60),
            "revise": others.revise("t1", 1, "shorter", now_ms=60),
            "stop": WorkStore(second).stop("t1", by="operator", now_ms=60),
        }
        chosen = decisions.pop(rival)
        for unused in decisions.values():
            unused.close()
        results = await asyncio.gather(desk.approve(), chosen, return_exceptions=True)
        stands = await desk.stands()
        refused = [r for r in results if isinstance(r, ChangeRefusedError)]
        if rival == "stop":  # it takes a live change with it, approved or not
            assert stands == ("stopped", None, "discarded")
        else:
            assert len(refused) == 1
            assert (
                stands
                in {
                    "discard": [
                        ("replying", None, "approved"),
                        ("answered", "change_discarded", "discarded"),
                    ],
                    "revise": [("replying", None, "approved"), ("queued", None, "superseded")],
                }[rival]
            )
    finally:
        await first.close()
        await second.close()


# ── publishing ───────────────────────────────────────────────────────────────


async def test_what_was_published_is_the_parent_of_the_next_version(desk: Desk) -> None:
    changes = await desk.to("approved")
    assert await changes.note_pushed("t1", 1, head_repo="site", now_ms=65)
    assert await changes.published("t1", 1, **PULL, reply="link", now_ms=70)
    assert not await changes.published("t1", 1, **PULL, reply="link", now_ms=71)
    # The moment it became public, not the one it was finished.
    assert (await changes.get("t1"))["pushed_at_ms"] == 65
    ticket = await desk.store.ticket("t1")
    assert (ticket["stage"], ticket["answer_text"]) == ("replying", "link")
    await desk.store.record_reply("t1", 1, body="link", url="u", posted_at_ms=72, now_ms=72)

    await desk.say("@helper-bot change: and the host")
    await desk.claim()
    assert await changes.start_point("t1") == ("c" * 40, "c" * 40)
    await changes.ready("t1", 2, replace(PREPARED, commit_sha="d" * 40), now_ms=80)
    row = await changes.get("t1")
    # The same pull request, under an approval of its own.
    assert (row["pull_number"], row["pull_url"]) == (PULL["pull_number"], PULL["pull_url"])
    assert row["approved_digest"] is None
    await changes.discard("t1", 2, now_ms=90)
    assert await changes.start_point("t1") == ("c" * 40, "c" * 40)


async def test_the_next_version_goes_on_from_the_newest_since_the_last_discard(
    desk: Desk,
) -> None:
    await desk.say()
    await desk.write(1)
    await desk.changes.discard("t1", 1, now_ms=60)
    for attempt in (2, 3):
        await desk.say()
        commit = await desk.write(attempt)
        assert await desk.changes.start_point("t1") == (commit, None)


async def test_the_last_discard_counts_and_a_failed_run_is_none(desk: Desk) -> None:
    await desk.say()
    await desk.write(1)
    await desk.changes.discard("t1", 1, now_ms=60)
    await desk.say()
    second = await desk.write(2)
    await desk.changes.revise("t1", 2, "shorter", now_ms=61)
    await desk.claim()
    await desk.store.fail_run("t1", 3, "timed_out", now_ms=62)
    assert await desk.changes.start_point("t1") == (second, None)
    await desk.changes.revise("t1", 3, "try again", now_ms=63)
    await desk.write(4)
    await desk.changes.discard("t1", 4, now_ms=64)
    assert await desk.changes.start_point("t1") == (None, None)


async def test_a_discard_drops_the_versions_it_had_replaced(desk: Desk) -> None:
    """Version 1 was sent back with a note and version 2 discarded: neither is a start."""
    await desk.say()
    await desk.write(1)
    await desk.changes.revise("t1", 1, "not like this", now_ms=60)
    await desk.write(2)
    await desk.changes.discard("t1", 2, now_ms=61)
    assert await desk.changes.start_point("t1") == (None, None)


async def test_after_a_discard_the_newest_published_version_is_the_start(desk: Desk) -> None:
    for attempt in (1, 2):
        await desk.say()
        published = await desk.write(attempt)
        await desk.push(attempt)
    await desk.say()
    replaced = await desk.write(3)
    # The parent is the newest commit that is public, not the first.
    assert await desk.changes.start_point("t1") == (replaced, published)
    await desk.changes.revise("t1", 3, "not like this", now_ms=80)
    await desk.write(4)
    await desk.changes.discard("t1", 4, now_ms=90)
    assert await desk.changes.start_point("t1") == (published, published)


async def test_a_pushed_version_that_was_discarded_is_the_parent_and_not_the_start(
    desk: Desk,
) -> None:
    """Its commit is public, so the next one goes on top of it, with the files of the base."""
    await desk.say()
    pushed = await desk.write(1)
    await desk.push(1, refused=True)
    assert await desk.changes.start_point("t1") == (pushed, pushed)
    await desk.changes.discard("t1", 1, now_ms=80)
    assert await desk.changes.start_point("t1") == (None, pushed)


OVERTAKEN = {
    "nothing": "approved",
    "the owner stops the ticket": "discarded",
    "a start with another agent": "discarded",
    "publishing is given up": "ready",
    "given up, and discarded": "discarded",
    "given up, and another version asked for": "superseded",
}


@pytest.mark.parametrize("between", list(OVERTAKEN))
async def test_a_push_is_on_record_whatever_came_between_it_and_its_note(
    desk: Desk, between: str
) -> None:
    """git has pushed the approved commit. Before that is noted, something else happens."""
    changes = await desk.to("approved")
    if "stops" in between:
        assert await desk.store.stop("t1", by="operator", now_ms=70)
    if "another agent" in between:
        assert await desk.store.retire(agent_id="other", repo="acme/site", now_ms=70)
    if "given up" in between:
        await changes.refuse_publish("t1", 1, "publish_not_done", now_ms=70)
    if "discarded" in between:
        assert await changes.discard("t1", 1, now_ms=71)
    if "asked for" in between:
        await changes.revise("t1", 1, "shorter", now_ms=71)
    before = await changes.get("t1")
    assert (before["state"], before["approved_at_ms"]) == (OVERTAKEN[between], 60)

    # Only an approval that still holds lets the publisher go on.
    noted = await changes.note_pushed("t1", 1, head_repo="site", now_ms=80)
    assert noted is (between == "nothing")
    told = {"pushed_at_ms": 80, "head_repo": "site", "updated_at_ms": 80}
    assert await changes.get("t1") == {**before, **told}
    # The next version goes on top of what is public.
    assert (await changes.start_point("t1"))[1] == "c" * 40


async def test_a_stop_after_the_note_keeps_the_time_of_the_push(desk: Desk) -> None:
    changes = await desk.to("approved")
    assert await changes.note_pushed("t1", 1, head_repo="site", now_ms=65)
    await desk.store.stop("t1", by="operator", now_ms=70)
    assert not await changes.note_pushed("t1", 1, head_repo="site", now_ms=80)
    row = await changes.get("t1")
    assert (row["state"], row["pushed_at_ms"]) == ("discarded", 65)


@pytest.mark.parametrize("state", ["writing", "ready", "failed", "superseded", "discarded"])
async def test_a_change_nobody_approved_is_never_marked_as_pushed(desk: Desk, state: str) -> None:
    changes = await desk.to(state)
    before = await changes.get("t1")
    assert not await changes.note_pushed("t1", 1, head_repo="site", now_ms=80)
    assert await changes.get("t1") == before
    assert (await changes.start_point("t1"))[1] is None


LATE = {"pull_number": 31, "pull_url": "https://github.invalid/acme/site/pull/31", "now_ms": 90}


@pytest.mark.parametrize("state", ["ready", "approved", "published", "failed", "writing"])
async def test_a_pull_request_is_never_written_into_what_an_approval_covers(
    desk: Desk, state: str
) -> None:
    """Its number is among that: the approval would be void, or the change never approved."""
    changes = await desk.to(state)
    before = await changes.get("t1")
    assert not await changes.note_pull("t1", 1, **LATE)
    assert await changes.get("t1") == before
    if state in ("ready", "approved"):
        assert work_change_store.approval_digest(before) == before["digest"]
        assert await desk.approve() is (state == "ready")


@pytest.mark.parametrize("over", ["stopped", "replaced", "never approved"])
async def test_a_draft_that_a_stop_overtook_is_on_record(desk: Desk, over: str) -> None:
    changes = await desk.to("ready" if over == "never approved" else "approved")
    if over == "replaced":
        await desk.say("@helper-bot change: and the host")
        await changes.refuse_publish("t1", 1, "publish_not_done", now_ms=70)
    else:
        await desk.store.stop("t1", by="operator", now_ms=70)
    before = await changes.get("t1")
    noted = over != "never approved"
    assert await changes.note_pull("t1", 1, **LATE) is noted
    link = {"pull_number": 31, "pull_url": LATE["pull_url"], "updated_at_ms": 90} if noted else {}
    assert await changes.get("t1") == before | link
    assert not await changes.note_pull("t1", 1, **{**LATE, "pull_number": 32})
    assert await changes.get("t1") == before | link


async def test_a_first_version_is_shown_with_no_pull_request(desk: Desk) -> None:
    changes = await desk.to("ready")
    row = await changes.get("t1")
    assert (row["pull_number"], row["pull_url"]) == (None, None)
    assert row["digest"] == work_change_store.approval_digest({**row, "repo": "acme/site"})


async def test_a_ticket_without_any_change_has_none_to_finish(desk: Desk) -> None:
    await desk.say("@helper-bot where is the port?")
    before = await desk.store.ticket("t1")
    assert await desk.changes.ready("t1", 1, PREPARED, now_ms=30) is None
    assert await desk.changes.ready("t2", 1, PREPARED, now_ms=30) is None
    assert await desk.store.ticket("t1") == before and await desk.changes.get("t1") is None


@pytest.mark.parametrize("became", ["discarded", "superseded"])
async def test_a_version_is_shown_with_the_draft_that_is_there(desk: Desk, became: str) -> None:
    """Never heard of while version 1 was published, and found before version 2 was made."""
    changes = await desk.to("approved")
    await changes.refuse_publish("t1", 1, "publish_not_done", now_ms=70)
    if became == "discarded":
        await changes.discard("t1", 1, now_ms=71)
        await desk.say()
    else:
        await changes.revise("t1", 1, "shorter", now_ms=71)
    assert await changes.note_pull("t1", 1, **LATE)
    await desk.write(2)
    row = await changes.get("t1")
    assert (row["pull_number"], row["pull_url"]) == (31, LATE["pull_url"])
    # It is among what is approved.
    assert row["digest"] == work_change_store.approval_digest(row)
    assert row["digest"] != work_change_store.approval_digest({**row, "pull_number": None})
    assert await desk.approve(2)


async def test_the_newest_one_counts_where_a_ticket_has_two(desk: Desk) -> None:
    changes = desk.changes
    await desk.say()
    for attempt in (1, 2):
        await desk.write(attempt)
        await desk.push(attempt, refused=True)
        await changes.revise("t1", attempt, "shorter", now_ms=75)
    for attempt, number in ((1, 31), (2, 32)):
        link = f"https://github.invalid/acme/site/pull/{number}"
        assert await changes.note_pull("t1", attempt, pull_number=number, pull_url=link, now_ms=90)
    await desk.write(3)
    row = await changes.get("t1")
    # The address is of the same one.
    assert (row["pull_number"], row["pull_url"]) == (32, link)


@pytest.mark.parametrize("ended", ["discarded", "sent back", "failed"])
async def test_the_pull_request_stays_the_tickets_whatever_became_of_an_update(
    desk: Desk, ended: str
) -> None:
    await desk.say()
    await desk.write(1)
    await desk.push(1)
    await desk.say()
    if ended == "failed":
        await desk.claim()
        await desk.store.fail_run("t1", 2, "timed_out", now_ms=75)
        await desk.say()
    else:
        await desk.write(2)
        if ended == "discarded":
            await desk.changes.discard("t1", 2, now_ms=80)
            await desk.say()
        else:
            await desk.changes.revise("t1", 2, "shorter", now_ms=80)
    await desk.write(3)
    row = await desk.changes.get("t1")
    assert (row["attempt"], row["pull_number"], row["pull_url"]) == (3, *PULL.values())


async def test_the_number_a_later_version_was_shown_with_stays(desk: Desk) -> None:
    changes = await desk.to("published")
    done = {"body": "link", "url": "u", "posted_at_ms": 72}
    await desk.store.record_reply("t1", 1, **done, now_ms=72)
    await desk.say()
    await desk.write(2)
    assert await desk.approve(2)
    await desk.store.stop("t1", by="operator", now_ms=80)
    assert not await changes.note_pull("t1", 2, **LATE)
    assert (await changes.get("t1", 2))["pull_number"] == PULL["pull_number"]


@pytest.mark.parametrize("meanwhile", [None, "@helper-bot change: and the host"])
async def test_a_change_that_cannot_be_published_needs_a_new_approval(
    desk: Desk, meanwhile: str | None
) -> None:
    changes = await desk.to("approved")
    if meanwhile:
        await desk.say(meanwhile)
        assert await desk.stands() == ("replying", None, "approved")
    with pytest.raises(ValueError):
        await changes.refuse_publish("t1", 1, "whatever git said", now_ms=70)
    await changes.refuse_publish("t1", 1, "publish_branch_moved", now_ms=70)
    row = await changes.get("t1")
    # Void without its digest. That there was one stays: the push may have worked.
    assert (row["approved_digest"], row["approved_at_ms"], row["pushed_at_ms"]) == (None, 60, None)
    assert not await changes.published("t1", 1, **PULL, reply="link", now_ms=71)
    assert await changes.refuse_publish("t1", 1, "publish_refused", now_ms=71) is None
    if meanwhile:
        assert await desk.stands() == ("queued", None, "superseded")
    else:
        assert await desk.stands() == ("needs_you", "publish_branch_moved", "ready")
        assert row["state_reason"] == "publish_branch_moved"
        assert await desk.approve() is True


# ── what is kept of a version that is over ───────────────────────────────────

KEEP = KEEP_LINES_DAYS * DAY_MS


async def _kept(desk: Desk, now: int, *, github: int | None = None) -> list[int]:
    """The versions kept at *now*, of the one ticket there is, by both of its questions.

    By GitHub's clock it is the same time, or *github*.
    """
    await desk.say("thanks", number=99, created_at_ms=now if github is None else github)
    versions = sorted(attempt for _ticket, attempt in await desk.changes.kept(now_ms=now))
    for attempt in range(1, 9):
        kept = await desk.changes.lines_kept("t1", attempt, now_ms=now)
        assert kept is (attempt in versions)
    return versions


@pytest.mark.parametrize("state", ["writing", "ready", "approved", "published"])
async def test_a_version_that_is_not_over_is_kept(desk: Desk, state: str) -> None:
    await desk.to(state)
    assert await _kept(desk, 99 * KEEP) == [1]


async def test_a_discarded_version_is_kept_for_thirty_days(desk: Desk) -> None:
    await desk.to("discarded")  # at 60
    assert KEEP_LINES_DAYS == 30
    assert await _kept(desk, 60 + KEEP - 1) == [1]
    assert await _kept(desk, 60 + KEEP) == []


async def test_a_clock_that_is_ahead_lets_nothing_go_by_itself(desk: Desk) -> None:
    """GitHub's date on what somebody wrote has to say so too, whoever wrote it."""
    await desk.to("discarded")
    assert await _kept(desk, 99 * KEEP, github=60 + KEEP - 1) == [1]
    async with desk.storage.transaction() as conn:
        note = "UPDATE work_events SET source = 'owner', created_at_ms = ?"
        await conn.execute(note, (99 * KEEP,))
    assert await _kept(desk, 99 * KEEP, github=70) == [1]  # the owner's notes have our date
    assert await _kept(desk, 99 * KEEP, github=60 + KEEP) == []
    # An old comment that comes in late does not turn that back, nor does a clock set right.
    assert await _kept(desk, 99 * KEEP, github=80) == []
    assert await _kept(desk, 61) == [1]


async def test_the_newest_comments_say_what_time_it_is_on_github(desk: Desk) -> None:
    await desk.to("discarded")
    for number in range(120):
        await desk.say("thanks", number=99, created_at_ms=100 + number)
    assert await _kept(desk, 99 * KEEP, github=60 + KEEP) == []


@pytest.mark.parametrize("known", ["approved_at_ms", "pushed_at_ms"])
async def test_a_version_that_may_be_public_is_kept_after_a_discard(desk: Desk, known: str) -> None:
    """Either is enough: a push nobody heard of leaves the approval alone on record."""
    await desk.to("discarded")
    async with desk.storage.transaction() as conn:
        await conn.execute(f"UPDATE work_changes SET {known} = 50")
    assert await _kept(desk, 99 * KEEP) == [1]


async def test_a_run_that_left_nothing_keeps_nothing(desk: Desk) -> None:
    await desk.to("failed")
    assert await _kept(desk, 60) == []


async def test_what_a_version_starts_from_is_kept_as_long_as_it_is_needed(desk: Desk) -> None:
    late = 99 * KEEP
    await desk.to("superseded")
    assert await _kept(desk, late) == [1]  # the next one starts from it
    await desk.claim()
    assert await _kept(desk, late) == [1, 2]  # and is being written
    await desk.store.fail_run("t1", 2, "no_change", now_ms=70)
    assert await _kept(desk, late) == [1]
    await desk.say()
    await desk.write(3)
    assert await _kept(desk, late) == [1, 3]  # and waits for the owner
    await desk.approve(3)
    assert await _kept(desk, late) == [1, 3]
    await desk.changes.refuse_publish("t1", 3, "publish_refused", now_ms=80)
    await desk.changes.revise("t1", 3, "again", now_ms=81)
    await desk.write(4)
    # The third was approved once. The first is no start any more: its own days count.
    assert await _kept(desk, late) == [3, 4]
    assert await _kept(desk, 60 + KEEP - 1) == [1, 3, 4]
    await desk.changes.discard("t1", 4, now_ms=90)
    assert await _kept(desk, late) == [3]


async def test_nothing_starts_from_a_version_of_a_ticket_that_is_over(desk: Desk) -> None:
    await desk.to("superseded")
    assert await desk.store.stop("t1", by="owner", now_ms=70)
    assert await _kept(desk, 60 + KEEP - 1) == [1]
    assert await _kept(desk, 60 + KEEP) == []


@pytest.mark.parametrize("seed", range(25))
async def test_no_version_that_is_needed_is_ever_let_go(desk: Desk, seed: int) -> None:
    """Whatever became of a ticket, long after: compared with where the next one starts."""
    draw = random.Random(seed)
    changes, attempt = desk.changes, 0
    for day in range(1, 40):
        stage = (await desk.stands())[0] if attempt or day > 1 else "none"
        states = (await desk.stands())[2:] if attempt else ()
        if stage in ("none", "answered") or (stage == "needs_you" and states[-1:] != ("ready",)):
            await desk.say(now=day * DAY_MS)
        elif stage == "queued":
            attempt += 1
            if attempt > 8:
                break
            if draw.random() < 0.3:
                await desk.claim()
                await desk.store.fail_run("t1", attempt, "no_change", now_ms=30)
            else:
                await desk.write(attempt)
        else:
            step = draw.choice(["publish", "refuse", "discard", "revise", "ask"])
            if step in ("publish", "refuse"):
                await desk.push(attempt, refused=step == "refuse")
            elif step == "discard":
                await changes.discard("t1", attempt, now_ms=60)
            elif step == "revise":
                await changes.revise("t1", attempt, "shorter", now_ms=60)
            else:
                await desk.say(now=day * DAY_MS)
        rows = await changes._rows("SELECT * FROM work_changes", ())
        kept = await _kept(desk, 99 * KEEP)
        commits = {row["commit_sha"] for row in rows if row["attempt"] in kept}
        assert {commit for commit in await changes.start_point("t1") if commit} <= commits
        for row in rows:
            public = row["approved_at_ms"] is not None or row["pushed_at_ms"] is not None
            if row["commit_sha"] and (public or row["state"] in ("ready", "approved")):
                assert row["attempt"] in kept
    assert attempt > 3


# ── stop ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("state", "after"),
    [
        ("writing", "discarded"),
        ("ready", "discarded"),
        ("approved", "discarded"),
        ("published", "published"),
        ("superseded", "superseded"),
        ("discarded", "discarded"),
        ("failed", "failed"),
    ],
)
@pytest.mark.parametrize("by", ["the owner", "another agent in the config"])
async def test_a_stop_ends_the_change_at_every_state(
    desk: Desk, state: str, after: str, by: str
) -> None:
    changes = await desk.to(state)
    if by == "the owner":
        assert await desk.store.stop("t1", by="operator", now_ms=90)
    else:
        assert await desk.store.retire(agent_id="other", repo="acme/site", now_ms=90)
    stands = (await desk.store.ticket("t1"))["stage"], (await changes.get("t1"))["state"]
    assert stands == ("stopped", after)

    # Nothing that was under way changes it afterwards.
    assert await changes.ready("t1", 1, PREPARED, now_ms=91) is None
    assert not await changes.published("t1", 1, **PULL, reply="link", now_ms=91)
    assert await changes.refuse_publish("t1", 1, "publish_refused", now_ms=91) is None
    assert not await desk.store.fail_run("t1", 1, "run_failed", now_ms=91)
    assert (await _refused(changes.revise("t1", 1, "x", now_ms=91)))[0] == "not_ready"
    assert ((await desk.store.ticket("t1"))["stage"], (await changes.get("t1"))["state"]) == stands


# ── reading costs what is asked for ──────────────────────────────────────────


async def test_every_statement_on_changes_uses_an_index(desk: Desk) -> None:
    """EXPLAIN of what SQLite was really given, for a whole life of a ticket and a stop."""
    ran: list[str] = []
    await desk.storage.conn.set_trace_callback(ran.append)
    changes = await desk.to("published")
    await desk.store.record_reply("t1", 1, body="link", url="u", posted_at_ms=72, now_ms=72)
    await desk.say()
    await desk.claim()
    await changes.ready("t1", 2, PREPARED, now_ms=80)
    await changes.revise("t1", 2, "x", now_ms=81)
    await desk.claim()
    await changes.start_point("t1")
    await desk.store.owner_notes(await desk.store.ticket("t1"), limit=5)
    await changes.get("t1", 2)
    await changes.latest(["t1"])
    await desk.store.resume_changes("acme/site", now_ms=89)
    await desk.store.next_queued("acme/site")
    await desk.store.retire(agent_id="other", repo="acme/site", now_ms=90)
    await desk.storage.conn.set_trace_callback(None)
    statements = {
        sql
        for sql in ran
        if ("work_changes" in sql or "'change_" in sql)
        and sql.lstrip().startswith(("SELECT", "UPDATE"))
    }
    assert len(statements) > 20
    for sql in statements:
        async with desk.storage.conn.execute(f"EXPLAIN QUERY PLAN {sql}") as cur:
            plan = [row[3] for row in await cur.fetchall()]
        for step in plan:
            assert "TEMP B-TREE" not in step, (sql, plan)
            # The ids that were asked for, and rows counted up to a limit.
            if step.startswith("SCAN") and not any(
                word in step for word in ("VIRTUAL TABLE", "subquery", "CONSTANT ROW")
            ):
                # The live changes: at most one per open ticket.
                assert step == "SCAN work_changes USING INDEX idx_work_changes_live", (sql, plan)
