"""An approved change becomes one branch, one draft and one reply, whatever happens meanwhile.

The service, the owner's calls, the stores, the outbox, the run and git are the real ones.
GitHub is in memory, over bare repositories on this disk.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import work_wiring
from agentos.work.change import with_pull_link
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_work_change import _surface  # noqa: F401
from tests.test_gateway.test_work_service import home  # noqa: F401
from tests.test_gateway.work_publish_rig import FORK, LINK, OPEN, Desk
from tests.test_work.git_rig import NEEDS_GIT

pytestmark = NEEDS_GIT


@pytest.fixture(autouse=True)
async def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> AsyncIterator[Path]:  # noqa: F811
    folder = tmp_path / "agentos"
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(folder))
    yield folder
    work_wiring.set_work_service(None)
    for left in list(OPEN):
        await left.close()


@pytest.fixture
def hub() -> FakeGitHub:
    github = FakeGitHub()
    github.thread(7, "Serve on another port")
    return github


@pytest.fixture
async def desk(tmp_path: Path, hub: FakeGitHub) -> Desk:
    return await Desk(tmp_path, hub).open()


async def test_an_approved_change_becomes_a_branch_a_draft_and_a_reply(desk: Desk) -> None:
    ready = await desk.ask()
    assert ready["state"] == "ready", ready["state_reason"]
    await desk.settle()
    assert desk.hub.writes() == [] and desk.hub.state["forks"] == {}
    shown = await desk.approve()
    await desk.settle()
    row = await desk.change()
    print(await desk.where(), (await desk.delivery())["last_error"])
    assert await desk.where() == ("answered", None, "published", None)
    assert desk.refs() == {row["branch"]: shown["commit"]}
    assert desk.replies() == [with_pull_link(shown["reply"], LINK, updated=False)]
    assert desk.sent() == ["forks", "pulls", "issues"]
    assert desk.hub.state["forks"].keys() == {FORK}
