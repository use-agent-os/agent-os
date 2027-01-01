"""Takes one approved change to GitHub: the fork, one branch, one draft, the link.

Nothing here happens before the owner's approval, and an approval covers one commit, one
target and the texts. Each step looks for its own result before it acts, so a process
that dies at any moment is followed by one that goes on where it was:

====  ==============================================  ==============================
Step  Looks for                                       Acts
====  ==============================================  ==============================
1     the account's own fork of the repository        makes one
2     the known pull request, still open; the branch  pushes the commit, never forced
3     a pull request of this account from the branch  opens a draft
4     the change, still approved                      on record in one transaction
5     ``Engine.deliver``                              the reply with the link
====  ==============================================  ==============================

Before every step, and once more right before every write, it asks again: which account
``gh`` uses, whether changes are held, and whether the ticket still waits for exactly what
was approved.

A try ends in one of four ways. It is done. It failed, and the outbox tries it again. It
was refused for good: the approval is void and the change is the owner's again, with a
reason. Or nobody wants it any more, as the ticket was stopped: then what is public by now
is put on record, and nothing follows.

An error, a log line and a ticket's reason hold fixed words only.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any, Final, Protocol

import structlog

from agentos.work import github as gh
from agentos.work.change import (
    APPROVED,
    COMMIT_GONE,
    NOT_AS_APPROVED,
    PUBLISHED,
    PULL_CLOSED,
    PULL_UNUSABLE,
    REPOSITORY_CHANGED,
    approval_digest,
    with_pull_link,
)
from agentos.work.engine import NOT_OWED, AccountMismatchError, HeldError, Report, Settings
from agentos.work.model import REPLYING, Row, delivery_id
from agentos.work.repository import (
    BRANCH_MOVED,
    PUSH_FAILED,
    PUSH_REFUSED,
    WORKFLOW_REFUSED,
    RepositoryError,
)

log = structlog.get_logger(__name__)

#: One try at all steps. Less than the ten minutes the outbox holds its row for.
ATTEMPT_S: Final = 9 * 60.0
#: The last look at GitHub before a publication is given up.
LAST_LOOK_S: Final = 2 * 60.0
#: How often it looks whether a fork that was just made is filled: a minute in all.
FORK_PAUSES_S: Final = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)

FORK_REFUSED: Final = "publish_fork_refused"
LOGIN_UNUSABLE: Final = "publish_login_unusable"
NOT_DONE: Final = "publish_not_done"
#: On the ticket while it is tried again after an error nobody expected. Its type is in
#: the log, at ``turn_outbox.delivery_failed``.
UNEXPECTED: Final = "publish_error"

#: What GitHub answers to a write that the same write cannot mend. ``thread_locked`` is
#: what the client calls any 403 that has "locked" in it, a blocked account among them.
_NO: Final = frozenset({"forbidden", "not_found", "rejected", "thread_locked"})
#: The owners ``Repository.push`` takes. No trying again makes another login one of them.
_LOGIN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")


class LaterError(Exception):
    """This try got no further. ``str()`` is a fixed word."""


class _NotOwedError(Exception):
    """The change is not approved any more: its ticket was stopped."""


class _RefusedError(Exception):
    """It cannot be published. *said* is the fixed words of its log line."""

    def __init__(self, reason: str, said: str) -> None:
        super().__init__(said)
        self.reason = reason


class Tickets(Protocol):
    """``agentos.gateway.work_store.WorkStore``, as far as the publisher uses it."""

    async def ticket(self, ticket_id: str) -> Row | None: ...
    async def replying(self) -> list[Row]: ...
    async def note_reply_error(self, ticket_id: str, attempt: int, error: str) -> bool: ...


class Changes(Protocol):
    """``agentos.gateway.work_change_store.ChangeStore``, likewise."""

    async def get(self, ticket_id: str, attempt: int | None = None) -> Row | None: ...
    async def note_pushed(
        self, ticket_id: str, attempt: int, *, head_repo: str, now_ms: int
    ) -> bool: ...
    async def note_pull(
        self, ticket_id: str, attempt: int, *, pull_number: int, pull_url: str, now_ms: int
    ) -> bool: ...
    async def published(
        self,
        ticket_id: str,
        attempt: int,
        *,
        pull_number: int,
        pull_url: str,
        reply: str,
        now_ms: int,
    ) -> bool: ...
    async def refuse_publish(
        self, ticket_id: str, attempt: int, reason: str, *, now_ms: int
    ) -> str | None: ...


class Git(Protocol):
    """``agentos.work.repository.Repository``, likewise."""

    async def holds(self, *commits: str) -> bool: ...
    async def push(self, commit: str, repo: str, branch: str, *, parent: str) -> bool: ...


class Outbox(Protocol):
    async def owe(self, delivery: str, ticket: Row, payload: Row, *, since_ms: int) -> bool:
        """See that the delivery is on its way. ``False``: it was given up since *since_ms*,
        or that is seven days ago."""
        ...

    async def drop(self, delivery: str, *, reason: str) -> None: ...


def publication_id(ticket_id: str, attempt: int) -> str:
    """The fixed id of the one publication a version can have."""
    return f"{delivery_id(ticket_id, attempt)}:publish"


class Publisher:
    """Publishes the approved changes of one repository, one after another.

    *stage_reply* hands the saved answer of a ticket to the outbox of the replies.
    *note_limit* is told every failure, as one may name a pause GitHub asks for.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        tickets: Tickets,
        changes: Changes,
        github: gh.GitHub,
        git: Git,
        outbox: Outbox,
        stage_reply: Callable[[str], Awaitable[None]],
        hold: Callable[[], str | None],
        note_limit: Callable[[Exception], Awaitable[None]],
        clock: Callable[[], int],
        changed: Callable[[str], None] = lambda _reason: None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self._tickets = tickets
        self._changes = changes
        self._github = github
        self._git = git
        self._outbox = outbox
        self._stage_reply = stage_reply
        self._hold = hold
        self._note_limit = note_limit
        self._clock = clock
        self._changed = changed
        self._sleep = sleep

    # ── what is owed ─────────────────────────────────────────────────────────

    async def stage(self) -> None:
        """Owe a publication for every change that is approved, for seven days from then on.

        Asked before each round, also while nothing may be published.
        Read from the changes every time, not handed over by the approval: so none is
        lost when the process dies right after one, or when a version is approved again
        while the row of its first approval is being settled.
        """
        for ticket in await self._tickets.replying():
            ticket_id, attempt = ticket["ticket_id"], ticket["attempt"]
            change = await self._changes.get(ticket_id, attempt)
            if change is None or change["state"] != APPROVED:
                continue  # it owes an answer, or its change is published
            if not await self._outbox.owe(
                publication_id(ticket_id, attempt),
                ticket,
                {"ticket_id": ticket_id, "attempt": attempt},
                since_ms=change["approved_at_ms"],
            ):
                await self.given_up(ticket_id, attempt)

    async def given_up(self, ticket_id: str, attempt: int) -> None:
        """The outbox tries no more: the owner decides again."""
        change = await self._changes.get(ticket_id, attempt)
        if change is None or change["state"] != APPROVED:
            return
        # The last try may have done more than this side heard of.
        try:
            async with asyncio.timeout(LAST_LOOK_S):
                await self._look_back(change)
        except Exception as exc:  # noqa: BLE001 - it is given up either way
            await self._note_limit(exc)
        await self._refuse(ticket_id, attempt, NOT_DONE)

    async def _refuse(self, ticket_id: str, attempt: int, reason: str) -> None:
        if await self._changes.refuse_publish(ticket_id, attempt, reason, now_ms=self._clock()):
            self._changed("changes")
            self._changed("tickets")

    # ── one try ──────────────────────────────────────────────────────────────

    async def deliver(self, row: Row, report: Report) -> None:
        """Publish one approved change. Raises when it should be tried again."""
        ticket_id, attempt = str(row["payload"]["ticket_id"]), int(row["payload"]["attempt"])
        try:
            async with asyncio.timeout(ATTEMPT_S):
                over = await self._attempt(ticket_id, attempt)
        except Exception as exc:
            await self._note_limit(exc)
            word = _word_of(exc)
            if word and await self._tickets.note_reply_error(ticket_id, attempt, word):
                self._changed("tickets")
            # An error nobody expected can quote what somebody wrote.
            known = (gh.GitHubError, AccountMismatchError, HeldError, LaterError, RepositoryError)
            raise LaterError(str(exc) if isinstance(exc, known) else type(exc).__name__) from None
        if over is None:
            await report(None)
        else:
            await self._outbox.drop(publication_id(ticket_id, attempt), reason=over)

    async def _attempt(self, ticket_id: str, attempt: int) -> str | None:
        """All steps. ``None`` when it is published, else why there is nothing more to do."""
        change = await self._changes.get(ticket_id, attempt)
        if change is not None and change["state"] == PUBLISHED:
            await self._stage_reply(ticket_id)  # as far as the last try got
            return None
        try:
            await self._steps(ticket_id, attempt)
        except _NotOwedError:
            change = await self._changes.get(ticket_id, attempt)
            if change is not None:
                await self._look_back(change)
            return NOT_OWED
        except _RefusedError as no:
            log.warning(
                "work.change_not_published", ticket_id=ticket_id, reason=no.reason, error=str(no)
            )
            await self._refuse(ticket_id, attempt, no.reason)
            return no.reason
        return None

    async def _steps(self, ticket_id: str, attempt: int) -> None:
        change, account = await self._again(ticket_id, attempt)
        fork = await self._fork(change, account)

        change, account = await self._again(ticket_id, attempt)
        pull = await self._known_pull(change, account, fork)  # nothing is pushed for a closed one
        if fork.commit != change["commit_sha"]:
            # At this very commit it is this version's own, and the branch is shown late.
            theirs = pull is not None and pull.commit != change["commit_sha"]
            if theirs and change["pull_number"] is None:
                # Opened for an earlier version, and this one was approved without its name.
                raise _RefusedError(NOT_AS_APPROVED, "other_pull_request")
            await self._push(change, fork)
        await self._note_pushed(change, fork)

        change, account = await self._again(ticket_id, attempt)
        pull = await self._pull(change, account, fork)

        if not await self._changes.published(
            ticket_id,
            attempt,
            pull_number=pull.number,
            pull_url=pull.url,
            reply=with_pull_link(
                change["reply"], pull.url, updated=await self._told(ticket_id, attempt)
            ),
            now_ms=self._clock(),
        ):
            # A stop overtook it. GitHub may list the draft only in a moment.
            await self._note_pull(change, pull)
            raise _NotOwedError
        self._changed("changes")
        self._changed("tickets")
        await self._stage_reply(ticket_id)

    async def _told(self, ticket_id: str, attempt: int) -> bool:
        """Whether an earlier reply in the thread named the pull request already.

        Not whether there is one: a draft that a stop or a crash overtook was never named.
        """
        earlier = [await self._changes.get(ticket_id, one) for one in range(1, attempt)]
        return any(change is not None and change["state"] == PUBLISHED for change in earlier)

    async def _again(self, ticket_id: str, attempt: int) -> tuple[Row, gh.Account]:
        """Asked before every step and every write: may it be taken, and as whom?"""
        await self._still(ticket_id, attempt)
        account = await self._account()
        return await self._still(ticket_id, attempt), account

    async def _account(self) -> gh.Account:
        """The account ``gh`` uses now; refuses any but the configured one."""
        account = await self._github.account()
        if account.id != self.settings.account_id or not account.login:
            raise AccountMismatchError
        return account

    async def _still(self, ticket_id: str, attempt: int) -> Row:
        """The change as it is on record, while it is what the owner approved."""
        ticket = await self._tickets.ticket(ticket_id)
        change = await self._changes.get(ticket_id, attempt)
        if (
            ticket is None
            or change is None
            or change["state"] != APPROVED
            or (ticket["stage"], ticket["attempt"]) != (REPLYING, attempt)
        ):
            raise _NotOwedError
        self._check_hold(change)
        if not change["digest"] == change["approved_digest"] == _digest(change):
            raise _RefusedError(NOT_AS_APPROVED, "other_terms")
        if change["head_owner_id"] != self.settings.account_id:
            raise _RefusedError(NOT_AS_APPROVED, "other_account")
        return change

    def _check_hold(self, change: Row) -> None:
        """Nothing of *change* is asked or written while something holds it."""
        if (reason := self._hold()) is not None:
            raise HeldError(reason)
        if change["repo"].lower() != self.settings.repo.lower():
            raise HeldError(REPOSITORY_CHANGED)

    # ── 1. the fork ──────────────────────────────────────────────────────────

    async def _fork(self, change: Row, account: gh.Account) -> gh.Fork:
        """The account's own fork, made now if there is none."""
        if not _LOGIN.fullmatch(account.login):
            raise _RefusedError(LOGIN_UNUSABLE, "login")
        upstream = await self._github.upstream(account.id, change["branch"])
        if upstream.archived:
            raise _RefusedError(PUSH_REFUSED, "repository_archived")
        fork = upstream.fork
        if fork is None:
            # Not for something that could not go there anyway.
            await self._known_pull(change, account, None)
            await self._has_commit(change)
            await self._again(change["ticket_id"], change["attempt"])
            try:
                made = await self._github.create_fork()
            except gh.GitHubError as exc:
                raise _refused(exc, FORK_REFUSED) from None
            if made.owner_id != account.id:
                raise AccountMismatchError
            if made.parent and made.parent.lower() != self.settings.repo.lower():
                # An account has one fork of all repositories that come from each other.
                raise _RefusedError(FORK_REFUSED, "fork_of_another")
        if fork is None or not fork.filled:
            fork = await self._filled(change, account)
        if fork.archived:
            raise _RefusedError(PUSH_REFUSED, "fork_archived")
        return fork

    async def _filled(self, change: Row, account: gh.Account) -> gh.Fork:
        """The fork that was made a moment ago, once its files are there."""
        for pause in FORK_PAUSES_S:
            await self._sleep(pause)
            fork = (await self._github.upstream(account.id, change["branch"])).fork
            if fork is not None and fork.filled:
                return fork
        raise LaterError("fork_not_ready")

    # ── 2. the branch ────────────────────────────────────────────────────────

    async def _has_commit(self, change: Row) -> None:
        if not await self._git.holds(change["commit_sha"]):
            raise _RefusedError(COMMIT_GONE, COMMIT_GONE)

    async def _push(self, change: Row, fork: gh.Fork) -> None:
        """Put the approved commit on the branch, on top of the parent it was shown with."""
        await self._has_commit(change)
        await self._again(change["ticket_id"], change["attempt"])
        try:
            await self._git.push(
                change["commit_sha"], fork.repo, change["branch"], parent=change["parent_sha"]
            )
        except RepositoryError as exc:
            if exc.code in (BRANCH_MOVED, PUSH_REFUSED, WORKFLOW_REFUSED):
                raise _RefusedError(exc.code, str(exc)) from None
            raise

    async def _note_pushed(self, change: Row, fork: gh.Fork) -> None:
        """The commit is public, also when a stop overtook it: the next step asks for that."""
        await self._changes.note_pushed(
            change["ticket_id"],
            change["attempt"],
            head_repo=fork.repo.split("/", 1)[1],
            now_ms=self._clock(),
        )
        self._changed("changes")

    # ── 3. the pull request ──────────────────────────────────────────────────

    async def _pull(self, change: Row, account: gh.Account, fork: gh.Fork) -> gh.Pull:
        """The one open pull request of the branch, opened now if there is none."""
        pull = await self._known_pull(change, account, fork)
        if pull is None:
            await self._again(change["ticket_id"], change["attempt"])
            try:
                pull = await self._github.create_pull(
                    login=account.login,
                    branch=change["branch"],
                    base=change["base_branch"],
                    title=change["title"],
                    body=change["body"],
                )
            except gh.GitHubError as exc:
                # There may be one since a try whose answer was lost.
                if exc.code == "rejected":
                    pull = await self._known_pull(change, account, fork)
                if pull is None:
                    raise _refused(exc, PUSH_REFUSED) from None
        if pull.author_id != account.id:
            raise AccountMismatchError  # the login changed right before it was opened
        if pull.commit != change["commit_sha"]:
            # GitHub follows a push with a delay. A branch somebody moved is seen by the
            # next try, before it pushes.
            raise LaterError("pull_not_updated")
        return pull

    async def _known_pull(
        self, change: Row, account: gh.Account, fork: gh.Fork | None
    ) -> gh.Pull | None:
        """The open pull request of this account from the branch, if there is one."""
        number = change["pull_number"]
        if number is None:
            found = await self._github.pulls(account.login, change["branch"])
        else:
            found = [await self._github.pull(number)]
        mine = [
            pull
            for pull in found
            if pull.author_id == account.id and pull.branch == change["branch"]
        ]
        if number is not None and not mine:
            raise _RefusedError(NOT_AS_APPROVED, "other_pull_request")
        still_open = [pull for pull in mine if pull.open]
        if mine and not still_open:
            raise _RefusedError(PULL_CLOSED, "pull_request_closed")
        if not still_open:
            return None
        if fork is None or (still_open[0].head_repo or "").lower() != fork.repo.lower():
            # Its fork was deleted. A push to another one never reaches it.
            raise _RefusedError(NOT_AS_APPROVED, "other_pull_request")
        return still_open[0]

    # ── what is public already ───────────────────────────────────────────────

    async def settle(self, ticket_id: str) -> str | None:
        """Learn what of a ticket's earlier versions is public, before the next one starts.

        That one is made on top of the newest public commit, and the owner is shown the
        pull request it goes into. A process that died between a write and its note, or
        gave up on one that worked, left either unknown: without an answer this fails.

        The answer is a reason when the pull request is closed or merged, belongs to another
        account or has lost its fork: no version of the ticket can be published then, so
        none starts. Where GitHub does not say, one starts all the same, and its publication
        asks again.
        """
        newest = await self._changes.get(ticket_id)
        known: Row | None = None
        try:
            for attempt in range(1, newest["attempt"] if newest else 0):
                if (change := await self._changes.get(ticket_id, attempt)) is not None:
                    await self._look_back(change)
                    change = await self._changes.get(ticket_id, attempt)
                if change is not None and change["pull_number"] is not None:
                    known = change
        except gh.GitHubError as exc:
            await self._note_limit(exc)
            raise
        if known is None:
            return None
        self._check_hold(known)
        try:
            await self._account()
            pull = await self._github.pull(known["pull_number"])
        except (gh.GitHubError, AccountMismatchError) as exc:
            await self._note_limit(exc)
            return None
        if pull.author_id != self.settings.account_id or not pull.head_repo:
            return PULL_UNUSABLE
        return None if pull.open else PULL_CLOSED

    async def _look_back(self, change: Row) -> None:
        """Ask GitHub what of *change*, which is not published, is there all the same."""
        if change["approved_at_ms"] is None or change["state"] == PUBLISHED:
            return
        pushed, known = change["pushed_at_ms"] is not None, change["pull_number"] is not None
        if pushed and known:
            return
        self._check_hold(change)
        account = await self._account()
        fork = (await self._github.upstream(account.id, change["branch"])).fork
        if fork is None:
            return
        if not pushed and fork.commit == change["commit_sha"]:
            await self._note_pushed(change, fork)
        if not known:
            # At whatever commit: the branch is this ticket's alone, and somebody may have
            # brought it up to date on GitHub.
            for pull in await self._github.pulls(account.login, change["branch"]):
                if pull.author_id == account.id and pull.branch == change["branch"]:
                    await self._note_pull(change, pull)

    async def _note_pull(self, change: Row, pull: gh.Pull) -> None:
        """Written on a version that is over, and on no other: ``ChangeStore.note_pull``."""
        await self._changes.note_pull(
            change["ticket_id"],
            change["attempt"],
            pull_number=pull.number,
            pull_url=pull.url,
            now_ms=self._clock(),
        )
        self._changed("changes")


def _digest(change: Row) -> str | None:
    """The name of what is on record, or ``None`` when it is not even whole."""
    try:
        return approval_digest(change)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _refused(exc: gh.GitHubError, reason: str) -> Exception:
    """*exc* itself while the same write may still work, else the end of the publication."""
    return _RefusedError(reason, str(exc)) if exc.code in _NO else exc


def _word_of(exc: Exception) -> str | None:
    """Why it is tried again, in a word the ticket shows. ``None``: nothing to say there.

    What holds changes is in ``work.status``, and a fork or a pull request that GitHub has
    not brought up to date is no trouble.
    """
    if isinstance(exc, (gh.GitHubError, AccountMismatchError)):
        return str(exc)
    if isinstance(exc, HeldError):
        return REPOSITORY_CHANGED if str(exc) == REPOSITORY_CHANGED else None
    if isinstance(exc, LaterError):
        return None
    if isinstance(exc, TimeoutError):
        return "timed_out"
    return PUSH_FAILED if isinstance(exc, RepositoryError) else UNEXPECTED
