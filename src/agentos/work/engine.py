"""One GitHub source: read, decide, run, reply, stop, and continue after a restart.

Everything outside is passed in (store, GitHub client, outbox, turn starter,
clock), so the order of the steps is all this module holds:

1. :meth:`Engine.poll` reads new comments, verifies them and commits the
   decisions together with the cursor.
2. :meth:`Engine.run_next` claims the oldest waiting ticket, runs one turn and
   saves the cleaned answer, then hands it to the outbox.
3. :meth:`Engine.deliver` posts the answer once: it looks for the reply's
   marker first, and for a stop right before posting.
4. :meth:`Engine.recover` continues what a previous process left behind.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from agentos.work import github as gh
from agentos.work import reply
from agentos.work.model import (
    ACCEPT_OBSERVE,
    SOURCE,
    Comment,
    Decision,
    Policy,
    Row,
    delivery_id,
)
from agentos.work.policy import mentions

#: Pages of new comments read in one poll; the rest waits for the next one.
MAX_POLL_PAGES = 10
STOPPED_REASON = "stopped"

Report = Callable[[BaseException | None], Awaitable[None]]


class NotStartedError(Exception):
    """The turn could not be queued; nothing ran."""


class AccountMismatchError(Exception):
    """``gh`` is signed in as somebody other than the configured account."""

    def __init__(self) -> None:
        super().__init__("account_mismatch")


@dataclass(frozen=True, slots=True)
class Settings:
    """What the owner configured, fixed while the source runs."""

    repo: str
    account_id: int
    agent_id: str
    allowed_ids: frozenset[int]
    accept_mode: str
    max_per_day: int


@dataclass(frozen=True, slots=True)
class RunResult:
    """How a turn ended: its *answer*, or a fixed word saying why there is none."""

    answer: str = ""
    failed: str | None = None


class Store(Protocol):
    """``agentos.gateway.work_store.WorkStore``, as far as the engine uses it."""

    async def source(self, source: str) -> Row | None: ...
    async def ticket(self, ticket_id: str) -> Row | None: ...
    async def known_events(self, event_ids: Any) -> set[str]: ...
    async def open_threads(self, source: str, thread_keys: Any) -> set[str]: ...
    async def run_events(self, ticket_id: str, attempt: int) -> list[Row]: ...
    async def next_queued(self) -> Row | None: ...
    async def replying(self) -> list[Row]: ...
    async def note_ok(self, source: str, *, now_ms: int, **fields: Any) -> None: ...
    async def note_failure(self, source: str, *, now_ms: int, error: str) -> int: ...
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
    async def claim_run(self, ticket_id: str, *, now_ms: int) -> tuple[Row, list[Row]] | None: ...
    async def set_task(self, ticket_id: str, attempt: int, task_id: str) -> None: ...
    async def release_run(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool: ...
    async def save_answer(
        self, ticket_id: str, attempt: int, text: str, *, now_ms: int
    ) -> bool: ...
    async def fail_run(self, ticket_id: str, attempt: int, reason: str, *, now_ms: int) -> bool: ...
    async def reply_failed(
        self, ticket_id: str, attempt: int, reason: str, *, now_ms: int
    ) -> bool: ...
    async def record_reply(
        self, ticket_id: str, attempt: int, url: str, *, now_ms: int
    ) -> bool: ...
    async def stop(self, ticket_id: str, *, by: str, now_ms: int) -> bool: ...
    async def recover_interrupted(self, *, now_ms: int) -> tuple[int, int]: ...


class Outbox(Protocol):
    """What the engine needs of the durable outbox, by delivery id."""

    async def stage(self, ticket: Row, payload: dict[str, Any]) -> None: ...
    async def drop(self, ticket: Row, *, reason: str) -> None: ...
    async def state(self, delivery: str) -> tuple[str, str | None] | None: ...


#: Runs one turn for a claimed ticket. The callback is told the turn's task id
#: as soon as there is one.
StartTurn = Callable[[Row, Sequence[Row], Callable[[str], Awaitable[None]]], Awaitable[RunResult]]


class Engine:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        github: gh.GitHub,
        outbox: Outbox,
        start_turn: StartTurn,
        cancel_turn: Callable[[Row], Awaitable[None]],
        clean: Callable[[str, Row], str],
        clock: Callable[[], int],
        changed: Callable[[str], None] = lambda _reason: None,
    ) -> None:
        self.settings = settings
        self._store = store
        self._github = github
        self._outbox = outbox
        self._start_turn = start_turn
        self._cancel_turn = cancel_turn
        self._clean = clean
        self._clock = clock
        self._changed = changed

    # ── 1. read and decide ───────────────────────────────────────────────────

    async def _account(self) -> gh.Account:
        """The account ``gh`` uses now; refuses any but the configured one."""
        account = await self._github.account()
        if account.id != self.settings.account_id or not account.login:
            raise AccountMismatchError
        return account

    async def poll(self) -> int:
        """Read what is new since the cursor; how many comments were recorded."""
        account = await self._account()
        policy = Policy(
            account_id=account.id,
            account_login=account.login,
            accept_mode=self.settings.accept_mode,
            allowed_ids=self.settings.allowed_ids,
            max_per_day=self.settings.max_per_day,
        )
        cursors = await self._cursors()
        mine = cursors.setdefault(self.settings.repo.lower(), {})
        # The first read of a repository starts now: older comments are not answered.
        now = gh.to_stamp(self._clock())
        started = str(mine.setdefault("started", now))
        since = str(mine.setdefault("comments", now))
        recorded = 0
        page = 1
        for _ in range(MAX_POLL_PAGES):
            listed = await self._github.comments(since, page)
            comments = await self._verified(listed, policy, started)
            newest = max([since, *(item.updated_at for item in listed)])
            mine["comments"] = newest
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
            if any(decision.starts_run for _comment, decision in decided):
                self._changed("tickets")
            if len(listed) < gh.PER_PAGE:
                break
            # A full page of one second's updates has no newer time to go on from.
            since, page = (newest, 1) if newest > since else (since, page + 1)
        await self._store.note_ok(
            SOURCE,
            now_ms=self._clock(),
            account_id=account.id,
            account_login=account.login,
            repo=self.settings.repo,
        )
        return recorded

    async def _cursors(self) -> dict[str, Any]:
        row = await self._store.source(SOURCE)
        try:
            cursors = json.loads(row["cursors_json"]) if row else {}
        except ValueError:
            cursors = {}
        return cursors if isinstance(cursors, dict) else {}

    def _thread(self, number: int) -> str:
        return f"{self.settings.repo.lower()}#{number}"

    async def _verified(
        self, listed: Sequence[gh.Listed], policy: Policy, started: str
    ) -> list[Comment]:
        """The comments of a page that may matter, read again with author and editor.

        The list only picks candidates. What is decided and stored comes from
        one second answer that names the text, its author and its editor
        together.
        """
        ids = {item.comment_id: f"{SOURCE}:comment:{item.comment_id}" for item in listed}
        known = await self._store.known_events(ids.values())
        open_threads = await self._store.open_threads(
            SOURCE, {self._thread(item.number) for item in listed}
        )
        inferred = policy.accept_mode == ACCEPT_OBSERVE
        candidates = [
            item
            for item in listed
            if ids[item.comment_id] not in known
            and item.created_at >= started
            and item.actor_id != policy.account_id
            and (
                mentions(item.body, policy.account_login)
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
            if (
                seen is None
                or seen.comment_id != item.comment_id
                or seen.repo.lower() != self.settings.repo.lower()
            ):
                continue  # deleted, or moved to another repository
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
        return comments

    # ── 2. run ───────────────────────────────────────────────────────────────

    async def run_next(self) -> bool:
        """Run the ticket that has waited longest; ``False`` when none waits.

        :class:`NotStartedError` leaves the ticket queued, without counting a try.
        """
        # Runs go one at a time, so a run still marked as running here has none:
        # what followed it failed (a full disk, say). It counts as a try.
        await self._store.recover_interrupted(now_ms=self._clock())
        waiting = await self._store.next_queued()
        if waiting is None:
            return False
        claimed = await self._store.claim_run(waiting["ticket_id"], now_ms=self._clock())
        if claimed is None:
            return True
        ticket, events = claimed
        ticket_id, attempt = ticket["ticket_id"], ticket["attempt"]
        self._changed("tickets")

        async def _on_task(task_id: str) -> None:
            await self._store.set_task(ticket_id, attempt, task_id)
            # Stopped between the claim and the turn being queued: a stop then
            # had no task to cancel.
            current = await self._store.ticket(ticket_id)
            if current is not None and current["ended_at_ms"] is not None:
                await self._cancel_turn(current)

        try:
            result = await self._start_turn(ticket, events, _on_task)
        except NotStartedError:
            await self._store.release_run(ticket_id, attempt, now_ms=self._clock())
            raise
        body = "" if result.failed else self._clean(result.answer, ticket)
        if body:
            if await self._store.save_answer(ticket_id, attempt, body, now_ms=self._clock()):
                await self._stage(ticket_id)
        else:
            await self._store.fail_run(
                ticket_id, attempt, result.failed or "no_answer", now_ms=self._clock()
            )
        self._changed("tickets")
        return True

    async def _stage(self, ticket_id: str) -> None:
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
        ticket = await self._store.ticket(ticket_id)
        if ticket is None:
            return await report(None)
        # What is dropped below is this row's reply. After a crash the ticket may
        # already be at a later run, whose own reply must not go with it.
        ticket = {**ticket, "attempt": attempt}
        if ticket["ended_at_ms"] is not None:
            return await self._outbox.drop(ticket, reason=STOPPED_REASON)
        if ticket["repo"].lower() != self.settings.repo.lower():
            return await self._give_up(ticket, "repository_changed")
        account = await self._account()
        reply_id = delivery_id(ticket_id, attempt)
        try:
            url = await self._github.find_reply(
                ticket["number"],
                reply.marker(reply_id),
                since=str(payload["since"]),
                account_id=account.id,
            )
            if url is None:
                current = await self._store.ticket(ticket_id)
                if current is None or current["ended_at_ms"] is not None:
                    return await self._outbox.drop(ticket, reason=STOPPED_REASON)
                url = await self._github.post_reply(
                    ticket["number"], reply.with_marker(str(payload["body"]), reply_id)
                )
        except gh.GitHubError as exc:
            if exc.permanent:
                return await self._give_up(ticket, f"reply_{exc.code}")
            raise
        await self._store.record_reply(ticket_id, attempt, url, now_ms=self._clock())
        await report(None)
        self._changed("tickets")

    async def _give_up(self, ticket: Row, reason: str) -> None:
        await self._outbox.drop(ticket, reason=reason)
        await self.reply_dropped(ticket["ticket_id"], ticket["attempt"], reason)

    async def reply_dropped(self, ticket_id: str, attempt: int, reason: str) -> None:
        """The outbox will not send this reply any more: the owner has to look."""
        await self._store.reply_failed(ticket_id, attempt, reason, now_ms=self._clock())
        self._changed("tickets")

    # ── 4. stop and restart ──────────────────────────────────────────────────

    async def stop(self, ticket_id: str, *, by: str) -> tuple[Row | None, bool]:
        """End a ticket: ``(the ticket, whether this call ended it)``."""
        stopped = await self._store.stop(ticket_id, by=by, now_ms=self._clock())
        ticket = await self._store.ticket(ticket_id)
        if stopped and ticket is not None:
            # In this order: nothing new is sent, then what runs is cancelled.
            await self._outbox.drop(ticket, reason=STOPPED_REASON)
            await self._cancel_turn(ticket)
            self._changed("tickets")
        return ticket, stopped

    async def recover(self) -> None:
        """At boot, before anything else runs."""
        await self._store.recover_interrupted(now_ms=self._clock())
        for ticket in await self._store.replying():
            state = await self._outbox.state(delivery_id(ticket["ticket_id"], ticket["attempt"]))
            if state is None:
                await self._stage(ticket["ticket_id"])
            elif state[0] == "dropped":
                await self.reply_dropped(
                    ticket["ticket_id"], ticket["attempt"], state[1] or "reply_not_sent"
                )
