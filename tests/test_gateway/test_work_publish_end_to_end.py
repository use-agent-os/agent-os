"""From a comment to a draft pull request and its update, through the real turn runner.

As in ``test_work_change_run.py``: the runner, the tools, the sessions, git and the database
are the real ones, and the service's own loops do the work. The model follows a script and
GitHub is in memory. What can go wrong on the way is in ``test_work_publish.py``.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import work_wiring
from agentos.work.change import with_pull_link
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_work_change import approval, call
from tests.test_gateway.test_work_end_to_end import (  # noqa: F401
    ALICE,
    ANSWER,
    home,
    nothing_left_open,
)
from tests.test_gateway.work_change_rig import FORM, SAID, WRITE, ChangeGateway
from tests.test_work.git_rig import NEEDS_GIT, git

pytestmark = NEEDS_GIT


@pytest.fixture
async def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ChangeGateway]:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "agentos"))
    monkeypatch.setattr(work_wiring, "POST_CHECK_S", 0.01)
    monkeypatch.setattr(work_wiring, "IDLE_CHECK_S", 0.05)
    hub = FakeGitHub()
    hub.thread(7, "Serve on another port")
    opened = await ChangeGateway(tmp_path, hub).open()
    shutil.rmtree(opened.place.fork)  # GitHub makes it, when it is asked to
    hub.serve(opened.place.remotes)

    async def _nap(_seconds: float) -> None:
        return None

    opened.service.publisher._sleep = _nap
    await opened.service.poll_once()  # the first read only sets where to start
    opened.service.poll_seconds = 0.02
    work_wiring.set_work_service(opened.service)
    await opened.service.start()
    yield opened
    work_wiring.set_work_service(None)
    await opened.close()


async def _until(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(30):
        while not await condition():
            await asyncio.sleep(0.01)


async def _is(gateway: ChangeGateway, stage: str, attempt: int) -> None:
    async def _there() -> bool:
        rows = await gateway.tickets()
        return bool(rows) and (rows[0]["stage"], rows[0]["attempt"]) == (stage, attempt)

    await _until(_there)


async def _approve(gateway: ChangeGateway) -> dict[str, Any]:
    (ticket,) = await gateway.tickets()
    named = {"ticketId": ticket["ticket_id"]}
    shown = (await call("work.change.get", named)).payload["change"]
    assert (await call("work.change.approve", approval(shown))).payload["approved"]
    return shown


async def test_a_comment_becomes_a_draft_and_a_later_one_its_update(
    gateway: ChangeGateway,
) -> None:
    hub, fork = gateway.hub, gateway.place.fork
    gateway.model.script = [WRITE, SAID]
    hub.say(7, ALICE, FORM)
    await _is(gateway, "needs_you", 1)
    assert hub.writes() == [] and not fork.exists()
    first = await _approve(gateway)
    await _is(gateway, "answered", 1)
    link = "https://github.invalid/acme/site/pull/8"
    assert gateway.replies() == [with_pull_link(first["reply"], link, updated=False)]

    # A question in between is answered, and changes nothing on the pull request.
    gateway.model.script = [ANSWER]
    hub.say(7, ALICE, "@helper-bot where is the port set?")
    await _is(gateway, "answered", 2)
    more = ("write_file", {"path": "src/more.py", "content": "MORE = 1\n"})
    gateway.model.script = [more, "I added src/more.py, which the issue asks for now."]
    hub.say(7, ALICE, "@helper-bot change: and one more")
    await _is(gateway, "needs_you", 3)
    branch = first["head"]["branch"]
    assert git("rev-parse", branch, cwd=fork).decode().strip() == first["commit"]
    second = await _approve(gateway)
    await _is(gateway, "answered", 3)

    (pull,) = hub.state["pulls"]
    assert (pull["draft"], pull["state"], pull["branch"]) == (True, "open", branch)
    log = git("log", "--format=%H", branch, "-3", cwd=fork).decode().split()
    assert log == [second["commit"], first["commit"], first["baseSha"]]
    assert gateway.replies()[2] == with_pull_link(second["reply"], link, updated=True)
    assert len(gateway.replies()) == 3 and gateway.replies()[1] == ANSWER
    heads = git("for-each-ref", "--format=%(refname:short)", cwd=gateway.place.upstream)
    assert heads.decode().split() == ["main"]
