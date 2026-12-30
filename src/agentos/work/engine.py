"""One GitHub source: read, decide, run, reply, stop, and continue after a restart.

Everything outside is passed in (store, GitHub client, outbox, turn starter,
clock), so the order of the steps is all this module holds:

1. :meth:`Engine.poll` reads new comments, verifies them and commits the
   decisions together with the cursor.
2. :meth:`Engine.run_next` claims the oldest waiting ticket, runs one turn and
   saves the cleaned answer, then hands it to the outbox. A run for a change of
   the code posts nothing: what it leaves waits for the owner.
3. :meth:`Engine.deliver` posts the answer once: it looks for the reply's
   marker first, and right before posting whether the ticket is still open and
   the setup still holds.
   A change the owner approved is published before that, see ``agentos.work.publish``.
4. :meth:`Engine.recover` continues what a previous process left behind, and
   :meth:`Engine.set_aside` ends what belongs to an agent that was replaced.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import structlog

from agentos.work import github as gh
from agentos.work import reply
from agentos.work.change import CHANGE_REQUEST, DISABLED, OWNER_NOTE, REPOSITORY_CHANGED
from agentos.work.model import (
    ACCEPT_OBSERVE,
    ACCEPTED,
    JOINED,
    MAX_TRIES,
    REPLYING,
    SOURCE,
    ChangePolicy,
    Comment,
    Decision,
    Policy,
    Row,
    delivery_id,
)
from agentos.work.policy import mentions
from agentos.work.prompt import MAX_EARLIER

log = structlog.get_logger(__name__)

#: Lists of new comments asked for in one poll; the rest waits for the next one.
MAX_POLL_CALLS = 20
#: A comment the list names and the second read does not know may only be too
#: new for it. After this long it counts as deleted.
GONE_AFTER_MS = 5 * 60 * 1000
#: Why a delivery is dropped whose ticket does not wait for it (any more).
NOT_OWED = "not_owed"

Report = Callable[[BaseException | None], Awaitable[None]]


class AccountMismatchError(Exception):
    """``gh`` is signed in as somebody other than the configured account."""

    def __init__(self) -> None:
        super().__init__("account_mismatch")


class HeldError(Exception):
    """The setup does not hold any more, seen right before posting."""


class RunSpoiledError(Exception):
    """The run saw something it must not, or ran on a setup that changed. Its answer is void."""


@dataclass(frozen=True, slots=True)
class Settings:
    """What the owner configured when the gateway started. Used until it restarts."""

    repo: str
    account_id: int
    agent_id: str
    allowed_ids: frozenset[int]
    accept_mode: str
    max_per_day: int
    #: ``None``: nobody can ask for a change of the code.
    change: ChangePolicy | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    """How a run ended: its *answer*, or a fixed word saying why there is none.

    The other three are for a run that writes a change.
    """

    answer: str = ""
    failed: str | None = None
    #: The change is on record already, and the ticket has moved on with it.
    recorded: bool = False
    #: Changes are held now, which says nothing about this run: it waits again.
    put_back: bool = False
    #: What it did is void. It is done again, and once its tries are used up the
    #: ticket waits for the owner with this word.
    lost: str | None = None


class Store(Protocol):
    """``agentos.gateway.work_store.WorkStore``, as far as the engine uses it."""

    async def source(self, source: str) -> Row | None: ...
    async def ticket(self, ticket_id: str) -> Row | None: ...
    async def known_events(self, event_ids: Any) -> set[str]: ...
    async def open_threads(self, source: str, thread_keys: Any) -> set[str]: ...
    async def run_events(self, ticket_id: str, attempt: int) -> list[Row]: ...
    async def earlier(self, ticket: Row, *, allowed_ids: Any, limit: int) -> list[Row]: ...
    async def next_queued(self, repo: str, *, changes_held: bool = True) -> Row | None: ...
    async def replying(self) -> list[Row]: ...
    async def set_source(self, source: str, *, now_ms: int, **fields: Any) -> None: ...
    async def record_page(
        self,
        source: str,
        *,
        repo: str,
        agent_id: str,
        policy: Policy,
        comments: Sequence[Comment],
        cursors: dict[str, Any],
        now_ms: int,
    ) -> list[tuple[Comment, Decision]]: ...
    async def claim_run(
        self, ticket_id: str, *, allowed_ids: Any, change_ids: Any = None, now_ms: int
    ) -> tuple[Row | None, list[Row], int]: ...
    async def release_run(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool: ...
    async def save_answer(
        self, ticket_id: str, attempt: int, text: str, *, now_ms: int
    ) -> bool: ...
    async def fail_run(
        self, ticket_id: str, attempt: int, reason: str, *, now_ms: int, changes_held: bool = False
    ) -> bool: ...
    async def reply_failed(
        self,
        ticket_id: str,
        attempt: int,
        reason: str,
        *,
        now_ms: int,
        url: str | None = None,
        changes_held: bool = False,
        repo: str | None = None,
    ) -> bool: ...
    async def resume_changes(self, repo: str, *, now_ms: int) -> bool: ...
    async def note_reply_error(self, ticket_id: str, attempt: int, error: str) -> bool: ...
    async def record_reply(
        self, ticket_id: str, attempt: int, *, body: str, url: str, posted_at_ms: int, now_ms: int
    ) -> bool: ...
    async def stop(self, ticket_id: str, *, by: str, now_ms: int) -> bool: ...
    async def retire(self, *, agent_id: str, repo: str, now_ms: int) -> int: ...
    async def recover_interrupted(self, *, now_ms: int) -> tuple[int, int]: ...


class Outbox(Protocol):
    """What the engine needs of the durable outbox, by delivery id."""

    async def stage(self, ticket: Row, payload: dict[str, Any]) -> None: ...
    async def drop(self, delivery: str, *, reason: str) -> None: ...
    async def hasten(self, delivery: str) -> None: ...
    async def state(self, delivery: str) -> tuple[str, str | None] | None: ...


#: Runs one turn for a claimed ticket, on its comments and what came before them.
StartTurn = Callable[[Row, Sequence[Row], Sequence[Row]], Awaitable[RunResult]]


def for_change(events: Sequence[Row]) -> bool:
    """Whether the run that took these comments writes a change, as its claim decided."""
    return any(
        event["mentioned"] and event["reason"] in (CHANGE_REQUEST, OWNER_NOTE) for event in events
    )


def _cursors_of(row: Row | None) -> dict[str, Any]:
    try:
        cursors = json.loads(row["cursors_json"]) if row else {}
    except ValueError:
        return {}
    return cursors if isinstance(cursors, dict) else {}


def last_read_ms(row: Row | None, repo: str) -> int | None:
    """When *repo* was last read, by the source's *row*; ``None`` if it never was."""
    if row is None:
        return None
    mine = _cursors_of(row).get(repo.lower())
    if isinstance(mine, dict) and mine.get("read_ms") is not None:
        return int(mine["read_ms"])
    # Written before each repository had its own time: the row's is the last one's.
    return row["last_ok_ms"] if str(row["repo"] or "").lower() == repo.lower() else None


