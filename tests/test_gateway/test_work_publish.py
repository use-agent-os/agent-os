"""An approved change becomes one branch, one draft and one reply, whatever happens meanwhile.

The service, the owner's calls, the stores, the outbox, the run and git are the real ones.
GitHub is in memory, over bare repositories on this disk.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.gateway import work_wiring
from agentos.gateway.work_wiring import REPLY_MAX_AGE_S
from agentos.work import publish, repository
from agentos.work.change import approval_digest, with_pull_link
from agentos.work.github import RATE_LIMITED, GitHubError
from agentos.work.repository import Repository, RepositoryError, gh_login
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_work_change import _surface, approval, call  # noqa: F401
from tests.test_gateway.test_work_service import AGENT, ALICE, home  # noqa: F401
from tests.test_gateway.work_publish_rig import (
    FIRST,
    FORK,
    LINK,
    NEXT,
    OPEN,
    SAID,
    WRITES,
    Desk,
)
from tests.test_work.git_rig import NEEDS_GIT, REPO, GitServer, git, read_back

pytestmark = NEEDS_GIT

MORE = "@helper-bot change: and one more"
WAITS = ("replying", None, "approved", None)
DONE = ("answered", None, "published", None)
OVER = ("needs_you", "publish_not_done", "ready", "publish_not_done")


@pytest.fixture(autouse=True)
async def state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    home: Path,  # noqa: F811
) -> AsyncIterator[Path]:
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


async def _next(desk: Desk, **settings: Any) -> Desk:
    """The process after *desk*, on what that one left."""
    return await Desk(desk.base, desk.hub, new=False, **settings).open()


async def _published(desk: Desk) -> dict[str, Any]:
    """A first version that went all the way."""
    await desk.ask()
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE
    return shown


def _pulls(desk: Desk) -> list[dict[str, Any]]:
    return list(desk.hub.state["pulls"])


async def _one_of_each(desk: Desk, shown: dict[str, Any]) -> None:
    """One fork, one branch at the approved commit, one draft, one reply with its link."""
    assert await desk.where() == DONE
    assert list(desk.hub.state["forks"]) == [FORK]
    assert desk.refs() == {shown["head"]["branch"]: shown["commit"]}
    (pull,) = _pulls(desk)
    assert (pull["draft"], pull["state"], pull["user"]) == (True, "open", AGENT)
    link = with_pull_link(shown["reply"], LINK, updated=False)
    assert desk.replies() == [link]
    assert desk.refs(REPO) == {} and sorted(desk.sent()) == ["forks", "issues", "pulls"]


# ── the whole way ────────────────────────────────────────────────────────────


async def test_nothing_is_written_before_the_approval_and_after_it_what_was_shown(
    desk: Desk,
) -> None:
    ready = await desk.ask()
    await desk.settle()
    assert (ready["state"], desk.hub.writes()) == ("ready", [])
    assert desk.hub.state["forks"] == {} and not desk.place.fork.exists()
    assert (await desk.shown())["pull"] is None

    shown = await desk.approve()
    assert desk.hub.writes() == []
    await desk.round()
    await _one_of_each(desk, shown)
    assert tuple(desk.trace) == FIRST
    (fork, draft, _reply) = [body for _path, body in desk.hub.writes()]
    assert fork == {"default_branch_only": True}
    assert draft == {
        "head": f"helper-bot:{shown['head']['branch']}",
        "base": "main",
        "title": shown["title"],
        "body": shown["body"],
        "draft": True,
        "maintainer_can_modify": False,
    }
    after = await desk.shown()
    assert (after["state"], after["pull"]) == ("published", {"number": 8, "url": LINK})
    assert after["head"]["repo"] == "site" and after["pushedAt"] is not None
    assert {"changes", "tickets"} <= set(desk.reasons)
    # Nothing is left to do, for this process or the next.
    for later in (desk, await _next(desk)):
        await later.settle()
    await _one_of_each(desk, shown)


async def test_the_pushed_commit_is_the_shown_lines_on_the_shown_base(desk: Desk) -> None:
    files = {
        "src/app.py": "PORT = 8080\n",
        "docs/new.md": "no end of line",
        "README.md": "\x1b[1m\n",
    }
    await desk.ask(files=files)
    shown = await desk.approve()
    await desk.settle()
    bare = desk.place.remotes / f"{FORK}.git"
    assert git("rev-parse", f"{shown['commit']}^", cwd=bare).decode().strip() == shown["baseSha"]
    lines = [
        (await desk.owner("work.change.diff", attempt=1, path=file["path"]))["text"]
        for file in shown["files"]
    ]
    index = {"GIT_INDEX_FILE": str(desk.base / "rebuilt")}
    git("read-tree", shown["baseSha"], cwd=desk.place.seed, env=index)
    patch = b"".join(map(read_back, lines))
    git("apply", "--cached", "--whitespace=nowarn", cwd=desk.place.seed, env=index, data=patch)
    rebuilt = git("write-tree", cwd=desk.place.seed, env=index)
    assert rebuilt == git("rev-parse", f"{shown['commit']}^{{tree}}", cwd=bare)
    message = git("log", "-1", "--format=%B", shown["commit"], cwd=bare).decode()
    assert message.strip() == shown["commitMessage"].strip()


async def test_the_draft_goes_into_the_branch_that_was_shown(desk: Desk) -> None:
    bare = desk.place.remotes / f"{REPO}.git"
    git("branch", "-m", "main", "trunk", cwd=bare)
    git("symbolic-ref", "HEAD", "refs/heads/trunk", cwd=bare)
    await desk.ask()
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and shown["baseBranch"] == "trunk"
    assert [pull["base"] for pull in _pulls(desk)] == ["trunk"]


async def test_a_later_request_updates_the_same_pull_request_after_an_approval_of_its_own(
    desk: Desk,
) -> None:
    first = await _published(desk)
    before = desk.hub.writes()
    second = await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    await desk.settle()
    # Shown as an update, and nothing of it is out.
    assert (second["state"], second["pull_number"]) == ("ready", 8)
    assert desk.hub.writes() == before and set(desk.refs().values()) == {first["commit"]}

    shown = await desk.approve()
    assert shown["commit"] != first["commit"] and shown["parentSha"] == first["commit"]
    await desk.round()
    assert await desk.where() == DONE and tuple(desk.trace) == NEXT
    assert desk.refs() == {first["head"]["branch"]: shown["commit"]}
    (pull,) = _pulls(desk)
    assert (pull["number"], pull["title"], pull["body"]) == (8, first["title"], first["body"])
    assert desk.replies()[1:] == [with_pull_link(shown["reply"], LINK, updated=True)]
    assert desk.sent() == ["forks", "pulls", "issues", "issues"]


async def test_a_pull_request_that_follows_the_push_late_is_no_trouble(desk: Desk) -> None:
    first = await _published(desk)
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    shown = await desk.approve()
    real, late = desk.hub.branch, [True]
    desk.hub.branch = lambda repo, branch: first["commit"] if late else real(repo, branch)
    await desk.round()
    assert await desk.where() == WAITS  # and the ticket names no error
    assert (await desk.delivery())["last_error"] == "pull_not_updated"
    assert (await desk.shown())["pushedAt"] is not None
    late.clear()
    await desk.settle()
    assert await desk.where() == DONE
    assert set(desk.refs().values()) == {shown["commit"]} and len(desk.replies()) == 2


async def test_a_discarded_change_leaves_nothing_on_github(desk: Desk) -> None:
    await desk.ask()
    await desk.owner("work.change.discard", attempt=1)
    await desk.service.run_waiting()
    await desk.settle()
    assert await desk.where() == ("answered", "change_discarded", "discarded", None)
    assert desk.hub.writes() == [] and desk.trace.count("upstream") == 0
    assert list(desk.service.change_runs.trees.glob("*")) == []


# ── the process dies ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("at", range(len(FIRST)), ids=lambda at: f"{at}-{FIRST[at]}")
async def test_a_process_that_dies_anywhere_is_followed_by_one_that_finishes(
    desk: Desk, at: int, after: bool
) -> None:
    """It stops for good, and another one starts on the database and on what GitHub has."""
    await desk.ask()
    shown = await desk.approve()
    dead = await desk.reach(at, after=after)
    another = await _next(desk)
    await another.round()  # at once: it does not wait for what the dead one held
    dead.cancel()
    await _one_of_each(another, shown)
    assert (await another.shown())["pushedAt"] is not None


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("at", ["pull", "push", "note_pushed", "published", "post_reply"])
async def test_the_same_for_an_update(desk: Desk, at: str, after: bool) -> None:
    await _published(desk)
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    shown = await desk.approve()
    dead = await desk.reach(at, after=after)
    another = await _next(desk)
    await another.settle()
    dead.cancel()
    assert await another.where() == DONE
    assert set(another.refs().values()) == {shown["commit"]}
    assert len(_pulls(another)) == 1 and len(another.replies()) == 2


async def test_a_draft_that_github_lists_late_is_not_given_back(desk: Desk) -> None:
    """The answer about it was lost, the list does not have it yet, and a second is refused."""
    await desk.ask()
    shown = await desk.approve()
    (await desk.reach("create_pull", after=True)).cancel()
    another = await _next(desk)
    _answers(another, "/pulls$", NOTHING_LISTED, "GET")

    async def _listed() -> None:
        another.hub.before = lambda _args: None

    another.cut("create_pull", _listed)
    await another.round()
    assert await another.where() == DONE and another.sent().count("pulls") == 2
    assert len(_pulls(another)) == 1 and set(another.refs().values()) == {shown["commit"]}


async def test_an_approval_right_before_the_process_ends_is_not_lost(desk: Desk) -> None:
    """Nor is it for almost seven days without a gateway."""
    await desk.ask()
    shown = await desk.approve()
    desk.hub.tick(REPLY_MAX_AGE_S - 60)
    another = await _next(desk)
    await another.settle()
    await _one_of_each(another, shown)


@pytest.mark.parametrize("at", range(len(FIRST)), ids=lambda at: f"{at}-{FIRST[at]}")
async def test_a_shutdown_anywhere_is_followed_by_a_process_that_goes_on_at_once(
    desk: Desk, at: int
) -> None:
    await desk.ask()
    shown = await desk.approve()
    running = await desk.reach(at)
    desk.service._tasks = [running]  # as the loop, which is what a shutdown ends
    async with asyncio.timeout(10):
        await desk.service.close()
    assert running.cancelled()
    another = await _next(desk)
    await another.round()  # no hold and no pause to wait for
    await _one_of_each(another, shown)


# ── the owner stops the ticket ───────────────────────────────────────────────


@pytest.mark.parametrize("at", range(len(FIRST)), ids=lambda at: f"{at}-{FIRST[at]}")
async def test_a_stop_ends_it_and_what_is_public_by_then_is_on_record(desk: Desk, at: int) -> None:
    """The owner presses Stop while that call is under way."""
    await desk.ask()
    shown = await desk.approve()
    told: list[int] = []

    async def _stop() -> None:
        assert (await desk.owner("work.stop"))["stopped"]
        told.append(len(desk.reasons))

    desk.cut(at, _stop)
    await desk.settle()
    seen = await desk.shown()
    out, name = desk.sent(), FIRST[at]
    # What was under way is finished, and nothing is written after it.
    written = [WRITES[call] for call in FIRST[: at + 1] if call in WRITES]
    assert out == written
    assert (seen["pushedAt"] is not None) == bool(desk.refs())
    assert (seen["pull"] is not None) == bool(_pulls(desk))
    assert bool(desk.refs()) == ("push" in FIRST[: at + 1])
    past = "published" in FIRST[:at]
    assert seen["state"] == ("published" if past else "discarded")
    assert (await desk.ticket())["stage"] == "stopped"
    if seen["pull"]:
        assert seen["pull"] == {"number": 8, "url": LINK} and shown["pull"] is None
    if name in ("push", "note_pushed", "create_pull", "published"):
        assert "changes" in desk.reasons[told[0] :]
    assert (await desk.delivery())["state"] == ("delivered" if past else "dropped")
    calls = len(desk.hub.calls)
    await desk.settle()
    assert len(desk.hub.calls) == calls


@pytest.mark.parametrize("at", ["note_pushed", "published"])
async def test_a_stop_after_a_crash_still_learns_what_is_public(desk: Desk, at: str) -> None:
    """The process died with it unknown, and the owner stops the ticket before the next look."""
    await desk.ask()
    await desk.approve()
    dead = await desk.reach(at)
    another = await _next(desk)
    before = await another.shown()
    assert before["pull"] is None and (before["pushedAt"] is None) == (at == "note_pushed")
    await another.owner("work.stop")
    back = _other_login(another)
    await another.settle()  # another account cannot tell, and that is no answer
    assert (await another.shown())["pushedAt"] == before["pushedAt"]
    assert (await another.delivery())["state"] == "pending"
    back()
    if at == "note_pushed":  # anybody can open one from a public branch: that one is not ours
        another.hub.open_pull(ALICE, f"helper-bot:{before['head']['branch']}")
    await another.settle()
    dead.cancel()
    seen = await another.shown()
    assert seen["state"] == "discarded" and seen["pushedAt"] is not None
    assert (seen["pull"] is not None) == (at == "published")
    assert another.sent() == ["forks", "pulls"][: 1 + (at == "published")]
    assert "changes" in another.reasons and another.replies() == []


async def test_a_draft_that_a_stop_overtook_is_on_record_when_github_lists_it_late(
    desk: Desk,
) -> None:
    await desk.ask()
    await desk.approve()

    async def _stop() -> None:
        await desk.owner("work.stop")
        _answers(desk, "/pulls$", NOTHING_LISTED, "GET")

    desk.cut("create_pull", _stop)
    await desk.settle()
    seen = await desk.shown()
    assert (seen["state"], seen["pull"]) == ("discarded", {"number": 8, "url": LINK})
    assert len(_pulls(desk)) == 1 and desk.replies() == []
    assert (await desk.delivery())["reason"] == "not_owed"

    # The ticket is over. What is asked next is another one, with a draft of its own.
    desk.hub.before = lambda _args: None
    await desk.ask(files={"src/more.py": "MORE = 1\n"})
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and shown["pull"] is None
    assert len(_pulls(desk)) == 2 and desk.replies()[0].startswith("Opened a draft")


async def test_nothing_is_asked_about_a_stopped_ticket_of_another_repository(desk: Desk) -> None:
    """The one that is configured has no fork of ours, which says nothing about the other."""
    await desk.ask()
    await desk.approve()
    (await desk.reach("note_pushed")).cancel()
    desk.hub.state["repo"] = "acme/other"
    other = await _next(desk, github={"repo": "acme/other"})
    calls = len(desk.hub.calls)
    await other.ticket()
    await other.owner("work.stop")
    await other.settle()
    row = await other.delivery()
    assert (row["state"], row["last_error"]) == ("pending", "repository_changed")
    assert len(desk.hub.calls) == calls
    desk.hub.state["repo"] = REPO
    back = await _next(desk)
    await back.settle()
    seen = await back.shown()
    assert seen["state"] == "discarded" and seen["pushedAt"] is not None


# ── the setup changes meanwhile ──────────────────────────────────────────────


def _config_edited(desk: Desk) -> Callable[[], None]:
    desk.config.work.change.max_diff_kb = 16
    return lambda: setattr(desk.config.work.change, "max_diff_kb", 256)


def _safe_mode(desk: Desk) -> Callable[[], None]:
    desk.service._safe_mode_active = lambda: True
    return lambda: setattr(desk.service, "_safe_mode_active", lambda: False)


def _tools_reduced(desk: Desk) -> Callable[[], None]:
    """Holds changes alone."""
    desk.config.tools.deny = ["apply_patch"]
    return lambda: setattr(desk.config.tools, "deny", [])


def _other_login(desk: Desk) -> Callable[[], None]:
    desk.hub.state["signed_in"] = ALICE
    return lambda: desk.hub.state.update(signed_in=AGENT)


@pytest.mark.parametrize("at", ["upstream", "create_fork", "push", "note_pushed", "pulls"])
@pytest.mark.parametrize("what", [_config_edited, _safe_mode, _tools_reduced, _other_login])
async def test_a_setup_that_changes_ends_the_try_at_the_next_step(
    desk: Desk, what: Callable[[Desk], Callable[[], None]], at: str
) -> None:
    await desk.ask()
    shown = await desk.approve()
    back: list[Callable[[], None]] = []

    async def _change() -> None:
        back.append(what(desk))

    # The look right before the draft is the last one of its kind.
    place = len(FIRST) - 1 - FIRST[::-1].index(at) if at == "pulls" else FIRST.index(at)
    desk.cut(place, _change)
    await desk.settle()
    login = what is _other_login
    written = [WRITES[call] for call in FIRST[: place + 1] if call in WRITES]
    assert desk.sent() == written
    assert _pulls(desk) == [] and desk.replies() == []
    if login and at == "create_fork":
        assert desk.naps == []  # it is not ours, so nobody waits for it
    said = "account_mismatch" if login else None
    assert await desk.where() == ("replying", said, "approved", None)
    assert ((await desk.shown())["pushedAt"] is not None) == bool(desk.refs())
    back[0]()
    await desk.settle()
    assert await desk.where() == DONE
    assert set(desk.refs().values()) == {shown["commit"]}
    assert len(_pulls(desk)) == 1 and len(desk.replies()) == 1


async def test_a_hold_costs_no_try(desk: Desk) -> None:
    """So it goes on right after it, and not after the pause that follows a failure."""
    await desk.ask()
    shown = await desk.approve()
    back = _tools_reduced(desk)
    await desk.round()
    assert await desk.where() == WAITS and desk.hub.writes() == []
    back()
    await desk.round()
    await _one_of_each(desk, shown)


@pytest.mark.parametrize("at", range(FIRST.index("stage_reply")))
async def test_a_permission_that_is_taken_away_ends_it_without_a_false_word(
    desk: Desk, at: int
) -> None:
    """From that call on, GitHub refuses everything but saying who asks."""
    await desk.ask()
    shown = await desk.approve()

    async def _taken_away() -> None:
        desk.hub.before = lambda args: None if "user" in args else _says(403, "Forbidden")
        desk.place.fork.exists() and desk.place.fork.chmod(0)

    desk.cut(at, _taken_away)
    await desk.settle()
    desk.place.fork.exists() and desk.place.fork.chmod(0o755)
    stage, reason, state, _why = await desk.where()
    seen = await desk.shown()
    if stage == "needs_you":  # a write was refused
        assert (reason, state) in {("publish_fork_refused", "ready"), ("publish_refused", "ready")}
    elif state == "approved":  # a look was refused, and it is tried again
        assert (stage, reason) in {
            ("replying", "forbidden (HTTP 403)"),
            ("replying", "push_failed"),
        }
    else:
        assert at == FIRST.index("published") and state == "published"
    assert (seen["pushedAt"] is not None) == bool(desk.refs())
    assert (seen["pull"] is not None) == bool(_pulls(desk))

    desk.hub.before = lambda _args: None
    if stage == "needs_you":
        await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE
    assert set(desk.refs().values()) == {shown["commit"]}
    assert len(_pulls(desk)) == 1 and len(desk.replies()) == 1


async def test_a_draft_opened_by_the_wrong_login_is_not_taken_for_ours(desk: Desk) -> None:
    """The login changes in the very moment it is opened."""
    await desk.ask()
    await desk.approve()
    back: list[Callable[[], None]] = []

    async def _change() -> None:
        back.append(_other_login(desk))

    desk.cut("create_pull", _change)
    await desk.round()
    assert await desk.where() == ("replying", "account_mismatch", "approved", None)
    back[0]()
    await desk.settle()
    # GitHub has one pull request for a branch, and that one is somebody else's.
    assert await desk.where() == ("needs_you", "publish_refused", "ready", "publish_refused")
    assert [pull["user"] for pull in _pulls(desk)] == [ALICE] and desk.replies() == []


async def test_a_change_of_another_repository_waits_until_its_own_is_configured_again(
    desk: Desk,
) -> None:
    await desk.ask()
    shown = await desk.approve()
    other = await _next(desk, github={"repo": "acme/other"})
    calls = len(other.hub.calls)
    await other.settle()
    assert await other.where() == ("replying", "repository_changed", "approved", None)
    assert len(other.hub.calls) == calls
    back = await _next(desk)
    await back.settle()
    await _one_of_each(back, shown)


async def test_a_change_of_an_agent_that_was_replaced_is_not_published(desk: Desk) -> None:
    await desk.ask()
    await desk.approve()
    async with desk.storage.transaction() as conn:
        await conn.execute("UPDATE work_tickets SET agent_id = 'the-one-before'")
    other = await _next(desk)
    await other.service.publish_waiting()  # before anything else had its turn
    assert await other.where() == ("stopped", "agent_changed", "discarded", None)
    assert other.hub.writes() == [] and other.refs() == {}


# ── only what was approved ───────────────────────────────────────────────────

OTHER = "f" * 40
TAMPERED = {
    "title": "'Something else'",
    "body": "'Something else'",
    "reply": "'Something else'",
    "commit_message": "'Something else'",
    "commit_sha": f"'{OTHER}'",
    "parent_sha": f"'{OTHER}'",
    "base_branch": "'release'",
    "branch": "'agentos/issue-7-other'",
    "head_owner_id": "1",
    "pull_number": "3",
    "check_output": "'all passed'",
    "check_json": "'[]'",
}


async def _tamper(desk: Desk, set_to: str) -> None:
    async with desk.storage.transaction() as conn:
        await conn.execute(f"UPDATE work_changes SET {set_to} WHERE state = 'approved'")


@pytest.mark.parametrize("column", list(TAMPERED))
async def test_a_row_that_was_changed_after_the_approval_is_not_published(
    desk: Desk, column: str
) -> None:
    await desk.ask()
    await desk.approve()
    await _tamper(desk, f"{column} = {TAMPERED[column]}")
    with capture_logs() as logs:
        await desk.settle()
    why = "publish_not_as_approved"
    assert await desk.where() == ("needs_you", why, "ready", why)
    assert desk.hub.writes() == [] and desk.refs() == {}
    (line,) = [line for line in logs if line["event"] == "work.change_not_published"]
    assert (line["reason"], line["error"]) == (why, "other_terms")


@pytest.mark.parametrize("how", ["the digest too", "during the push"])
async def test_the_approval_counts_and_not_the_name_the_row_gives_itself(
    desk: Desk, how: str
) -> None:
    await desk.ask()
    await desk.approve()

    async def _change() -> None:
        await _tamper(desk, "title = 'Something else'")
        if how == "the digest too":
            digest = approval_digest(await desk.change())
            await _tamper(desk, f"digest = '{digest}'")

    if how == "during the push":
        desk.cut("push", _change)
    else:
        await _change()
    await desk.settle()
    assert (await desk.where())[1] == "publish_not_as_approved" and _pulls(desk) == []


async def _another_version(desk: Desk) -> dict[str, Any]:
    """What the text says to do: ask for changes, and approve what comes of it."""
    desk.turns = [({"src/another.py": "ANOTHER = 1\n"}, SAID)]
    attempt = (await desk.change())["attempt"]
    await desk.owner("work.change.revise", attempt=attempt, note="once more, please")
    await desk.service.run_waiting()
    assert (await desk.change())["state"] == "ready", (await desk.change())["state_reason"]
    shown = await desk.approve()
    await desk.settle()
    return shown


@pytest.mark.parametrize("column", ["title", "head_owner_id", "check_output"])
async def test_asking_for_changes_leads_on_from_a_row_that_was_changed(
    desk: Desk, column: str
) -> None:
    await desk.ask()
    await desk.approve()
    await _tamper(desk, f"{column} = {TAMPERED[column]}")
    await desk.settle()
    shown = (await desk.shown())["approvalDigest"]
    assert shown is None  # approving it again is not even offered
    await _one_of_each(desk, await _another_version(desk))


@pytest.mark.parametrize("pushed", [False, True])
async def test_asking_for_changes_leads_on_with_another_account(desk: Desk, pushed: bool) -> None:
    await desk.ask()
    first = await desk.approve()
    if pushed:
        (await desk.reach("create_pull")).cancel()
    desk.hub.state["users"]["901"] = {"login": "helper-two", "type": "User"}
    desk.hub.state["signed_in"] = 901
    other = await _next(desk, github={"account_id": 901})
    with capture_logs() as logs:
        await other.settle()
    why = "publish_not_as_approved"
    assert await other.where() == ("needs_you", why, "ready", why)
    assert [line["error"] for line in logs if line["event"] == "work.change_not_published"] == [
        "other_account"
    ]
    assert other.refs("helper-two/site") == {}
    # Approving the same version again ends the same way.
    await other.approve()
    await other.settle()
    assert (await other.where())[1] == why

    shown = await _another_version(other)
    assert await other.where() == DONE
    assert other.refs("helper-two/site") == {shown["head"]["branch"]: shown["commit"]}
    assert shown["parentSha"] == (first["commit"] if pushed else first["baseSha"])
    assert [pull["user"] for pull in _pulls(other)] == [901]


@pytest.mark.parametrize("cause", ["the account", "the fork is gone"])
async def test_a_pull_request_that_cannot_be_updated_needs_another_ticket(
    desk: Desk, cause: str
) -> None:
    """Every later version of the ticket belongs to it, so another version does not help."""
    await _published(desk)
    if cause == "the account":
        desk.hub.state["users"]["901"] = {"login": "helper-two", "type": "User"}
        desk.hub.state["signed_in"] = 901
        desk = await _next(desk, github={"account_id": 901})
    else:
        desk.hub.state["forks"].clear()
        _pulls(desk)[0]["head_repo"] = None
        shutil.rmtree(desk.place.fork)
    before = desk.hub.writes()
    desk.turns = []  # no turn is paid for: one would fail
    await desk.ask(MORE)
    why = "change_pull_unusable"
    assert await desk.where() == ("needs_you", why, "failed", why)
    assert desk.hub.writes() == before  # not even a fork

    # What the text says then: stop the ticket, and ask again.
    await desk.owner("work.stop")
    shown = await desk.ask(files={"src/more.py": "MORE = 2\n"})
    assert shown["pull_number"] is None
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and len(_pulls(desk)) == 2


async def test_a_fork_that_is_deleted_after_the_approval_ends_the_publication(desk: Desk) -> None:
    await _published(desk)
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    await desk.approve()
    desk.hub.state["forks"].clear()
    _pulls(desk)[0]["head_repo"] = None
    shutil.rmtree(desk.place.fork)
    before = desk.hub.writes()
    with capture_logs() as logs:
        await desk.settle()
    why = "publish_not_as_approved"
    assert await desk.where() == ("needs_you", why, "ready", why)
    assert "other_pull_request" in [line.get("error") for line in logs]
    assert desk.hub.writes() == before  # not even a fork


async def test_a_known_number_from_another_branch_is_not_the_approved_one(desk: Desk) -> None:
    await _published(desk)
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    await desk.approve()
    before = desk.refs()
    _pulls(desk)[0]["branch"] = "agentos/issue-9-other"
    await desk.settle()
    assert (await desk.where())[1] == "publish_not_as_approved" and desk.refs() == before


async def test_the_former_account_goes_on_with_its_pull_request(desk: Desk) -> None:
    await _published(desk)
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    shown = await desk.approve()
    desk.hub.state["users"]["901"] = {"login": "helper-two", "type": "User"}
    desk.hub.state["signed_in"] = 901
    other = await _next(desk, github={"account_id": 901})
    await other.settle()
    assert (await other.where())[1] == "publish_not_as_approved"
    desk.hub.state["signed_in"] = AGENT
    back = await _next(desk)
    await back.approve()
    await back.settle()
    assert await back.where() == DONE and set(back.refs().values()) == {shown["commit"]}


# ── two decisions at once ────────────────────────────────────────────────────


@pytest.mark.parametrize("rival", ["approve", "discard", "revise", "stop"])
async def test_of_two_decisions_at_once_one_counts(desk: Desk, rival: str) -> None:
    await desk.ask()
    shown = await desk.shown()
    named = {"ticketId": desk.ticket_id, "attempt": 1}
    second = {
        "approve": ("work.change.approve", approval(shown)),
        "discard": ("work.change.discard", named),
        "revise": ("work.change.revise", {**named, "note": "shorter"}),
        "stop": ("work.stop", {"ticketId": desk.ticket_id}),
    }[rival]
    answers, *_rounds = await asyncio.gather(
        asyncio.gather(call("work.change.approve", approval(shown)), call(*second)),
        desk.round(),
        desk.round(),
    )
    await desk.settle()
    approved = [bool(answer.payload and answer.payload.get("approved")) for answer in answers]
    assert approved.count(True) <= 1
    if rival == "stop":
        seen = await desk.shown()
        assert (await desk.ticket())["stage"] == "stopped"
        assert (seen["pushedAt"] is not None) == bool(desk.refs())
        assert (seen["pull"] is not None) == bool(_pulls(desk))
    elif any(approved):
        await _one_of_each(desk, shown)
    else:
        assert rival != "approve" and answers[1].error is None
        assert desk.hub.writes() == [] and desk.refs() == {}


# ── a refusal for good ───────────────────────────────────────────────────────


def _says(status: int, message: str, **more: Any) -> tuple[int, bytes, bytes]:
    """What ``gh`` prints for GitHub's no."""
    said = json.dumps({"message": message, "documentation_url": "x", **more}).encode()
    head = f"HTTP/2.0 {status} X\nContent-Type: application/json\r\n\r\n".encode()
    return 1, head + said, f"gh: {message} (HTTP {status})".encode()


