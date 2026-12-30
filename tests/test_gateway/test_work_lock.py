"""With ``CHANGES_AVAILABLE`` off, ``[work.change]`` changes nothing, whatever it says.

One conversation full of requests for a change goes through a whole gateway: once with the
table filled in and switched on, once without it, as a gateway had it before there was one.
Each entry point is compared on its own, and held to what a gateway did then. The turn
runner, the tools, the sessions and the database are the real ones.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import work_wiring
from agentos.work.change import CHANGES_AVAILABLE
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_work_change import READS, WRITES, _surface, call  # noqa: F401
from tests.test_gateway.test_work_end_to_end import (  # noqa: F401
    ALICE,
    ANSWER,
    home,
    nothing_left_open,
)
from tests.test_gateway.work_change_rig import FORM, ChangeGateway
from tests.test_work.git_rig import NEEDS_GIT

pytestmark = NEEDS_GIT

MALLORY = 2
#: The day and the hour are part of what the model is sent.
_TIME = re.compile(r"\d{4}-\d\d-\d\dT[\d:.+-]+( \w{3} [\w/]+)?")


class _Told:
    """What the console is told, one by one: the frames group them by time."""

    def __init__(self) -> None:
        self.reasons: list[str] = []

    def __call__(self, reason: str) -> None:
        self.reasons.append(reason)

    def close(self) -> None:
        return None


async def _life(path: Path, *, configured: bool) -> dict[str, Any]:
    """What one gateway did, by entry point."""
    path.mkdir()
    hub = FakeGitHub()
    hub.thread(7, "Serve on another port")
    hub.thread(9, "A pull request", pull=True)
    gateway = ChangeGateway(path, hub, max_runs_per_day=1)
    if not configured:
        gateway.config.work.change = type(gateway.config.work.change)()
    gateway.available = CHANGES_AVAILABLE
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
    await gateway.settle()  # what was written before the first read is not answered

    for number, user, text in (
        (7, ALICE, FORM),
        (7, MALLORY, FORM),
        (7, ALICE, "@helper-bot, change: and the host"),
        (8, ALICE, "@helper-bot where is it?"),
        (9, ALICE, FORM),
    ):
        hub.say(number, user, text)
    await gateway.settle()
    hub.say(7, ALICE, FORM)
    hub.say(8, ALICE, "thanks")
    await gateway.settle()
    await service.publish_waiting()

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
            loops,
            await _rows("work_replies"),
            [row[:4] for row in await _rows("turn_deliveries")],
            [said["body"] for said in hub.in_thread(7, 900) + hub.in_thread(9, 900)],
            service.publisher,
        ],
        "rpc": [answers, listed],
        "events": told.reasons,
        "status": {name: value for name, value in status.items() if name != "change"},
        "machine": [
            service.change_runs,
            service.repository,
            gateway.stand.probed,
            await _rows("work_changes"),
            [folder.name for folder in path.rglob("work") if folder.is_dir()],
        ],
        # The one difference there is.
        "said": (status["change"], held),
    }
    await gateway.close()
    text = json.dumps(seen, default=repr, sort_keys=True).replace(str(path), "HERE")
    return dict(json.loads(_TIME.sub("NOW", text)))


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
    loops, replies, deliveries, posted, publisher = seen
    assert loops == ["work-poll", "work-run", "work-post"] and publisher is None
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
    assert seen == [None, None, 0, [], []]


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
async def test_a_filled_in_table_changes_nothing_at(
    tmp_path: Path, entry: str, as_before: Callable[[Any], None]
) -> None:
    configured = await _life(tmp_path / "with", configured=True)
    without = await _life(tmp_path / "none", configured=False)
    as_before(without[entry])
    assert configured[entry] == without[entry]


async def test_the_table_is_answered_for_and_that_is_all(tmp_path: Path) -> None:
    assert CHANGES_AVAILABLE is False
    configured = await _life(tmp_path / "with", configured=True)
    without = await _life(tmp_path / "none", configured=False)
    assert configured["said"] == [
        {"state": "blocked", "reason": "not_available"},
        {"reason": "not_available"},
    ]
    assert without["said"] == [{"state": "off", "reason": "disabled"}, {"reason": "disabled"}]