class Engine:
    """See the module's text. *changed* is told, right after a write that ``work.*``
    shows, which of them to read again: ``source``, ``events``, ``tickets`` or
    ``changes``.

    *write_change* runs a ticket a change was asked for in, as *start_turn* runs the
    others. Without it, or while *change_hold* has a reason, no such run starts. *looked*
    says whether that is known yet: right after a start it is not.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        github: gh.GitHub,
        outbox: Outbox,
        start_turn: StartTurn,
        cancel_turn: Callable[[str], Awaitable[None]],
        clean: Callable[[str], str],
        hold: Callable[[], str | None],
        clock: Callable[[], int],
        changed: Callable[[str], None] = lambda _reason: None,
        write_change: StartTurn | None = None,
        change_hold: Callable[[], str | None] = lambda: DISABLED,
        looked: Callable[[], bool] = lambda: True,
    ) -> None:
        self.settings = settings
        self._store = store
        self._github = github
        self._outbox = outbox
        self._start_turn = start_turn
        self._cancel_turn = cancel_turn
        self._clean = clean
        self._hold = hold
        self._clock = clock
        self._changed = changed
        self._write_change = write_change
        self._change_hold = change_hold
        self._looked = looked

    # ── 1. read and decide ───────────────────────────────────────────────────

    async def _account(self) -> gh.Account:
        """The account ``gh`` uses now; refuses any but the configured one."""
        account = await self._github.account()
        if account.id != self.settings.account_id or not account.login:
            raise AccountMismatchError
        return account

    async def poll(self) -> int:
        """Read what is new since the cursor; how many comments were recorded."""
        cursors = await self._cursors()
        account = await self._account()
        policy = Policy(
            account_id=account.id,
            account_login=account.login,
            accept_mode=self.settings.accept_mode,
            allowed_ids=self.settings.allowed_ids,
            max_per_day=self.settings.max_per_day,
            change=self.settings.change,
        )
        mine = cursors[self.settings.repo.lower()]
        since = str(mine["comments"])
        recorded = 0
        sizes = iter(gh.PAGE_SIZES)
        size, page = next(sizes), 1
        for _ in range(MAX_POLL_CALLS):
            try:
                listed = await self._github.comments(since, page, size)
            except gh.GitHubError as exc:
                if exc.code != gh.TOO_LARGE or size == gh.PAGE_SIZES[-1]:
                    raise
                size, page = next(sizes), 1
                continue
            comments, resume_at = await self._verified(listed, policy, str(mine["started"]))
            newest = max([since, *(item.updated_at for item in listed)])
            mine["comments"] = resume_at or newest
            decided = await self._store.record_page(
                SOURCE,
                repo=self.settings.repo,
                agent_id=self.settings.agent_id,
                policy=policy,
                comments=comments,
                cursors=cursors,
                now_ms=self._clock(),
            )
            recorded += len(decided)
            if decided:
                self._changed("events")
            if any(decision.outcome in (ACCEPTED, JOINED) for _comment, decision in decided):
                self._changed("tickets")  # a comment that joins may bring a new title
            if any(decision.reason == CHANGE_REQUEST for _comment, decision in decided):
                self._changed("changes")  # it may take the place of one that was ready
            if resume_at is not None or len(listed) < size:
                break
            # A full page of one second's updates has no newer time to go on from.
            since, page = (newest, 1) if newest > since else (since, page + 1)
        before = await self._store.source(SOURCE) or {}
        mine["read_ms"] = self._clock()
        await self._store.set_source(
            SOURCE,
            now_ms=self._clock(),
            account_id=account.id,
            account_login=account.login,
            repo=self.settings.repo,
            last_ok_ms=mine["read_ms"],
            cursors_json=json.dumps(cursors, sort_keys=True),
            last_error=None,
            failures=0,
        )
        if before.get("failures") or before.get("account_login") != account.login:
            self._changed("source")
        return recorded

    async def _cursors(self) -> dict[str, Any]:
        """Where reading each repository stands.

        A repository read for the first time starts now, and that is stored
        before GitHub is asked anything: what people write while the first
        reads fail is answered once one succeeds.
        """
        cursors = _cursors_of(await self._store.source(SOURCE))
        if self.settings.repo.lower() not in cursors:
            now = gh.to_stamp(self._clock())
            cursors[self.settings.repo.lower()] = {"started": now, "comments": now}
            await self._store.set_source(
                SOURCE, now_ms=self._clock(), cursors_json=json.dumps(cursors, sort_keys=True)
            )
        return cursors

    def _thread(self, number: int) -> str:
        return f"{self.settings.repo.lower()}#{number}"

    async def _verified(
        self, listed: Sequence[gh.Listed], policy: Policy, started: str
    ) -> tuple[list[Comment], str | None]:
        """The comments of a page that may matter, read again with author and editor.

        The list only picks candidates. What is decided and stored comes from
        one second answer that names the text, its author and its editor
        together. A comment that answer does not know yet ends the page: the
        second value is the time to read on from, so it is asked for again.
        """
        ids = {item.comment_id: f"{SOURCE}:comment:{item.comment_id}" for item in listed}
        known = await self._store.known_events(ids.values())
        asking = {item.comment_id for item in listed if mentions(item.body, policy.account_login)}
        # Threads with a ticket, or about to get one from this very page.
        open_threads = await self._store.open_threads(
            SOURCE, {self._thread(item.number) for item in listed}
        ) | {
            self._thread(item.number)
            for item in listed
            if item.comment_id in asking and item.actor_id in policy.allowed_ids
        }
        inferred = policy.accept_mode == ACCEPT_OBSERVE
        candidates = [
            item
            for item in listed
            if ids[item.comment_id] not in known
            and item.created_at >= started
            and item.actor_id != policy.account_id
            and (
                item.comment_id in asking
                or (
                    item.actor_id in policy.allowed_ids
                    and (inferred or self._thread(item.number) in open_threads)
                )
            )
        ]
        found = await self._github.verify(item.node_id for item in candidates)
        comments: list[Comment] = []
        for item in candidates:
            seen = found.get(item.node_id)
            if seen is None:
                if self._clock() - gh.to_ms(item.updated_at) < GONE_AFTER_MS:
                    return comments, item.updated_at
                if item.comment_id in asking:
                    comments.append(self._gone(item, ids[item.comment_id]))
                continue
            if seen.repo.lower() != self.settings.repo.lower():
                # The list follows a renamed repository, its comments name the
                # new one. Going on would pass over every one of them unread.
                raise gh.GitHubError("repository_moved")
            comments.append(
                Comment(
                    event_id=ids[item.comment_id],
                    thread_key=self._thread(seen.number),
                    number=seen.number,
                    title=seen.title,
                    thread_url=seen.thread_url,
                    text=seen.text,
                    url=seen.url,
                    created_at_ms=gh.to_ms(seen.created_at),
                    actor_id=seen.actor_id,
                    actor_login=seen.actor_login,
                    person=seen.person,
                    via_app=item.via_app,
                    edited=seen.edited,
                    editor_id=seen.editor_id,
                    is_pull=seen.is_pull,
                )
            )
        return comments, None

    def _gone(self, item: gh.Listed, event_id: str) -> Comment:
        return Comment(
            event_id=event_id,
            thread_key=self._thread(item.number),
            number=item.number,
            title="",
            thread_url="",
            text="",
            url=item.url,
            created_at_ms=gh.to_ms(item.created_at),
            actor_id=item.actor_id,
            actor_login=item.actor_login,
            gone=True,
        )

    # ── 2. run ───────────────────────────────────────────────────────────────

    def _change_ids(self) -> frozenset[int] | None:
        """Who may ask for a change now. ``None``: no run for one starts."""
        change = self.settings.change
        if change is None or self._write_change is None or self._change_hold() is not None:
            return None
        return change.allowed_ids

    def _changes_may_wait(self) -> bool:
        """Whether a request for a change may have to wait, for all that is known now."""
        return self._change_ids() is None or not self._looked()

    async def run_next(self) -> bool:
        """Run the ticket that has waited longest; ``False`` when none waits."""
        # Runs go one at a time, so a run still marked as running here has none:
        # it was thrown away, or what followed it failed. It counts as a try.
        await self._recover_runs()
        change_ids, write = self._change_ids(), self._write_change
        if change_ids is not None:
            if await self._store.resume_changes(self.settings.repo, now_ms=self._clock()):
                self._changed("tickets")
        waiting = await self._store.next_queued(self.settings.repo, changes_held=change_ids is None)
        if waiting is None:
            return False
        ticket, events, refused = await self._store.claim_run(
            waiting["ticket_id"],
            allowed_ids=self.settings.allowed_ids,
            change_ids=change_ids,
            now_ms=self._clock(),
        )
        if refused:
            self._changed("events")
        self._changed("tickets")
        if ticket is None:
            return True
        ticket_id, attempt = ticket["ticket_id"], ticket["attempt"]
        try:
            earlier = await self._store.earlier(
                ticket, allowed_ids=self.settings.allowed_ids, limit=MAX_EARLIER
            )
            if write is not None and for_change(events):
                self._changed("changes")
                await self._end_change(ticket, await write(ticket, events, earlier))
                return True
            result = await self._start_turn(ticket, events, earlier)
            body = "" if result.failed else self._clean(result.answer)
            if body:
                if await self._store.save_answer(ticket_id, attempt, body, now_ms=self._clock()):
                    self._changed("tickets")
                    await self.stage_reply(ticket_id)
            elif await self._store.fail_run(
                ticket_id,
                attempt,
                result.failed or "no_answer",
                now_ms=self._clock(),
                changes_held=self._changes_may_wait(),
            ):
                self._changed("tickets")
        except asyncio.CancelledError:
            # The gateway is stopping, which says nothing about this run.
            try:
                if await self._store.release_run(ticket_id, attempt, now_ms=self._clock()):
                    self._changed("tickets")
            except Exception:  # noqa: BLE001 - the next start finds the run; stopping goes on
                log.warning("work.release_failed", ticket_id=ticket_id, exc_info=True)
            raise
        return True

    async def _end_change(self, ticket: Row, result: RunResult) -> None:
        """Put on record how a run for a change ended, unless it did so itself."""
        ticket_id, attempt, now = ticket["ticket_id"], ticket["attempt"], self._clock()
        if result.put_back:
            await self._store.release_run(ticket_id, attempt, now_ms=now)
        elif result.lost and ticket["tries"] < MAX_TRIES:
            await self._recover_runs()
        elif not result.recorded:
            why = result.lost or result.failed or "run_failed"
            await self._store.fail_run(ticket_id, attempt, why, now_ms=now)
        self._changed("changes")
        self._changed("tickets")

    async def _recover_runs(self) -> None:
        if any(await self._store.recover_interrupted(now_ms=self._clock())):
            self._changed("tickets")

    async def stage_reply(self, ticket_id: str) -> None:
        """Hand the saved answer of a ticket to the outbox. The second time does nothing."""
        ticket = await self._store.ticket(ticket_id)
        if ticket is None or not ticket["answer_text"]:
            return
        events = await self._store.run_events(ticket_id, ticket["attempt"])
        # The reply can only be newer than the newest comment it answers.
        asked_ms = max((event["created_at_ms"] for event in events), default=0)
        await self._outbox.stage(
            ticket,
            {
                "ticket_id": ticket_id,
                "attempt": ticket["attempt"],
                "body": ticket["answer_text"],
                "since": gh.to_stamp(asked_ms),
            },
        )

    # ── 3. reply ─────────────────────────────────────────────────────────────

    async def deliver(self, row: Row, report: Report) -> None:
        """Post one saved answer. Raises when it should be tried again."""
        payload = row["payload"]
        ticket_id, attempt = str(payload["ticket_id"]), int(payload["attempt"])
        reply_id = delivery_id(ticket_id, attempt)
        ticket = await self._owed(ticket_id, attempt)
        if ticket is None:
            await self._outbox.drop(reply_id, reason=NOT_OWED)
            return
        try:
            if ticket["repo"].lower() != self.settings.repo.lower():
                raise HeldError(REPOSITORY_CHANGED)
            posted = await self._post(ticket_id, attempt, payload, reply_id)
        except (gh.GitHubError, AccountMismatchError, HeldError) as exc:
            if isinstance(exc, gh.GitHubError) and exc.permanent:
                await self._give_up(ticket_id, attempt, f"reply_{exc.code}")
                return
            if await self._store.note_reply_error(ticket_id, attempt, str(exc)):
                self._changed("tickets")
            raise
        if posted is None:
            await self._outbox.drop(reply_id, reason=NOT_OWED)
            return
        if posted.author_id != self.settings.account_id:
            # The login in the folder changed between the check and the post.
            await self._give_up(ticket_id, attempt, "posted_as_other_account", url=posted.url)
            return
        await self._store.record_reply(
            ticket_id,
            attempt,
            body=str(payload["body"]),
            url=posted.url,
            posted_at_ms=posted.created_at_ms,
            now_ms=self._clock(),
        )
        self._changed("tickets")
        await report(None)

    async def _owed(self, ticket_id: str, attempt: int) -> Row | None:
        """The ticket, while it still waits for the reply of run *attempt*."""
        ticket = await self._store.ticket(ticket_id)
        if ticket is None or ticket["stage"] != REPLYING or ticket["attempt"] != attempt:
            return None
        return ticket

    async def _post(
        self, ticket_id: str, attempt: int, payload: Row, reply_id: str
    ) -> gh.Posted | None:
        account = await self._account()
        ticket = await self._owed(ticket_id, attempt)
        if ticket is None:
            return None
        posted = await self._github.find_reply(
            ticket["number"],
            reply.marker(reply_id),
            since=str(payload["since"]),
            account_id=account.id,
        )
        if posted is not None:
            return posted
        if await self._owed(ticket_id, attempt) is None:
            return None
        if (reason := self._hold()) is not None:
            raise HeldError(reason)
        return await self._github.post_reply(
            ticket["number"], reply.with_marker(str(payload["body"]), reply_id)
        )

    async def _give_up(
        self, ticket_id: str, attempt: int, reason: str, *, url: str | None = None
    ) -> None:
        await self._outbox.drop(delivery_id(ticket_id, attempt), reason=reason)
        await self.reply_dropped(ticket_id, attempt, reason, url=url)

    async def reply_dropped(
        self, ticket_id: str, attempt: int, reason: str, *, url: str | None = None
    ) -> None:
        """The outbox will not send this reply any more: the owner has to look."""
        given_up = await self._store.reply_failed(
            ticket_id,
            attempt,
            reason,
            now_ms=self._clock(),
            url=url,
            changes_held=self._changes_may_wait(),
            repo=self.settings.repo,
        )
        if given_up or url:
            self._changed("tickets")

    # ── 4. stop and restart ──────────────────────────────────────────────────

    async def stop(self, ticket_id: str, *, by: str) -> tuple[Row | None, bool]:
        """End a ticket: ``(the ticket, whether this call ended it)``.

        From then on nothing is saved or posted for it; a delivery that waits
        is dropped when its turn comes.
        """
        stopped = await self._store.stop(ticket_id, by=by, now_ms=self._clock())
        if stopped:
            self._changed("tickets")
            await self._cancel_turn(ticket_id)
        return await self._store.ticket(ticket_id), stopped

    async def set_aside(self) -> None:
        """Before the first read, run or post of a setup that holds. See ``retire``.

        Not at a start as such: a mistake in the config must not end a ticket.
        """
        if await self._store.retire(
            agent_id=self.settings.agent_id, repo=self.settings.repo, now_ms=self._clock()
        ):
            self._changed("tickets")
        # What only waited for its repository goes out now, not after the pause that grew.
        for ticket in await self._store.replying():
            if (
                ticket["stage_reason"] == REPOSITORY_CHANGED
                and ticket["repo"].lower() == self.settings.repo.lower()
            ):
                await self._outbox.hasten(delivery_id(ticket["ticket_id"], ticket["attempt"]))

    async def recover(self) -> None:
        """At boot, before anything else runs."""
        await self._recover_runs()
        for ticket in await self._store.replying():
            state = await self._outbox.state(delivery_id(ticket["ticket_id"], ticket["attempt"]))
            if state is None:
                await self.stage_reply(ticket["ticket_id"])
            elif state[0] == "dropped":
                await self.reply_dropped(
                    ticket["ticket_id"], ticket["attempt"], state[1] or "reply_not_sent"
                )