def _answers(desk: Desk, path: str, answer: tuple[int, bytes, bytes], method: str = "POST") -> None:
    """GitHub answers every *method* on *path* like that, until ``before`` is taken back."""

    def _before(args: list[str]) -> tuple[int, bytes, bytes] | None:
        asked = args[args.index("--method") + 1] if "--method" in args else "GRAPHQL"
        named = any(re.search(path, arg) for arg in args)
        return answer if asked == method and named else None

    desk.hub.before = _before


#: The list of pull requests before it has a new one.
NOTHING_LISTED = (0, b"HTTP/2.0 200 OK\r\n\r\n[]", b"")

REFUSALS = [
    ("/forks$", 403, "Forking is disabled for this repository", "publish_fork_refused"),
    ("/forks$", 403, "Resource not accessible by personal access token", "publish_fork_refused"),
    ("/forks$", 403, "The repository contains no Git content", "publish_fork_refused"),
    ("/forks$", 404, "Not Found", "publish_fork_refused"),
    ("/forks$", 422, "Validation Failed", "publish_fork_refused"),
    ("/pulls$", 403, "Repository was archived so is read-only.", "publish_refused"),
    ("/pulls$", 403, "User is blocked", "publish_refused"),
    ("/pulls$", 403, "Resource not accessible by personal access token", "publish_refused"),
    ("/pulls$", 404, "Not Found", "publish_refused"),
    ("/pulls$", 410, "Pull requests are disabled for this repository", "publish_refused"),
    ("/pulls$", 422, "No commits between main and agentos/issue-7", "publish_refused"),
    ("/pulls$", 422, "Draft pull requests are not supported", "publish_refused"),
    ("/pulls$", 422, "Validation Failed", "publish_refused"),
]


