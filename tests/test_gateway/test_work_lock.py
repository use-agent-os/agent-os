"""Without ``[work.change]`` a gateway does what it did before there was such a table.

One conversation full of requests for a change goes through a whole gateway: without the
table, with one that is filled in and switched off, and in a release that makes no changes.
Each entry point is compared on its own with a gateway that has no part of a change in it,
and held to what a gateway did then. The turn runner, the tools, the sessions and the
database are the real ones.

The tests after that switch changes off, or take the table away, while one is under way.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import work_wiring
from agentos.gateway.work_wiring import REPLY_MAX_AGE_S
from agentos.work.change import CHANGES_AVAILABLE
from agentos.work.config import WorkChangeConfig
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway import work_publish_rig
from tests.test_gateway.test_rpc_work_change import (  # noqa: F401
    READS,
    WRITES,
    _surface,
    approval,
    call,
)
from tests.test_gateway.test_work_end_to_end import (  # noqa: F401
    ALICE,
    ANSWER,
    home,
    nothing_left_open,
)
from tests.test_gateway.work_change_rig import FORM, SAID, WRITE, ChangeGateway
from tests.test_gateway.work_publish_rig import Desk
from tests.test_work.git_rig import NEEDS_GIT

pytestmark = NEEDS_GIT

MALLORY = 2
#: The day and the hour are part of what the model is sent.
_TIME = re.compile(r"\d{4}-\d\d-\d\dT[\d:.+-]+( \w{3} [\w/]+)?")

BEFORE = "before there was a table"
NO_TABLE, SWITCHED_OFF = "no table", "enabled = false"
OTHER_RELEASE = "a release that makes no changes"
#: The rest of the table, ``None`` for none at all, and whether the release makes changes.
GATEWAYS: dict[str, tuple[dict[str, Any] | None, bool]] = {
    BEFORE: (None, False),
    NO_TABLE: (None, CHANGES_AVAILABLE),
    SWITCHED_OFF: ({"enabled": False}, CHANGES_AVAILABLE),
    OTHER_RELEASE: ({"enabled": True}, False),
}


class _Told:
    """What the console is told, one by one: the frames group them by time."""

    def __init__(self) -> None:
        self.reasons: list[str] = []

    def __call__(self, reason: str) -> None:
        self.reasons.append(reason)

    def close(self) -> None:
        return None


async def _life(path: Path, table: dict[str, Any] | None, available: bool) -> dict[str, Any]:
    """What one gateway did, by entry point."""
    path.mkdir()
    hub = FakeGitHub()
    hub.thread(7, "Serve on another port")
    hub.thread(9, "A pull request", pull=True)
    gateway = ChangeGateway(path, hub, max_runs_per_day=1, **(table or {}))
    if table is None:
        gateway.config.work.change = WorkChangeConfig()
    gateway.available = available
    await gateway.open()
    service = gateway.service
    work_wiring.set_work_service(service)
    ids = iter(f"t{number}" for number in range(1, 99))
    service.store._new_id = lambda: next(ids)
    service._changes = told = _Told()
    await service.start()
    loops = [task.get_name() for task in service._tasks]
    for task in service._tasks:
        task.cancel()
    service._tasks = []

    async def _round() -> None:
        await service.poll_once()
        await service.run_waiting()
        await service.publish_waiting()  # while an answer waits to be posted
        hub.tick(3600)
        await service.post_waiting()
        await service.publish_waiting()

    await _round()  # what was written before the first read is not answered
    for number, user, text in (
        (7, ALICE, FORM),
        (7, MALLORY, FORM),
        (7, ALICE, "@helper-bot, change: and the host"),
        (8, ALICE, "@helper-bot where is it?"),
        (9, ALICE, FORM),
    ):
        hub.say(number, user, text)
    await _round()
    hub.say(7, ALICE, FORM)
    hub.say(8, ALICE, "thanks")
    await _round()

    async def _rows(table: str) -> list[tuple[Any, ...]]:
        async with service.store._storage.conn.execute(
            f"SELECT * FROM {table} ORDER BY rowid"
        ) as cur:
            return [tuple(row) for row in await cur.fetchall()]

    named = {"ticketId": "t1", "attempt": 1}
    more = {"path": "a.py", "commit": "c" * 40, "approvalDigest": "d" * 64, "note": "x"}
    answers = {}
    for method in (*READS, *WRITES):
        answer = await call(method, named | more)
        answers[method] = answer.error.code if answer.error else answer.payload
    listed = [(await call(method)).payload for method in ("work.tickets", "work.events")]
    status = (await call("work.status")).payload
    held = (await call("work.change.approve", named | more)).error.details
    work_wiring.set_work_service(None)
    seen = {
        "poll": [(args, (stdin or b"").decode()) for args, stdin in hub.calls],
        "decision": [await _rows("work_events"), service.settings.change],
        "run": [
            gateway.model.requests,
            [sorted(tools) for tools in gateway.model.tools],
            await _rows("work_tickets"),
        ],
        "publish": [
            await _rows("work_replies"),
            [row[:4] for row in await _rows("turn_deliveries")],
            [said["body"] for said in hub.in_thread(7, 900) + hub.in_thread(9, 900)],
        ],
        "rpc": [answers, listed],
        "events": told.reasons,
        "status": {name: value for name, value in status.items() if name != "change"},
        "machine": [
            gateway.stand.probed,
            await _rows("work_changes"),
            [folder.name for folder in path.rglob("work") if folder.is_dir()],
        ],
        # What may differ.
        "said": (status["change"], held),
        "parts": [
            loops,
            [
                name
                for name in ("change_runs", "repository", "publisher")
                if getattr(service, name) is not None
            ],
        ],
    }
    await gateway.close()
    text = json.dumps(seen, default=repr, sort_keys=True)
    text = text.replace(str(path), "HERE").replace(str(path.parent), "ABOVE")
    return dict(json.loads(_TIME.sub("NOW", text)))


#: One life of each gateway is enough for all the tests that look at it.
_LIVES: dict[str, dict[str, Any]] = {}


async def _lived(tmp_path: Path, name: str) -> dict[str, Any]:
    if name not in _LIVES:
        started: list[str] = []
        real = asyncio.create_subprocess_exec

        async def _start(*argv: Any, **how: Any) -> Any:
            started.append(str(argv[0]))
            return await real(*argv, **how)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(asyncio, "create_subprocess_exec", _start)
            life = await _life(tmp_path / f"life-{len(_LIVES)}", *GATEWAYS[name])
        life["machine"].append(started)
        _LIVES[name] = life
    return _LIVES[name]


def _polls_as_before(seen: Any) -> None:
    paths = {next((arg for arg in args if "/" in arg or arg == "graphql"), "") for args, _ in seen}
    assert not any("forks" in path or "pulls" in path for path in paths), paths
    assert not any("forks" in stdin for _args, stdin in seen)


def _decides_as_before(seen: Any) -> None:
    events, policy = seen
    assert policy is None
    text = json.dumps(events)
    assert "change_" not in text and text.count("direct_mention") == 3
    assert (text.count("follow_up"), text.count("sender_not_allowed")) == (2, 1)


def _runs_as_before(seen: Any) -> None:
    requests, tools, tickets = seen
    assert len(requests) == 4 and tools == [["list_dir", "read_file"]] * 4
    assert all("You are answering people on GitHub" in request for request in requests)
    assert not any("waits for a run" in request for request in requests)
    assert json.dumps(tickets).count('"answered"') == 3


def _posts_as_before(seen: Any) -> None:
    replies, deliveries, posted = seen
    assert len(replies) == len(deliveries) == 4 and "publish" not in json.dumps(deliveries)
    assert len(posted) == 3 and all(ANSWER in body for body in posted)


def _answers_as_before(seen: Any) -> None:
    answers, (tickets, _events) = seen
    assert [ticket["change"] for ticket in tickets["tickets"]] == [None] * 3
    assert answers == {
        "work.change.get": {"change": None},
        "work.change.diff": "work.not_found",
        "work.change.approve": "work.change_held",
        "work.change.revise": "work.change_held",
        "work.change.discard": "work.not_found",
    }


def _tells_as_before(seen: Any) -> None:
    assert {"events", "tickets"} <= set(seen) <= {"source", "events", "tickets"}


def _stands_as_before(seen: Any) -> None:
    assert (seen["state"], seen["reason"]) == ("ready", None)


def _makes_nothing(seen: Any) -> None:
    assert seen == [0, [], [], []]  # no process either


@pytest.mark.parametrize("name", [NO_TABLE, SWITCHED_OFF, OTHER_RELEASE])
@pytest.mark.parametrize(
    ("entry", "as_before"),
    [
        ("poll", _polls_as_before),
        ("decision", _decides_as_before),
        ("run", _runs_as_before),
        ("publish", _posts_as_before),
        ("rpc", _answers_as_before),
        ("events", _tells_as_before),
        ("status", _stands_as_before),
        ("machine", _makes_nothing),
    ],
)
async def test_a_gateway_without_changes_does_what_it_did_before_at(
    tmp_path: Path, name: str, entry: str, as_before: Callable[[Any], None]
) -> None:
    before, now = await _lived(tmp_path, BEFORE), await _lived(tmp_path, name)
    as_before(before[entry])
    assert now[entry] == before[entry]


async def test_one_more_loop_is_all_there_is(tmp_path: Path) -> None:
    """The parts of a change are there, so that one from before can still be cleared up."""
    assert CHANGES_AVAILABLE is True
    three = ["work-poll", "work-run", "work-post"]
    for name in (BEFORE, OTHER_RELEASE):
        assert (await _lived(tmp_path, name))["parts"] == [three, []]
    for name in (NO_TABLE, SWITCHED_OFF):
        parts = ["change_runs", "repository", "publisher"]
        assert (await _lived(tmp_path, name))["parts"] == [[*three, "work-publish"], parts]


@pytest.mark.parametrize(
    ("name", "state", "reason"),
    [
        (NO_TABLE, "off", "disabled"),
        (SWITCHED_OFF, "off", "disabled"),
        (OTHER_RELEASE, "blocked", "not_available"),
    ],
)
async def test_the_status_says_why_nobody_can_ask(
    tmp_path: Path, name: str, state: str, reason: str
) -> None:
    said = (await _lived(tmp_path, name))["said"]
    assert said == [{"state": state, "reason": reason}, {"reason": reason}]


# ── it is switched off while a change is under way ───────────────────────────

WAITS = ("replying", None, "approved", None)
OVER = ("needs_you", "publish_not_done", "ready", "publish_not_done")


@pytest.fixture
def hub() -> FakeGitHub:
    github = FakeGitHub()
    github.thread(7, "Serve on another port")
    return github


@pytest.fixture
async def desks_are_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "agentos"))
    yield
    work_wiring.set_work_service(None)
    for left in list(work_publish_rig.OPEN):
        await left.close()


def _switch_off(config: Any, how: str) -> None:
    if how == NO_TABLE:
        config.work.change = WorkChangeConfig()
    else:
        config.work.change.enabled = False


async def _refused_as_switched_off(shown: dict[str, Any]) -> None:
    named = {"ticketId": shown["ticketId"], "attempt": shown["attempt"]}
    for method, params in (
        ("work.change.approve", approval(shown)),
        ("work.change.revise", {**named, "note": "x"}),
    ):
        held = (await call(method, params)).error
        assert (held.code, held.details) == ("work.change_held", {"reason": "disabled"})


@pytest.mark.parametrize("how", [NO_TABLE, SWITCHED_OFF])
@pytest.mark.usefixtures("desks_are_closed")
async def test_a_change_that_was_ready_is_still_there_to_read_and_discard(
    tmp_path: Path, hub: FakeGitHub, how: str
) -> None:
    before = await ChangeGateway(tmp_path, hub).open()
    await before.settle(recover=True)
    before.model.script = [WRITE, SAID]
    await before.ask()
    await before.settle()
    ready = [(1, "ready", None)]
    assert await before.states() == ready
    await before.close()

    gateway = ChangeGateway(tmp_path, hub, new=False)
    _switch_off(gateway.config, how)
    await gateway.open()
    work_wiring.set_work_service(gateway.service)
    await gateway.settle(recover=True)
    # Both wait for the decision, like any question beside a change. The second is one too.
    await gateway.ask("@helper-bot where is the port set?")
    await gateway.ask("@helper-bot change: and the host")
    await gateway.settle()
    assert await gateway.where() == ("needs_you", "change_ready")
    assert await gateway.states() == ready and gateway.nothing_public()
    assert (gateway.model.requests, gateway.stand.probed) == ([], 0)

    (ticket,) = await gateway.tickets()
    named = {"ticketId": ticket["ticket_id"], "attempt": 1}
    shown = (await call("work.change.get", named)).payload["change"]
    lines = (await call("work.change.diff", {**named, "path": "src/port.py"})).payload
    assert shown["state"] == "ready" and "+PORT = 8080" in lines["text"]
    await _refused_as_switched_off(shown)

    assert (await call("work.change.discard", named)).payload["discarded"]
    await gateway.settle()
    assert await gateway.where() == ("answered", None)
    assert await gateway.states() == [(1, "discarded", None)]
    assert gateway.replies() == [ANSWER]  # one, to both
    assert gateway.model.tools == [{"list_dir", "read_file"}]


@pytest.mark.parametrize("how", [NO_TABLE, SWITCHED_OFF])
@pytest.mark.usefixtures("desks_are_closed")
async def test_a_request_that_waited_is_not_answered_as_a_question(
    tmp_path: Path, hub: FakeGitHub, how: str
) -> None:
    before = await ChangeGateway(tmp_path, hub).open()
    await before.settle(recover=True)
    before.stand.probes = [False]
    await before.ask()
    await before.settle()
    held = ("queued", "change_held")
    assert await before.where() == held
    await before.close()

    off = ChangeGateway(tmp_path, hub, new=False)
    _switch_off(off.config, how)
    await off.open()
    await off.settle(recover=True)
    assert await off.where() == held and off.model.requests == []
    await off.close()

    again = await ChangeGateway(tmp_path, hub, new=False).open()
    again.model.script = [WRITE, SAID]
    await again.settle(recover=True)
    assert (await again.states())[-1] == (2, "ready", None)


async def _switched_off(desk: Desk, how: str) -> Desk:
    """The process after *desk*, on what that one left, with changes held as *how* says."""
    await desk.close()
    after = Desk(desk.base, desk.hub, new=False)
    if how != "cannot_confine":
        _switch_off(after.config, how)
    await after.open()
    if how == "cannot_confine":
        after.service.change_runs.held = how
    return after


@pytest.mark.parametrize("tried", [False, True])
@pytest.mark.parametrize("how", [NO_TABLE, SWITCHED_OFF, "cannot_confine"])
@pytest.mark.usefixtures("desks_are_closed")
async def test_an_approval_ends_after_seven_days_also_while_changes_are_held(
    tmp_path: Path, hub: FakeGitHub, how: str, tried: bool
) -> None:
    """*tried*: the publication was under way. Else the process ends right after the click."""
    desk = await Desk(tmp_path, hub).open()
    await desk.ask()
    shown = await desk.approve()
    if tried:
        (await desk.reach("account")).cancel()
    desk = await _switched_off(desk, how)
    calls = len(hub.calls)
    await desk.round()
    hub.tick(REPLY_MAX_AGE_S - 60)
    await desk.round()
    assert await desk.where() == WAITS
    hub.tick(60)
    await desk.round()
    assert await desk.where() == OVER
    # Nobody was asked anything, and it says so: the commit may be public, for all it knows.
    assert len(hub.calls) == calls
    now = await desk.shown()
    assert now["approvedAt"] is not None and now["pushedAt"] is None
    if how != "cannot_confine":
        await _refused_as_switched_off(shown)
    await desk.owner("work.change.discard", attempt=1)
    await desk.settle()
    assert await desk.where() == ("answered", "change_discarded", "discarded", None)
    assert (hub.writes(), desk.refs()) == ([], {})


@pytest.mark.parametrize("how", [NO_TABLE, SWITCHED_OFF])
@pytest.mark.usefixtures("desks_are_closed")
async def test_an_approved_change_goes_out_once_it_is_switched_on_again(
    tmp_path: Path, hub: FakeGitHub, how: str
) -> None:
    desk = await Desk(tmp_path, hub).open()
    await desk.ask()
    shown = await desk.approve()
    desk = await _switched_off(desk, how)
    await desk.settle()
    hub.tick(REPLY_MAX_AGE_S - 24 * 60 * 60)
    await desk.settle()
    assert await desk.where() == WAITS and hub.writes() == []
    await desk.close()
    desk = await Desk(desk.base, hub, new=False).open()
    await desk.settle()
    assert await desk.where() == ("answered", None, "published", None)
    assert desk.refs() == {shown["head"]["branch"]: shown["commit"]}
    assert sorted(desk.sent()) == ["forks", "issues", "pulls"]


@pytest.mark.parametrize("how", [NO_TABLE, SWITCHED_OFF])
@pytest.mark.usefixtures("desks_are_closed")
async def test_a_stop_ends_an_approved_change_at_once(
    tmp_path: Path, hub: FakeGitHub, how: str
) -> None:
    desk = await Desk(tmp_path, hub).open()
    await desk.ask()
    await desk.approve()
    desk = await _switched_off(desk, how)
    await desk.round()
    stopped = await call("work.stop", {"ticketId": (await desk.ticket())["ticket_id"]})
    assert stopped.payload["stopped"]
    hub.tick(REPLY_MAX_AGE_S)
    await desk.settle()
    assert await desk.where() == ("stopped", None, "discarded", None)
    assert (hub.writes(), desk.refs()) == ([], {})