async def _given_back(desk: Desk, reason: str, *, pushed: bool | None = None) -> None:
    """The change is the owner's again, its approval is void, and nothing goes on."""
    assert await desk.where() == ("needs_you", reason, "ready", reason)
    row = await desk.change()
    assert row["approved_digest"] is None and row["approved_at_ms"] is not None
    pushed = bool(desk.refs()) if pushed is None else pushed
    assert (row["pushed_at_ms"] is not None) == pushed
    assert (await desk.delivery())["reason"] == reason
    calls = len(desk.hub.calls)
    await desk.settle()
    assert len(desk.hub.calls) == calls


@pytest.mark.parametrize(
    ("path", "status", "message", "reason"),
    REFUSALS,
    ids=lambda value: str(value).strip("/$")[:40],
)
async def test_a_refusal_gives_the_change_back_and_a_new_approval_goes_on(
    desk: Desk, path: str, status: int, message: str, reason: str
) -> None:
    await desk.ask()
    shown = await desk.approve()
    _answers(desk, path, _says(status, f"{message} HOSTILE-WORDS"))
    with capture_logs() as logs:
        await desk.settle()
    await _given_back(desk, reason)
    assert "HOSTILE-WORDS" not in repr(logs) + repr(await desk.change()) + repr(await desk.ticket())
    assert bool(desk.refs()) == (path == "/pulls$") and _pulls(desk) == []

    desk.hub.before = lambda _args: None
    desk.hub.calls.clear()
    if path == "/pulls$":
        desk.hub.calls.append((["--method", "POST", "repos/acme/site/forks"], b"{}"))
    await desk.approve()
    await desk.settle()
    await _one_of_each(desk, shown)


async def test_a_push_that_is_declined_or_finds_another_commit_is_given_back(desk: Desk) -> None:
    await desk.ask()
    shown = await desk.approve()
    desk.hub.make_fork()
    hook = desk.place.fork / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho HOSTILE-WORDS >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with capture_logs() as logs:
        await desk.settle()
    await _given_back(desk, "publish_refused")
    assert "HOSTILE-WORDS" not in repr(logs)

    hook.unlink()
    base, branch = shown["baseSha"], shown["head"]["branch"]
    made = git("commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "x", cwd=desk.place.fork)
    git("update-ref", f"refs/heads/{branch}", made.decode().strip(), cwd=desk.place.fork)
    await desk.approve()
    await desk.settle()
    assert await desk.where() == (
        "needs_you",
        "publish_branch_moved",
        *["ready"],
        "publish_branch_moved",
    )
    assert desk.refs() == {branch: made.decode().strip()} and _pulls(desk) == []
    assert (await desk.shown())["pushedAt"] is None


async def test_a_workflow_file_the_login_may_not_bring_has_a_word_of_its_own(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change may not touch one: the repository's own newer ones come along."""
    said = "refusing to allow an OAuth App to create or update workflow `x.yml` without scope"
    call = Repository._call

    async def _no_scope(self: Repository, *args: str, **how: Any) -> Any:
        if args[0] == "push":
            answer = f"!\ta:b\t[remote rejected] ({said})\nDone\n"
            return repository._Done(1, answer.encode(), b"")
        return await call(self, *args, **how)

    await desk.ask()
    shown = await desk.approve()
    with capture_logs() as logs, monkeypatch.context() as patch:
        patch.setattr(Repository, "_call", _no_scope)
        await desk.settle()
    await _given_back(desk, "publish_workflow_refused")
    assert "OAuth" not in repr(logs)
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


@pytest.mark.parametrize("what", ["the repository", "the fork"])
async def test_nothing_is_sent_to_what_is_archived(desk: Desk, what: str) -> None:
    await desk.ask()
    await desk.approve()
    if what == "the fork":
        desk.hub.make_fork(archived=True)
    else:
        desk.hub.state["archived"] = True
    await desk.settle()
    await _given_back(desk, "publish_refused")
    assert desk.hub.writes() == [] and desk.refs() == {}


@pytest.mark.parametrize("known", [True, False])
async def test_a_closed_pull_request_is_neither_reopened_nor_replaced(
    desk: Desk, known: bool
) -> None:
    if known:
        await _published(desk)
        await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
        await desk.approve()
    else:
        # The answer about the draft was lost, and somebody closed it before the next try.
        await desk.ask()
        await desk.approve()
        (await desk.reach("published")).cancel()
        desk = await _next(desk)
    before, sent = desk.refs(), desk.hub.writes()
    _pulls(desk)[0]["state"] = "closed"
    await desk.settle()
    await _given_back(desk, "publish_pull_closed", pushed=not known)
    assert desk.refs() == before and desk.hub.writes() == sent
    # Opened again on GitHub, it is approved and updated.
    _pulls(desk)[0]["state"] = "open"
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and len(_pulls(desk)) == 1
    assert set(desk.refs().values()) == {shown["commit"]}


@pytest.mark.parametrize("fork", [False, True])
async def test_a_commit_that_is_gone_is_given_back(desk: Desk, fork: bool) -> None:
    await desk.ask()
    await desk.approve()
    if fork:
        desk.hub.make_fork()
    shutil.rmtree(desk.repository.git_dir)
    await desk.settle()
    await _given_back(desk, "change_commit_gone")
    assert desk.hub.writes() == []


async def test_a_commit_that_is_public_is_not_needed_here_any_more(desk: Desk) -> None:
    await desk.ask()
    shown = await desk.approve()
    (await desk.reach("note_pushed")).cancel()
    shutil.rmtree(desk.repository.git_dir)
    another = await _next(desk)
    await another.settle()
    await _one_of_each(another, shown)


# ── what may pass ────────────────────────────────────────────────────────────

LIMIT = _says(403, "You have exceeded a secondary rate limit")
PASSES = [
    ("/forks$", LIMIT, "rate_limited (HTTP 403)"),
    ("/pulls$", LIMIT, "rate_limited (HTTP 403)"),
    ("/pulls$", _says(429, "Too many requests"), "rate_limited (HTTP 429)"),
    ("/pulls$", _says(422, "was submitted too quickly"), "rate_limited (HTTP 422)"),
    ("/pulls$", _says(502, "Bad Gateway"), "unreachable (HTTP 502)"),
    ("/pulls$", (1, b"", b"error connecting to api.github.com"), "unreachable"),
    ("/pulls$", (4, b"", b"To get started, please run: gh auth login"), "not_signed_in"),
    ("/pulls$", (0, b"HTTP/2.0 200 OK\r\n\r\n[]", b""), "repository_moved"),
    ("/pulls$", (0, b"HTTP/2.0 200 OK\r\n\r\n{}", b""), "unexpected_answer"),
    ("GRAPHQL", (0, b"HTTP/2.0 200 OK\r\n\r\n{}", b""), "unexpected_answer"),
    ("GRAPHQL", _says(200, "x", errors=[{"type": "INTERNAL"}]), "unexpected_answer"),
    ("GRAPHQL", _says(200, "x", errors=[{"type": "FORBIDDEN"}]), "forbidden"),
    ("GET", _says(403, "Forbidden"), "forbidden (HTTP 403)"),
    ("GET", _says(404, "Not Found"), "not_found (HTTP 404)"),
]


@pytest.mark.parametrize(
    ("path", "answer", "said"), PASSES, ids=[f"{p[0]}-{p[2]}-{i}" for i, p in enumerate(PASSES)]
)
async def test_trouble_that_may_pass_is_named_and_tried_again(
    desk: Desk, path: str, answer: tuple[int, bytes, bytes], said: str
) -> None:
    await desk.ask()
    shown = await desk.approve()
    if path == "GRAPHQL":
        _answers(desk, "graphql", answer, "GRAPHQL")
    elif path == "GET":
        _answers(desk, "/pulls$", answer, "GET")
    else:
        _answers(desk, path, answer)
    await desk.round()
    assert await desk.where() == ("replying", said, "approved", None)
    assert "HOSTILE" not in str((await desk.delivery())["last_error"])
    calls = len(desk.hub.calls)
    await desk.round()  # not before its pause is over
    assert len(desk.hub.calls) == calls
    desk.hub.before = lambda _args: None
    await desk.settle()
    assert await desk.where() == DONE
    assert set(desk.refs().values()) == {shown["commit"]}
    assert len(_pulls(desk)) == 1 and len(desk.replies()) == 1


async def test_a_pause_github_asks_for_holds_reads_and_posts_too(desk: Desk) -> None:
    await desk.ask()
    await desk.approve()
    status, out, err = LIMIT
    long = out.replace(b"\r\n\r\n", b"\r\nRetry-After: 900\r\n\r\n", 1)
    _answers(desk, "/pulls$", (status, long, err))
    await desk.round()
    assert desk.service._pause_left_s() == 900
    desk.hub.before = lambda _args: None
    desk.hub.tick(890)
    calls = len(desk.hub.calls)
    await desk.round()
    assert await desk.service.poll_once() == 10 and len(desk.hub.calls) == calls
    desk.hub.tick(10)
    await desk.round()
    assert await desk.where() == DONE


async def test_a_pause_holds_the_next_publication_of_the_same_round_too(desk: Desk) -> None:
    for number in (7, 8):
        await desk.ask(number=number)
        await desk.approve()
    desk.hub.calls.clear()
    _answers(desk, "graphql", LIMIT, "GRAPHQL")
    await desk.round()
    assert [args for args, _stdin in desk.hub.calls if "graphql" in args] == [desk.hub.calls[1][0]]
    desk.hub.before = lambda _args: None
    await desk.settle()
    assert len(_pulls(desk)) == 2 and len(desk.refs()) == 2
    assert desk.sent().count("forks") == 1


async def test_a_pause_that_begins_in_the_middle_ends_the_try(desk: Desk) -> None:
    """The loop that reads is told to pause while a commit is on its way."""
    await desk.ask()
    shown = await desk.approve()
    status, out, err = LIMIT
    long = out.replace(b"\r\n\r\n", b"\r\nRetry-After: 900\r\n\r\n", 1)
    seen: list[int] = []

    async def _read() -> None:
        _answers(desk, "issues/comments$", (status, long, err), "GET")
        await desk.service.poll_once()
        desk.hub.before = lambda _args: None
        desk.hub.tick(880)  # the push took that long
        seen.append(len(desk.hub.calls))

    desk.cut("push", _read)
    await desk.round()
    assert await desk.where() == ("replying", "rate_limited", "approved", None)
    assert len(desk.hub.calls) == seen[0] and desk.sent() == ["forks"]
    assert (await desk.shown())["pushedAt"] is not None  # what was under way is on record
    assert desk.service._pause_left_s() == 20  # and the pause is as long as GitHub said
    desk.hub.tick(20)
    await desk.round()
    await _one_of_each(desk, shown)


async def test_a_push_that_fails_is_tried_again(desk: Desk) -> None:
    await desk.ask()
    shown = await desk.approve()
    desk.hub.make_fork()
    lock = desk.place.fork / "refs" / "heads" / f"{shown['head']['branch']}.lock"
    lock.parent.mkdir(parents=True)
    lock.touch()
    await desk.round()
    assert await desk.where() == ("replying", "push_failed", "approved", None)
    lock.unlink()
    await desk.settle()
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


async def test_an_error_nobody_expected_keeps_its_text(desk: Desk) -> None:
    await desk.ask()
    await desk.approve()

    async def _fails() -> None:
        raise KeyError("HOSTILE-WORDS of a file")

    desk.cut("create_pull", _fails)
    with capture_logs() as logs:
        await desk.round()
    assert await desk.where() == ("replying", "publish_error", "approved", None)
    # The text of that word names this line.
    (line,) = [line for line in logs if line["event"] == "turn_outbox.delivery_failed"]
    assert line["error"] == "KeyError" and "HOSTILE" not in repr(logs)
    await desk.settle()
    assert await desk.where() == DONE


async def test_a_reply_that_could_not_be_handed_over_is_not_forgotten(desk: Desk) -> None:
    """The change is published already when the database is locked for a moment."""
    await desk.ask()
    shown = await desk.approve()

    async def _locked() -> None:
        raise OSError("database is locked")

    desk.cut("stage_reply", _locked)
    await desk.round()
    assert await desk.where() == ("replying", "publish_error", "published", None)
    assert desk.replies() == []
    await desk.settle()
    await _one_of_each(desk, shown)


async def test_a_step_that_never_ends_is_ended(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agentos.work.publish.ATTEMPT_S", 0.3)
    await desk.ask()
    await desk.approve()

    async def _hangs() -> None:
        await asyncio.Event().wait()

    desk.cut("push", _hangs)
    async with asyncio.timeout(10):
        await desk.round()
    assert await desk.where() == ("replying", "timed_out", "approved", None)
    monkeypatch.undo()


# ── seven days ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pushed", [False, True])
@pytest.mark.parametrize("told", [True, False])
async def test_after_seven_days_it_is_the_owners_again_and_can_be_approved_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, pushed: bool, told: bool
) -> None:
    """Not *told*: the process ends between giving up and saying so."""
    await desk.ask()
    shown = await desk.approve()
    if pushed:
        (await desk.reach("note_pushed")).cancel()
        desk = await _next(desk)
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    await desk.round()
    desk.hub.tick(REPLY_MAX_AGE_S)
    if pushed:
        desk.hub.before = lambda _args: None  # GitHub is back for the last look
    if not told:
        gone = desk.service.publisher.given_up

        async def _dies(*_args: Any) -> None:
            raise RuntimeError("the process ended here")

        desk.service.publisher.given_up = _dies
        await desk.round()
        assert (await desk.where())[2] == "approved"
        desk.service.publisher.given_up = gone
    await desk.round()
    assert await desk.where() == ("needs_you", "publish_not_done", "ready", "publish_not_done")
    assert (await desk.shown())["pushedAt"] is not None or not pushed
    assert bool(desk.refs()) == pushed and _pulls(desk) == []
    desk.hub.before = lambda _args: None
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


@pytest.mark.parametrize("looked", [False, True])
async def test_the_seven_days_count_from_the_approval_also_without_a_gateway(
    desk: Desk, looked: bool
) -> None:
    """*looked*: a gateway saw it for the first time on the third day, and GitHub was away."""
    await desk.ask()
    await desk.approve()
    await desk.close()
    if looked:
        desk.hub.tick(3 * 24 * 60 * 60)
        desk = await _next(desk)
        _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
        await desk.round()
        assert (await desk.where())[2] == "approved"
        await desk.close()
        desk.hub.before = lambda _args: None
        desk.hub.tick(4 * 24 * 60 * 60)
    else:
        desk.hub.tick(REPLY_MAX_AGE_S)
    desk = await _next(desk)
    await desk.round()
    assert await desk.where() == OVER and desk.hub.writes() == []
    if looked:  # nothing is left to be tried
        row = await desk.delivery()
        assert (row["state"], row["reason"]) == ("dropped", "delivery_timeout")
    # A new approval has seven days of its own.
    shown = await desk.approve()
    desk.hub.tick(REPLY_MAX_AGE_S - 60)
    await desk.round()
    await _one_of_each(desk, shown)


async def test_no_approval_ends_while_all_of_github_work_is_held(desk: Desk) -> None:
    """Its days count on, and the owner is told as soon as the hold is over."""
    await desk.ask()
    await desk.approve()
    back = _safe_mode(desk)
    desk.hub.tick(REPLY_MAX_AGE_S)
    await desk.settle()
    assert await desk.where() == WAITS
    back()
    await desk.round()
    assert await desk.where() == OVER and desk.hub.writes() == []


async def test_a_pause_named_in_the_last_look_counts_too(desk: Desk) -> None:
    await desk.ask()
    await desk.approve()
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    await desk.round()
    desk.hub.tick(REPLY_MAX_AGE_S)
    _answers(desk, "graphql", LIMIT, "GRAPHQL")
    await desk.round()
    assert (await desk.where())[1] == "publish_not_done"
    assert desk.service._pause_left_s() == 60


async def test_an_approval_while_the_last_refusal_is_being_settled_is_not_lost(desk: Desk) -> None:
    await desk.ask()
    shown = await desk.approve()
    _answers(desk, "/pulls$", _says(403, "User is blocked"))
    drop = desk.service.publisher._outbox.drop

    async def _approved_meanwhile(*args: Any, **how: Any) -> None:
        desk.hub.before = lambda _args: None
        await desk.approve()
        desk.service.publisher._outbox.drop = drop
        await drop(*args, **how)

    desk.service.publisher._outbox.drop = _approved_meanwhile
    await desk.settle()
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


async def test_the_seven_days_of_a_new_approval_are_its_own(desk: Desk) -> None:
    """The row of the first one could not be closed, and is almost seven days old."""
    await desk.ask()
    shown = await desk.approve()
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    await desk.round()
    desk.hub.tick(REPLY_MAX_AGE_S - 120)
    _answers(desk, "/pulls$", _says(403, "User is blocked"))
    drop = desk.service.publisher._outbox.drop

    async def _locked(*_args: Any, **_how: Any) -> None:
        raise OSError("database is locked")

    desk.service.publisher._outbox.drop = _locked
    await desk.round()
    desk.service.publisher._outbox.drop = drop
    assert (await desk.where())[1] == "publish_refused"
    assert (await desk.delivery())["state"] == "pending"
    await desk.approve()
    desk.hub.before = lambda _args: None
    desk.hub.tick(121)
    await desk.round()
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


async def test_an_approval_by_a_clock_that_was_ahead_is_tried_with_its_pauses(desk: Desk) -> None:
    """It was set right by ten minutes, and GitHub is away. Else it is due in every round."""
    await desk.ask()
    desk.hub.tick(600)
    await desk.approve()
    desk.hub.tick(-600)
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    tries = 0
    for _ in range(30):  # a minute, in the steps of the loop
        desk.trace.clear()
        await desk.round()
        tries += "upstream" in desk.trace
        desk.hub.tick(2)
    assert tries == 3  # at once, after 10 s and after 30 more
    # Once that time has come its seven days begin.
    desk.hub.tick(600)
    await desk.round()
    row = await desk.delivery()
    assert row["state"] == "pending" and row["staged_at"] >= (await desk.change())["approved_at_ms"]
    desk.hub.before = lambda _args: None
    await desk.settle()
    assert await desk.where() == DONE


@pytest.mark.parametrize("cause", ["another login", "a hold", "an error nobody expected"])
async def test_a_last_look_that_cannot_be_made_keeps_neither_this_change_nor_the_next(
    desk: Desk, cause: str
) -> None:
    await desk.ask()
    await desk.approve()
    first = desk.ticket_id
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    await desk.round()
    desk.hub.tick(REPLY_MAX_AGE_S)
    desk.hub.before = lambda _args: None
    await desk.ask(number=9, files={"src/x.py": "X = 1\n"})
    await desk.approve()
    look = desk.service.publisher._look_back

    async def _odd(change: dict[str, Any]) -> None:
        if change["ticket_id"] != first:
            return await look(change)
        if cause == "an error nobody expected":
            raise KeyError("odd")
        if cause == "a hold":
            desk.service._safe_mode_active = lambda: True
        else:
            desk.hub.state["signed_in"] = ALICE
        try:
            await look(change)
        finally:
            desk.service._safe_mode_active = lambda: False
            desk.hub.state["signed_in"] = AGENT

    desk.service.publisher._look_back = _odd
    await desk.settle()
    old = await desk.service.store.ticket(first)
    assert (old["stage"], old["stage_reason"]) == ("needs_you", "publish_not_done")
    assert await desk.where() == DONE


# ── a push nobody noted, before the next version ─────────────────────────────


async def _given_up_after_a_push(desk: Desk) -> tuple[Desk, dict[str, Any]]:
    """The process died right after the push, and GitHub was away until it was given up."""
    await desk.ask()
    shown = await desk.approve()
    (await desk.reach("note_pushed")).cancel()
    desk = await _next(desk)
    _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    await desk.round()
    desk.hub.tick(REPLY_MAX_AGE_S)
    await desk.round()
    assert (await desk.where())[1] == "publish_not_done"
    assert (await desk.shown())["pushedAt"] is None and desk.refs() != {}
    return desk, shown


async def test_the_next_version_starts_on_a_push_that_was_never_noted(desk: Desk) -> None:
    desk, first = await _given_up_after_a_push(desk)
    desk.hub.before = lambda _args: None
    shown = await _another_version(desk)
    assert shown["parentSha"] == first["commit"]
    old = await desk.change(1)
    assert old["state"] == "superseded" and old["pushed_at_ms"] is not None
    assert await desk.where() == DONE and set(desk.refs().values()) == {shown["commit"]}


async def test_a_push_two_versions_back_is_found_too(desk: Desk) -> None:
    desk, first = await _given_up_after_a_push(desk)
    await desk.owner("work.change.revise", attempt=1, note="shorter")
    await desk.service.run_waiting()
    assert (await desk.where())[2:] == ("failed", "change_public_unknown")
    desk.hub.before = lambda _args: None
    desk.turns = [({"src/three.py": "THREE = 3\n"}, SAID)]
    await desk.owner("work.change.revise", attempt=2, note="once more")
    await desk.service.run_waiting()
    assert (await desk.change())["attempt"] == 3
    assert (await desk.change())["parent_sha"] == first["commit"]
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE


async def test_a_branch_somebody_moved_is_not_taken_for_our_push(desk: Desk) -> None:
    await desk.ask()
    shown = await desk.approve()
    desk.hub.make_fork()
    base, branch = shown["baseSha"], shown["head"]["branch"]
    made = git("commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "x", cwd=desk.place.fork)
    git("update-ref", f"refs/heads/{branch}", made.decode().strip(), cwd=desk.place.fork)
    await desk.settle()
    assert (await desk.where())[1] == "publish_branch_moved"
    desk.turns = [({"src/b.py": "B = 1\n"}, SAID)]
    await desk.owner("work.change.revise", attempt=1, note="again")
    await desk.service.run_waiting()
    assert (await desk.change(1))["pushed_at_ms"] is None
    # Not on top of a commit whose approval is void.
    assert (await desk.change())["parent_sha"] == base


async def test_nothing_is_asked_about_versions_nobody_approved(desk: Desk) -> None:
    first = await desk.ask()
    desk.hub.before = lambda args: None if "user" in args else _says(502, "Bad Gateway")
    calls = len(desk.hub.calls)
    desk.turns = [({"src/b.py": "B = 1\n"}, SAID)]
    await desk.owner("work.change.revise", attempt=1, note="shorter")
    await desk.service.run_waiting()
    assert (first["state"], (await desk.change())["state"]) == ("ready", "ready")
    assert len(desk.hub.calls) == calls


async def _draft_nobody_heard_of(desk: Desk, how: str) -> Desk:
    """The process died after it was opened, and the change went back to the owner."""
    await desk.ask()
    await desk.approve()
    (await desk.reach("published")).cancel()
    desk = await _next(desk)
    if how == "listed late":
        _answers(desk, "/pulls$", NOTHING_LISTED, "GET")
        await desk.round()  # looks twice, and a second draft is refused
    else:
        _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
        await desk.round()
        desk.hub.tick(REPLY_MAX_AGE_S)
        if how == "found by the last look":  # which may not write it on an approved change
            desk.hub.before = lambda _args: None
        await desk.round()
    reason = "publish_refused" if how == "listed late" else "publish_not_done"
    assert await desk.where() == ("needs_you", reason, "ready", reason)
    assert (await desk.shown())["pull"] is None and len(_pulls(desk)) == 1
    desk.hub.before = lambda _args: None
    return desk


async def _ask_again(desk: Desk, then: str) -> None:
    """A second version of the same ticket."""
    if then != "asked for changes":
        if then == "discarded":
            await desk.owner("work.change.discard", attempt=1)
        await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    else:
        desk.turns = [({"src/more.py": "MORE = 1\n"}, SAID)]
        await desk.owner("work.change.revise", attempt=1, note="once more, please")
        await desk.service.run_waiting()


@pytest.mark.parametrize("then", ["discarded", "asked for changes", "asked in the thread"])
@pytest.mark.parametrize("how", ["never looked at", "found by the last look", "listed late"])
async def test_the_next_version_names_the_draft_its_commit_goes_into(
    desk: Desk, how: str, then: str
) -> None:
    desk = await _draft_nobody_heard_of(desk, how)
    await _ask_again(desk, then)
    draft = {"number": 8, "url": LINK}
    assert (await desk.change(1))["pull_number"] == 8 and (await desk.shown())["pull"] == draft
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and len(_pulls(desk)) == 1
    assert desk.refs() == {shown["head"]["branch"]: shown["commit"]}
    # Nobody in the thread has heard of it: for them it is opened now, and updated later.
    assert desk.replies() == [with_pull_link(shown["reply"], LINK, updated=False)]
    await desk.ask(MORE, files={"src/third.py": "THIRD = 3\n"})
    third = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and third["pull"] == draft
    assert desk.replies()[1] == with_pull_link(third["reply"], LINK, updated=True)


async def test_nothing_goes_into_a_pull_request_the_version_did_not_name(desk: Desk) -> None:
    """GitHub still did not list it when the version was made."""
    desk = await _draft_nobody_heard_of(desk, "listed late")
    _answers(desk, "/pulls$", NOTHING_LISTED, "GET")
    await _ask_again(desk, "asked for changes")
    desk.hub.before = lambda _args: None
    before, sent = desk.refs(), desk.hub.writes()
    assert (await desk.approve())["pull"] is None
    with capture_logs() as logs:
        await desk.settle()
    await _given_back(desk, "publish_not_as_approved", pushed=False)
    assert "other_pull_request" in [line.get("error") for line in logs]
    assert desk.refs() == before and desk.hub.writes() == sent
    shown = await _another_version(desk)  # as the text says
    assert await desk.where() == DONE and shown["pull"] == {"number": 8, "url": LINK}
    assert len(_pulls(desk)) == 1 and set(desk.refs().values()) == {shown["commit"]}


async def test_a_draft_that_somebody_brought_up_to_date_is_found_by_the_next_version(
    desk: Desk,
) -> None:
    """**Update branch** on GitHub puts a commit on top of ours. Else every version after it
    is written, approved and then refused, one after another."""
    desk = await _draft_nobody_heard_of(desk, "never looked at")
    branch, commit = next(iter(desk.refs().items()))
    made = git("commit-tree", f"{commit}^{{tree}}", "-p", commit, "-m", "x", cwd=desk.place.fork)
    git("update-ref", f"refs/heads/{branch}", made.decode().strip(), cwd=desk.place.fork)
    _pulls(desk)[0]["commit"] = made.decode().strip()
    await _ask_again(desk, "asked for changes")
    assert (await desk.change(1))["pull_number"] == 8
    assert (await desk.approve())["pull"] == {"number": 8, "url": LINK}
    await desk.settle()
    # The first one already says what leads on: stop the ticket.
    assert (await desk.where())[1] == "publish_branch_moved"


async def test_a_version_is_not_refused_for_its_own_draft(desk: Desk) -> None:
    """Pushed and opened, and the answer was lost. GitHub lists the draft by now and does not
    show the branch yet, which is another of its answers."""
    await desk.ask()
    shown = await desk.approve()
    (await desk.reach("create_pull", after=True)).cancel()
    desk = await _next(desk)
    real, forks = desk.hub.branch, type(desk.hub)._forks

    def _late(owner: str, name: str, branch: str) -> Any:
        desk.hub.branch = lambda _repo, _branch: None
        try:
            return forks(desk.hub, owner, name, branch)
        finally:
            desk.hub.branch = real

    desk.hub._forks = _late
    await desk.settle()
    await _one_of_each(desk, shown)


# ── a pull request that takes nothing more ───────────────────────────────────


@pytest.mark.parametrize("then", ["opened again", "stopped"])
@pytest.mark.parametrize("which", ["published", "a draft nobody heard of"])
async def test_a_closed_pull_request_ends_a_run_before_its_turn(
    desk: Desk, which: str, then: str
) -> None:
    """GitHub calls a merged one closed too."""
    if which == "published":
        await _published(desk)
    else:
        desk = await _draft_nobody_heard_of(desk, "never looked at")
        await desk.owner("work.change.discard", attempt=1)
    _pulls(desk)[0]["state"] = "closed"
    desk.turns, sent = [], desk.hub.writes()  # a turn would fail
    await desk.ask(MORE)
    why = "publish_pull_closed"
    assert await desk.where() == ("needs_you", why, "failed", why)
    assert desk.hub.writes() == sent

    if then == "stopped":
        await desk.owner("work.stop")
    else:
        _pulls(desk)[0]["state"] = "open"
    await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE
    assert (shown["pull"] is None) == (then == "stopped") == (len(_pulls(desk)) == 2)


@pytest.mark.parametrize("status", [502, 404, 403])
async def test_a_version_is_written_when_github_does_not_say_whether_it_is_open(
    desk: Desk, status: int
) -> None:
    await _published(desk)
    answer = LIMIT if status == 403 else _says(status, "No")
    _answers(desk, "/pulls/8$", answer, "GET")
    second = await desk.ask(MORE, files={"src/more.py": "MORE = 1\n"})
    assert (second["state"], second["pull_number"]) == ("ready", 8)
    assert (desk.service._pause_left_s() > 0) is (status == 403)
    desk.hub.before = lambda _args: None
    desk.hub.tick(60)
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE


# ── no answer, before the next version ───────────────────────────────────────

SILENCE = {
    "away": "unreachable (HTTP 502)",
    "limited": "rate_limited (HTTP 403)",
    "in a pause": "rate_limited",
    "another login": "account_mismatch",
}


@pytest.mark.parametrize("why", list(SILENCE))
@pytest.mark.parametrize("what", ["a commit", "a draft"])
async def test_without_an_answer_about_it_no_version_starts(
    desk: Desk, what: str, why: str
) -> None:
    if what == "a commit":
        desk, _first = await _given_up_after_a_push(desk)
    else:  # its commit is on record, and the draft is not
        desk = await _draft_nobody_heard_of(desk, "listed late")
        _answers(desk, "graphql", _says(502, "Bad Gateway"), "GRAPHQL")
    if why == "limited":
        _answers(desk, "graphql", LIMIT, "GRAPHQL")
    if why == "in a pause":
        await desk.service._note_limit(GitHubError(RATE_LIMITED, pause_s=900.0))
    if why == "another login":
        _other_login(desk)
    await desk.owner("work.change.revise", attempt=1, note="shorter")
    calls, desk.turns = len(desk.hub.calls), []
    with capture_logs() as logs:
        await desk.service.run_waiting()
    unknown = "change_public_unknown"
    assert await desk.where() == ("needs_you", unknown, "failed", unknown)
    assert f"fork: {SILENCE[why]}" in [line.get("error") for line in logs]
    left = {"limited": 60, "in a pause": 900}.get(why)
    assert max(desk.service._pause_left_s(), 0) == (left or 0)
    if why == "in a pause":
        assert len(desk.hub.calls) == calls


@pytest.mark.parametrize("known", [False, True])
async def test_a_hold_while_it_is_asked_puts_the_run_back(desk: Desk, known: bool) -> None:
    """Of what is public, or of the pull request that is *known*."""
    if known:
        await _published(desk)
        desk.hub.say(7, ALICE, MORE)
        await desk.service.poll_once()
    else:
        desk, _first = await _given_up_after_a_push(desk)
        desk.hub.before = lambda _args: None
        await desk.owner("work.change.revise", attempt=1, note="shorter")
    settle = desk.service.publisher.settle

    async def _held(ticket_id: str) -> None:
        _safe_mode(desk)
        await settle(ticket_id)

    desk.service.change_runs._settle = _held
    calls = len(desk.hub.calls)
    await desk.service.run_waiting()
    ticket = await desk.ticket()
    assert (ticket["stage"], ticket["tries"]) == ("queued", 0) and len(desk.hub.calls) == calls


# ── which fork ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("fork", ["there", "renamed", "behind", "in other letters"])
async def test_the_accounts_own_fork_is_used_as_it_is(desk: Desk, fork: str) -> None:
    desk.hub.make_fork()
    name = FORK
    if fork == "renamed":
        name = "helper-bot/site-work"
        desk.hub.rename_fork(FORK, name)
    if fork == "behind":
        for number in range(3):
            desk.place.commit({"src/other.py": f"N = {number}\n"}, "somebody else's work")
    if fork == "in other letters":
        desk.hub.state["forks"][FORK]["parent"] = "Acme/Site"
        desk.hub.state["repo"] = "acme/site"
    await desk.ask()
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE and "forks" not in desk.sent()
    assert desk.refs(name) == {shown["head"]["branch"]: shown["commit"]}
    assert (await desk.shown())["head"]["repo"] == name.split("/")[1]


async def test_the_account_counts_and_not_the_login_that_was_shown(desk: Desk) -> None:
    """It got a new login after the approval, and somebody else took the old one."""
    await desk.ask()
    shown = await desk.approve()
    desk.hub.state["users"]["900"]["login"] = "helper-new"
    desk.hub.state["users"]["2"]["login"] = "helper-bot"
    await desk.settle()
    assert await desk.where() == DONE and shown["head"]["owner"] == "helper-bot"
    assert desk.refs() == {} and list(desk.hub.state["forks"]) == ["helper-new/site"]
    (path, draft) = desk.hub.writes()[1]
    assert path.endswith("/pulls") and draft["head"].startswith("helper-new:")


async def test_a_repository_of_the_same_name_is_never_taken_for_the_fork(desk: Desk) -> None:
    """The account has a ``site`` of its own, so GitHub gives the fork another name."""
    own = desk.place.fork
    git("init", "--quiet", "--bare", str(own), cwd=desk.place.remotes)
    desk.hub.state["others"].append(FORK)
    await desk.ask()
    shown = await desk.approve()
    dead = await desk.reach("push")
    desk = await _next(desk)
    await desk.settle()
    dead.cancel()
    assert await desk.where() == DONE and desk.sent().count("forks") == 1
    assert desk.refs() == {}
    assert desk.refs("helper-bot/site-1") == {shown["head"]["branch"]: shown["commit"]}


async def test_a_fork_of_another_repository_is_not_pushed_to(desk: Desk) -> None:
    """GitHub gives an account one fork of all repositories that come from each other."""
    desk.hub.make_fork(parent="somebody/site")
    await desk.ask()
    await desk.approve()
    await desk.settle()
    await _given_back(desk, "publish_fork_refused")
    assert desk.refs() == {}


@pytest.mark.parametrize("ready", [True, False])
async def test_a_fork_that_was_just_made_is_waited_for(desk: Desk, ready: bool) -> None:
    await desk.ask()
    shown = await desk.approve()
    make = desk.hub.make_fork
    desk.hub.make_fork = lambda *args, **how: make(*args, **how, filled=False)
    nap = desk.service.publisher._sleep

    async def _nap(seconds: float) -> None:
        await nap(seconds)
        if ready and len(desk.naps) == 3:
            desk.hub.state["forks"][FORK]["filled"] = True

    desk.service.publisher._sleep = _nap
    await desk.round()
    if ready:
        assert desk.naps == [1.0, 2.0, 4.0]
    else:
        assert sum(desk.naps) == 60 and await desk.where() == WAITS
        # The next try finds it there, and still empty.
        desk.hub.tick(11)
        await desk.round()
        assert sum(desk.naps) == 120 and desk.refs() == {}
        assert (await desk.delivery())["last_error"] == "fork_not_ready"
        desk.hub.state["forks"][FORK]["filled"] = True
        await desk.settle()
    await _one_of_each(desk, shown)


async def test_an_answer_about_a_new_fork_that_leaves_its_parent_out_is_no_refusal(
    desk: Desk,
) -> None:
    make = desk.hub._make_fork

    def _made() -> tuple[int, bytes, bytes]:
        code, out, err = make()
        said = json.loads(out)
        del said["parent"]
        return code, json.dumps(said).encode(), err

    desk.hub._make_fork = _made
    await desk.ask()
    shown = await desk.approve()
    await desk.round()
    await _one_of_each(desk, shown)


async def test_an_account_of_a_managed_enterprise_publishes(desk: Desk) -> None:
    desk.hub.state["users"]["900"]["login"] = "helper_corp"
    await desk.ask()
    shown = await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE
    assert desk.refs("helper_corp/site") == {shown["head"]["branch"]: shown["commit"]}


@pytest.mark.parametrize("login", ["-helper", "helper.bot", "h" * 40])
async def test_a_login_git_cannot_be_given_is_refused_before_a_fork_is_made(
    desk: Desk, login: str
) -> None:
    await desk.ask()
    await desk.approve()
    desk.hub.state["users"]["900"]["login"] = login
    await desk.settle()
    await _given_back(desk, "publish_login_unusable")
    assert desk.hub.writes() == [] and desk.hub.state["forks"] == {}
    desk.hub.state["users"]["900"]["login"] = "helper-bot"
    await desk.approve()
    await desk.settle()
    assert await desk.where() == DONE


def test_the_publisher_takes_the_logins_that_git_is_given() -> None:
    logins = ("a", "ab-", "helper_corp", "h" * 39, "h" * 40, "-a", "_a", "a.b", "a b", "a/b", "")
    git_takes = [repository._REPO.fullmatch(f"{login}/site") is not None for login in logins]
    assert [publish._LOGIN.fullmatch(login) is not None for login in logins] == git_takes
    assert git_takes == [True] * 4 + [False] * 7


async def test_letters_of_the_repositorys_name_count_nowhere(
    tmp_path: Path, hub: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub calls it Acme/Site, also as the parent of the new fork. The config does not."""
    desk = Desk(tmp_path, hub)
    (desk.place.remotes / "Acme").symlink_to("acme")
    (desk.place.remotes / "acme" / "Site.git").symlink_to("site.git")
    hub.state["repo"] = "Acme/Site"
    real = hub._handle

    def _handle(args: list[str], stdin: bytes | None) -> Any:
        return real([one.replace("repos/acme/site/", "repos/Acme/Site/") for one in args], stdin)

    monkeypatch.setattr(hub, "_handle", _handle)
    await desk.open()
    for text, files in ((MORE, {"src/a.py": "A = 1\n"}), (MORE, {"src/b.py": "B = 1\n"})):
        await desk.ask(text, files=files)
        await desk.approve()
        await desk.settle()
        assert await desk.where() == DONE
    assert len(_pulls(desk)) == 1 and len(desk.hub.state["forks"]) == 1


async def test_a_repository_with_a_new_name_is_not_written_to(desk: Desk) -> None:
    await desk.ask()
    await desk.approve()
    desk.hub.state.update(was="acme/site", repo="acme/website")
    await desk.settle()
    assert await desk.where() == ("replying", "repository_moved", "approved", None)
    assert desk.hub.writes() == []


# ── text and the login ───────────────────────────────────────────────────────

HOSTILE = "@octocat /deploy fixes #1 [skip ci] ![x](http://evil.invalid/x) --method DELETE"


async def test_hostile_words_are_inert_in_public_and_nowhere_else(
    tmp_path: Path, hub: FakeGitHub
) -> None:
    hub.thread(7, f"Port {HOSTILE}")
    desk = await Desk(tmp_path, hub).open()
    desk.stand.output = f"PASSED {HOSTILE}\n"
    desk.turns = [({"src/port.py": f"# {HOSTILE}\n"}, f"I set the port as asked. {HOSTILE}")]
    with capture_logs() as logs:
        await desk.ask(f"@helper-bot change: the port. {HOSTILE}")
        shown = await desk.approve()
        await desk.settle()
    (pull,) = _pulls(desk)
    assert (pull["title"], pull["body"]) == (shown["title"], shown["body"])
    (reply,) = desk.replies()
    assert reply.startswith(f"Opened a draft pull request: {LINK}\n\n")
    for public in (pull["title"], pull["body"], reply):
        assert not any(word in public for word in ("@octocat", " /deploy", "![x]"))
    for inert in (pull["title"], pull["body"], shown["commitMessage"]):
        assert "fixes #1" not in inert and "[skip ci]" not in inert
    for args, _stdin in hub.calls:
        assert not any("octocat" in arg or "DELETE" in arg for arg in args)
    mine = [line for line in logs if line["event"].startswith(("work.", "turn_outbox."))]
    assert "octocat" not in repr(mine)


async def test_the_token_is_in_no_argument_file_log_or_row(
    tmp_path: Path, hub: FakeGitHub, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git asks ``gh`` for it over a pipe. The server lets nobody else push."""
    seen: list[str] = []
    real = asyncio.create_subprocess_exec

    async def _noted(*argv: Any, **how: Any) -> Any:
        seen.append(repr((argv, how.get("env"))))
        return await real(*argv, **how)

    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\nprintf 'username=agent\\npassword=TOKEN-WORDS\\n'\n")
    gh.chmod(0o755)
    desk = Desk(tmp_path, hub)
    server = GitServer(desk.place.remotes, login="agent:TOKEN-WORDS")
    desk.how = {
        "address": server.address,
        "protocol": "http",
        "login": gh_login(str(gh), str(tmp_path)),
    }
    monkeypatch.setattr("agentos.work.repository.asyncio.create_subprocess_exec", _noted)
    try:
        with capture_logs() as logs:
            await desk.open()
            await desk.ask()
            shown = await desk.approve()
            await desk.settle()
    finally:
        server.close()
    await _one_of_each(desk, shown)
    assert "agent:TOKEN-WORDS" in server.logins() and len(seen) > 20
    await desk.close()
    files = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file() and path != gh]
    assert not any(b"TOKEN-WORDS" in content for content in files)
    assert "TOKEN-WORDS" not in repr(seen) + repr(logs) + repr(hub.calls)


# ── the loop, and a release without changes ──────────────────────────────────


async def _until(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(20):
        while not await condition():
            await asyncio.sleep(0.005)


async def test_the_loops_publish_by_themselves_and_a_slow_push_holds_no_reply(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_wiring, "POST_CHECK_S", 0.005)
    await desk.ask()
    shown = await desk.approve()
    ticket_id, slow = desk.ticket_id, asyncio.Event()
    desk.cut("push", slow.wait)
    # An answer to a question in another thread, saved and not posted yet.
    store = desk.service.store
    desk.hub.say(9, ALICE, "@helper-bot where?")
    await desk.service.poll_once()
    other = await desk.ticket()
    await store.claim_run(other["ticket_id"], allowed_ids={ALICE}, now_ms=desk.hub.now_ms())
    await store.save_answer(other["ticket_id"], 1, "In src/app.py.", now_ms=desk.hub.now_ms())
    await desk.service.engine.stage_reply(other["ticket_id"])

    await desk.service.start()
    try:
        assert len(desk.service._tasks) == 4

        async def _answered() -> bool:
            return bool(desk.hub.in_thread(9, AGENT))

        await _until(_answered)
        assert desk.refs() == {} and desk.replies() == []
        slow.set()

        async def _done() -> bool:
            return (await store.ticket(ticket_id))["stage"] == "answered"

        await _until(_done)
    finally:
        slow.set()
        await desk.service.close()
    assert set(desk.refs().values()) == {shown["commit"]} and len(desk.replies()) == 1
    # What is finished is cleared away like the replies.
    row = f"work:{ticket_id}:1:publish"
    assert (await desk.service.publications.get(row))["state"] == "delivered"
    desk.hub.tick(8 * 24 * 60 * 60)
    await desk.service.start()

    async def _cleared() -> bool:
        return await desk.service.publications.get(row) is None

    await _until(_cleared)
    await desk.service.close()


@pytest.mark.parametrize("answer", ["it can", "it cannot", "none, for good"])
async def test_nothing_goes_out_before_this_machine_was_looked_at(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """The process after an approval. Its look at whether a check can be confined takes long."""
    monkeypatch.setattr(work_wiring, "POST_CHECK_S", 0.001)
    await desk.ask()
    shown = await desk.approve()
    await desk.close()
    desk = Desk(desk.base, desk.hub, new=False)
    looking, looked = asyncio.Event(), asyncio.Event()

    async def _long() -> None:
        looking.set()
        await looked.wait()

    desk.stand.while_probing = _long
    desk.stand.probes = [answer != "it cannot"]
    await desk.open(looks=False)
    rounds, real = 0, desk.service.publish_waiting

    async def _counted() -> None:
        nonlocal rounds
        await real()
        rounds += 1

    async def _more_rounds() -> None:
        there = rounds

        async def _enough() -> bool:
            return rounds > there + 5

        await _until(_enough)

    async def _ended() -> bool:
        return desk.service.change_runs.looked

    async def _over() -> bool:
        return await desk.where() == OVER

    async def _done() -> bool:
        return await desk.where() == DONE

    desk.service.publish_waiting = _counted
    await desk.service.start()
    try:
        await asyncio.wait_for(looking.wait(), 20)
        await _more_rounds()
        assert await desk.where() == WAITS and desk.hub.writes() == []
        if answer == "none, for good":
            desk.hub.tick(REPLY_MAX_AGE_S)
            await _until(_over)
        else:
            looked.set()
            # It ends in a loop of its own, perhaps some rounds later.
            await _until(_ended)
        if answer == "it can":
            await _until(_done)
            return await _one_of_each(desk, shown)
        await _more_rounds()
        assert desk.hub.writes() == [] and desk.refs() == {}
        assert await desk.where() == (WAITS if answer == "it cannot" else OVER)
        held = "cannot_confine" if answer == "it cannot" else None
        assert desk.service.change_hold() == held
    finally:
        looked.set()
        await desk.service.close()


@pytest.mark.parametrize("held", [False, True])
async def test_an_error_does_not_end_the_publish_loop(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    monkeypatch.setattr(work_wiring, "POST_CHECK_S", 0.001)
    await desk.ask()
    await desk.approve()
    if held:
        _tools_reduced(desk)
        desk.hub.tick(REPLY_MAX_AGE_S)
    real, failures = desk.service.publisher.stage, iter(range(3))

    async def _locked() -> None:
        if next(failures, None) is not None:
            raise OSError("database is locked")
        await real()

    desk.service.publisher.stage = _locked

    async def _through() -> bool:
        return await desk.where() == (OVER if held else DONE)

    with capture_logs() as logs:
        await desk.service.start()
        try:
            await _until(_through)
        finally:
            await desk.service.close()
    # Once, and not every two seconds.
    assert [line["event"] for line in logs].count("work.publish_failed") == 1


async def test_a_release_without_changes_has_no_publisher(desk: Desk) -> None:
    """An approved change on record, as another release would leave it, stays as it is."""
    await desk.ask()
    await desk.approve()
    row = await desk.change()
    service = work_wiring.WorkService(
        desk.config,
        storage=desk.storage,
        session_manager=None,
        task_runtime=desk.service._runtime,
        broadcast=desk._broadcast,
        runner=desk.hub.run,
        clock=desk.hub.now_ms,
        which=lambda name: f"/usr/bin/{name}",
        changes_available=False,
    )
    assert service.publisher is None and not hasattr(service, "publications")
    calls = len(desk.hub.calls)
    await service.start()
    assert [task.get_name() for task in service._tasks] == ["work-poll", "work-run", "work-post"]
    await service.close()
    await service.publish_waiting()
    await service.post_waiting()
    assert await desk.change() == row and len(desk.hub.calls) == calls


def test_a_repository_error_has_one_word_on_the_ticket() -> None:
    from agentos.work.publish import _word_of

    for code in ("push_failed", "git_not_found", "storage_failed", "output_too_large"):
        assert _word_of(RepositoryError(code, "ENOSPC")) == "push_failed"
