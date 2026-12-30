"""Every statement that reads or writes ``work_changes``, and what each means for the ticket.

The owner's decision, a finished run and a publication are each decided by one
conditional statement that names the state and the ticket's stage it needs. The
other steps follow from what happens to the ticket: a run that ended, a newer
request, a stop. They name only the state they leave. A step and the ticket's
own move are one transaction, so of two callers racing for a change one wins,
and no crash leaves a change and its ticket telling different stories.
``note_pushed`` and ``note_pull`` move nothing: they put on record what has
happened already.

====================  ==========================  =============================
State                 Next                        Ticket
====================  ==========================  =============================
``writing``           ``ready``, ``failed``       ``running``
``ready``             ``approved``                ``needs_you``
``ready``             ``discarded``               then ``answered``
``ready``             ``superseded``              then ``queued``
``approved``          ``published``, ``ready``    ``replying``
any of those          ``discarded``               stopped
====================  ==========================  =============================

The functions that take a connection run inside a transaction of
``agentos.gateway.work_store``, whose steps they belong to.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from agentos.work.change import (
    APPROVED,
    CHANGE_DISCARDED,
    CHANGE_READY,
    DISCARDED,
    KEEP_LINES_DAYS,
    PUBLISH_REFUSALS,
    PUBLISHED,
    READY,
    SUPERSEDED,
    WRITING,
    Prepared,
    approval_digest,
)
from agentos.work.model import ANSWERED, NEEDS_YOU, QUEUED, REPLYING, RUNNING, Row

#: Spelled as the partial index spells it: only then SQLite uses that index.
_LIVE = "state IN ('writing','ready','approved')"
#: The ticket a transition is about: open, at the same attempt, in one stage.
_ITS_TICKET = (
    "EXISTS (SELECT 1 FROM work_tickets AS t WHERE t.ticket_id = work_changes.ticket_id "
    "AND t.attempt = work_changes.attempt AND t.stage = ? AND t.ended_at_ms IS NULL)"
)
_WAITING = "SELECT 1 FROM work_events WHERE ticket_id = ? AND attempt IS NULL AND mentioned = 1"
#: Whether a comment asks for a change. Any other request is a question.
ASKS_FOR_CHANGE = "reason IN ('change_request', 'owner_note')"
_WAITING_CHANGE = f"{_WAITING} AND {ASKS_FOR_CHANGE}"
_WAITING_QUESTION = f"{_WAITING} AND NOT {ASKS_FOR_CHANGE}"
#: The same for the ticket a statement on ``work_tickets`` is at.
CHANGE_WAITS = f"EXISTS ({_WAITING_CHANGE.replace('?', 'work_tickets.ticket_id')})"
QUESTION_WAITS = f"EXISTS ({_WAITING_QUESTION.replace('?', 'work_tickets.ticket_id')})"

#: ``?``, but no later than GitHub's own clock was seen to be, by the comments that were
#: recorded last. A gateway whose clock is ahead would else delete everything at once. So
#: in a repository where nobody writes nothing goes. What piles up there meanwhile are the
#: versions the owner's own notes ask for: all others begin with a comment.
_SURELY = (
    "MIN(?, COALESCE((SELECT MAX(created_at_ms) FROM (SELECT created_at_ms FROM work_events "
    "WHERE source = 'github' ORDER BY rowid DESC LIMIT 100)), 0))"
)
#: Whether the commit of a version has to stay at ``?``, and with it its changed lines. The
#: one that is being written has a commit before its row names it. ``updated_at_ms`` of one
#: that was discarded or replaced is when it was: only an approval lets anything be written
#: there afterwards.
_KEPT = (
    "(c.state = 'writing' OR (c.commit_sha IS NOT NULL AND ("
    "c.state NOT IN ('discarded', 'superseded') "
    "OR c.approved_at_ms IS NOT NULL OR c.pushed_at_ms IS NOT NULL "
    f"OR c.updated_at_ms + {KEEP_LINES_DAYS * 24 * 60 * 60 * 1000} > {_SURELY} "
    # The start of the next version, as start_point() has it, or of the one that is live.
    "OR (c.state = 'superseded' AND EXISTS (SELECT 1 FROM work_tickets AS t "
    "WHERE t.ticket_id = c.ticket_id AND t.ended_at_ms IS NULL) "
    "AND NOT EXISTS (SELECT 1 FROM work_changes AS n WHERE n.ticket_id = c.ticket_id "
    "AND n.attempt > c.attempt AND n.commit_sha IS NOT NULL "
    "AND n.state NOT IN ('ready', 'approved'))))))"
)


class ChangeRefusedError(Exception):
    """A decision that does not fit the change as it is now.

    *code* is ``not_found``, ``terms_changed`` or ``not_ready``, with the *state*
    the change is in.
    """

    def __init__(self, code: str, state: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.state = state


# ── inside the ticket's own transactions ─────────────────────────────────────


async def change_waits(conn: Any, ticket_id: str) -> bool:
    """Whether a request for a change waits: the next run is for that, unless changes are held."""
    return await _found(conn, _WAITING_CHANGE, ticket_id)


async def question_waits(conn: Any, ticket_id: str) -> bool:
    """Whether a request for an answer waits for a run."""
    return await _found(conn, _WAITING_QUESTION, ticket_id)


async def is_ready(conn: Any, ticket_id: str) -> bool:
    """Whether the owner still has to decide on a change of this ticket."""
    return await _found(
        conn,
        f"SELECT 1 FROM work_changes WHERE ticket_id = ? AND {_LIVE} AND state = 'ready'",
        ticket_id,
    )


async def begin(conn: Any, ticket_id: str, attempt: int, now_ms: int) -> None:
    """A run for a change was claimed."""
    await conn.execute(
        "INSERT INTO work_changes (ticket_id, attempt, state, created_at_ms, updated_at_ms) "
        "VALUES (?, ?, ?, ?, ?)",
        (ticket_id, attempt, WRITING, now_ms, now_ms),
    )


async def end_writing(conn: Any, ticket_id: str, attempt: int, reason: str, now_ms: int) -> None:
    """The run is over without a change. Nothing happens when it was not for one."""
    await conn.execute(
        "UPDATE work_changes SET state = 'failed', state_reason = ?, updated_at_ms = ? "
        "WHERE ticket_id = ? AND attempt = ? AND state = 'writing'",
        (reason, now_ms, ticket_id, attempt),
    )


async def supersede_ready(conn: Any, ticket_id: str, now_ms: int) -> None:
    """A newer request takes the place of a change nobody has decided on."""
    await conn.execute(
        "UPDATE work_changes SET state = 'superseded', state_reason = NULL, updated_at_ms = ? "
        f"WHERE ticket_id = ? AND {_LIVE} AND state = 'ready'",
        (now_ms, ticket_id),
    )


async def discard_live(conn: Any, ticket_id: str, now_ms: int) -> None:
    """The ticket was stopped: nothing more of it is published."""
    await conn.execute(
        f"UPDATE work_changes SET state = 'discarded', updated_at_ms = ? "
        f"WHERE ticket_id = ? AND {_LIVE}",
        (now_ms, ticket_id),
    )


async def discard_of_ended(conn: Any, now_ms: int) -> None:
    """The same for every ticket that the gateway ended itself."""
    await conn.execute(
        f"UPDATE work_changes SET state = 'discarded', updated_at_ms = ? WHERE {_LIVE} "
        "AND EXISTS (SELECT 1 FROM work_tickets AS t "
        "WHERE t.ticket_id = work_changes.ticket_id AND t.ended_at_ms IS NOT NULL)",
        (now_ms,),
    )


# ── the store ────────────────────────────────────────────────────────────────


class ChangeStore:
    """The changes over one :class:`~agentos.session.storage.SessionStorage`."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    # ── reading ──────────────────────────────────────────────────────────────

    async def _rows(self, sql: str, params: tuple[Any, ...]) -> list[Row]:
        async with self._storage.conn.execute(sql, params) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def get(self, ticket_id: str, attempt: int | None = None) -> Row | None:
        """One change, the latest by default.

        With its ticket's ``repo`` and ``number``, the ticket's
        ``latest_attempt`` at a change, and the owner's ``note`` it answers: two of them
        when the second was written before a run took the first.
        """
        only = "" if attempt is None else "AND c.attempt = ? "
        rows = await self._rows(
            "SELECT c.*, t.repo, t.number, "
            "(SELECT MAX(attempt) FROM work_changes WHERE ticket_id = c.ticket_id) "
            "AS latest_attempt, "
            "(SELECT group_concat(text, char(10, 10)) FROM (SELECT text FROM work_events "
            "WHERE ticket_id = c.ticket_id AND attempt = c.attempt AND kind = 'owner_note' "
            "ORDER BY received_at_ms, rowid)) AS note "
            "FROM work_changes AS c JOIN work_tickets AS t ON t.ticket_id = c.ticket_id "
            f"WHERE c.ticket_id = ? {only}ORDER BY c.attempt DESC LIMIT 1",
            (ticket_id,) if attempt is None else (ticket_id, attempt),
        )
        return rows[0] if rows else None

    async def latest(self, ticket_ids: Iterable[str]) -> dict[str, Row]:
        """``{attempt, state}`` of the latest change of each ticket that has one."""
        rows = await self._rows(
            "SELECT c.ticket_id, c.attempt, c.state FROM json_each(?) AS wanted "
            "JOIN work_changes AS c ON c.ticket_id = wanted.value AND c.attempt = "
            "(SELECT MAX(attempt) FROM work_changes WHERE ticket_id = wanted.value)",
            (json.dumps(list(ticket_ids)),),
        )
        return {row.pop("ticket_id"): row for row in rows}

    async def start_point(self, ticket_id: str) -> tuple[str | None, str | None]:
        """Where the next version starts: ``(the files of this commit, this parent)``.

        The files are those of the newest version since the last one the owner
        discarded, else of the newest published one: a discard drops the
        versions it had replaced too. The parent is the newest commit that was
        pushed, also when it was discarded later, so no version the owner did
        not approve is in the history of a public one. ``None``: the branch the
        repository starts from.
        """
        (row,) = await self._rows(
            "SELECT COALESCE((SELECT commit_sha FROM work_changes WHERE ticket_id = ?1 "
            "AND commit_sha IS NOT NULL AND attempt > COALESCE((SELECT MAX(attempt) "
            "FROM work_changes WHERE ticket_id = ?1 AND state = 'discarded'), 0) "
            "ORDER BY attempt DESC LIMIT 1), "
            "(SELECT commit_sha FROM work_changes WHERE ticket_id = ?1 "
            "AND state = 'published' ORDER BY attempt DESC LIMIT 1)) AS files, "
            "(SELECT commit_sha FROM work_changes WHERE ticket_id = ?1 "
            "AND pushed_at_ms IS NOT NULL ORDER BY attempt DESC LIMIT 1) AS parent",
            (ticket_id,),
        )
        return row["files"], row["parent"]

    async def asked_again(self, ticket_id: str) -> bool:
        """Whether a request for a change came in that no run has taken yet."""
        return bool(await self._rows(f"{_WAITING_CHANGE} LIMIT 1", (ticket_id,)))

    async def base_of(self, ticket_id: str, commit: str) -> tuple[str, str]:
        """The branch, and the commit of it, that the version *commit* was made on."""
        (row,) = await self._rows(
            "SELECT base_branch, base_sha FROM work_changes WHERE ticket_id = ? "
            "AND commit_sha = ? ORDER BY attempt LIMIT 1",
            (ticket_id, commit),
        )
        return row["base_branch"], row["base_sha"]

    async def kept(self, *, now_ms: int) -> set[tuple[str, int]]:
        """The versions whose commit has to stay: ``(ticket, attempt)``.

        All that were finished, but for those that were discarded or replaced
        :data:`KEEP_LINES_DAYS` ago. Of these stays what was approved once, as it may
        be public although no push is on record, and what a version starts from that is
        live or still to come: :meth:`start_point`, for as long as the ticket is open.
        """
        rows = await self._rows(
            f"SELECT c.ticket_id, c.attempt FROM work_changes AS c WHERE {_KEPT}",
            (now_ms,),
        )
        return {(row["ticket_id"], row["attempt"]) for row in rows}

    async def lines_kept(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool:
        """Whether the changed lines of a version can still be read. The rule of :meth:`kept`."""
        return bool(
            await self._rows(
                "SELECT 1 FROM work_changes AS c WHERE c.ticket_id = ? AND c.attempt = ? "
                f"AND {_KEPT}",
                (ticket_id, attempt, now_ms),
            )
        )

    # ── the gateway's steps ──────────────────────────────────────────────────

    async def ready(
        self, ticket_id: str, attempt: int, prepared: Prepared, *, now_ms: int
    ) -> str | None:
        """The run has finished a change, and the ticket waits for the owner with it.

        The state it is in then: ``ready``, or ``superseded`` when another
        change was asked for meanwhile, which runs next. ``None`` when this run
        is not the ticket's any more.

        Shown, and approved, with the pull request its commit goes into: the one of the
        newest earlier version that has one, whatever became of that version.
        """
        async with self._storage.transaction() as conn:
            async with conn.execute(
                "SELECT t.repo, p.pull_number, p.pull_url FROM work_tickets AS t "
                "LEFT JOIN work_changes AS p ON p.ticket_id = t.ticket_id "
                "AND p.attempt < ? AND p.pull_number IS NOT NULL "
                "WHERE t.ticket_id = ? ORDER BY p.attempt DESC LIMIT 1",
                (attempt, ticket_id),
            ) as cur:
                known = await cur.fetchone()
            if known is None:
                return None
            fields = {
                **prepared.columns(),
                "pull_number": known["pull_number"],
                "pull_url": known["pull_url"],
            }
            fields["digest"] = approval_digest(
                {**fields, "ticket_id": ticket_id, "attempt": attempt, "repo": known["repo"]}
            )
            if not await _step(
                conn, ticket_id, attempt, WRITING, READY, stage=RUNNING, now_ms=now_ms, **fields
            ):
                return None
            return await _wait_for_owner(conn, ticket_id, CHANGE_READY, now_ms)

    async def note_pushed(
        self, ticket_id: str, attempt: int, *, head_repo: str, now_ms: int
    ) -> bool:
        """The commit is public now, in the fork *head_repo*; whether to go on publishing.

        On record for every change that was approved once, as the push may have
        overtaken a stop or an end of the approval. ``False`` then: publish no more.
        """
        async with self._storage.transaction() as conn:
            row = await _change(conn, ticket_id, attempt)
            await conn.execute(
                "UPDATE work_changes SET pushed_at_ms = COALESCE(pushed_at_ms, ?), "
                "head_repo = ?, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND approved_at_ms IS NOT NULL",
                (now_ms, head_repo, now_ms, ticket_id, attempt),
            )
            return bool(row["state"] == APPROVED)

    async def note_pull(
        self, ticket_id: str, attempt: int, *, pull_number: int, pull_url: str, now_ms: int
    ) -> bool:
        """A stop or the end of the approval overtook a pull request that is there all the same.

        ``False`` when nothing was written: only on a change that was approved once and
        is over. The number is among what an approval covers, so on a change that is
        approved or can be, it would make another one of it.
        """
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_changes SET pull_number = ?, pull_url = ?, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND state IN ('discarded', 'superseded') "
                "AND approved_at_ms IS NOT NULL AND pull_number IS NULL",
                (pull_number, pull_url, now_ms, ticket_id, attempt),
            )
            return bool(cur.rowcount)

    async def published(
        self,
        ticket_id: str,
        attempt: int,
        *,
        pull_number: int,
        pull_url: str,
        reply: str,
        now_ms: int,
    ) -> bool:
        """The pull request is there; *reply* is what the ticket owes the issue now."""
        async with self._storage.transaction() as conn:
            row = await _change(conn, ticket_id, attempt)
            if not await _step(
                conn,
                ticket_id,
                attempt,
                APPROVED,
                PUBLISHED,
                stage=REPLYING,
                now_ms=now_ms,
                pushed_at_ms=row["pushed_at_ms"] or now_ms,
                pull_number=pull_number,
                pull_url=pull_url,
            ):
                return False
            await _move_ticket(conn, ticket_id, REPLYING, None, now_ms, answer_text=reply)
            return True

    async def refuse_publish(
        self, ticket_id: str, attempt: int, reason: str, *, now_ms: int
    ) -> str | None:
        """Publishing cannot work: the approval is void and the owner decides again.

        Without its digest the approval covers nothing any more. When and by whom
        it was given stays: the commit may have been pushed. Answers as
        :meth:`ready` does.
        """
        if reason not in PUBLISH_REFUSALS:
            raise ValueError("not a reason for a change that cannot be published")
        async with self._storage.transaction() as conn:
            if not await _step(
                conn,
                ticket_id,
                attempt,
                APPROVED,
                READY,
                stage=REPLYING,
                now_ms=now_ms,
                state_reason=reason,
                approved_digest=None,
            ):
                return None
            return await _wait_for_owner(conn, ticket_id, reason, now_ms)

    # ── the owner's decisions ────────────────────────────────────────────────

    async def approve(
        self, ticket_id: str, attempt: int, *, commit: str, digest: str, by: str, now_ms: int
    ) -> bool:
        """Let exactly this change be published. ``False`` when that was decided before.

        *digest* has to be the one of the row as it is now, and of the row as the
        gateway wrote it.
        """
        async with self._storage.transaction() as conn:
            row = await _change(conn, ticket_id, attempt)
            decided = row["state"] in (APPROVED, PUBLISHED)
            if not decided and row["state"] != READY:
                raise ChangeRefusedError("not_ready", row["state"])
            covers = row["approved_digest"] if decided else approval_digest(row)
            if row["commit_sha"] != commit or not row["digest"] == covers == digest:
                raise ChangeRefusedError("terms_changed", row["state"])
            if decided:
                return False
            if not await _step(
                conn,
                ticket_id,
                attempt,
                READY,
                APPROVED,
                stage=NEEDS_YOU,
                now_ms=now_ms,
                approved_digest=digest,
                approved_at_ms=now_ms,
                approved_by=by,
            ):
                raise ChangeRefusedError("not_ready", row["state"])
            await _move_ticket(conn, ticket_id, REPLYING, None, now_ms)
            return True

    async def revise(self, ticket_id: str, attempt: int, note: str, *, now_ms: int) -> None:
        """Ask for another version: *note* joins the ticket as the owner's own request.

        On the latest change while it waits for a decision, after its run
        failed, or when the request that replaced it came to nothing. The
        version it is about is void at once.
        """
        async with self._storage.transaction() as conn:
            row = await _change(conn, ticket_id, attempt)
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = 'queued', stage_reason = NULL, tries = 0, "
                "updated_at_ms = ? WHERE ticket_id = ? AND ended_at_ms IS NULL "
                "AND stage IN ('needs_you', 'answered') AND EXISTS (SELECT 1 FROM work_changes "
                "AS c WHERE c.ticket_id = work_tickets.ticket_id AND c.attempt = ? "
                "AND c.state IN ('ready', 'failed', 'superseded')) "
                "AND NOT EXISTS (SELECT 1 FROM work_changes AS n "
                "WHERE n.ticket_id = work_tickets.ticket_id AND n.attempt > ?)",
                (now_ms, ticket_id, attempt, attempt),
            )
            if not cur.rowcount:
                raise ChangeRefusedError("not_ready", row["state"])
            await supersede_ready(conn, ticket_id, now_ms)
            await conn.execute(
                "INSERT INTO work_events (event_id, source, thread_key, kind, mentioned, text, "
                "created_at_ms, received_at_ms, decision, reason, policy_version, ticket_id) "
                "SELECT ?, 'owner', thread_key, 'owner_note', 1, ?, ?, ?, 'joined', "
                "'owner_note', 'owner', ticket_id FROM work_tickets WHERE ticket_id = ?",
                # With the time: the note before may still wait, and both go to the next run.
                (f"owner:{ticket_id}:{attempt}:{now_ms}", note, now_ms, now_ms, ticket_id),
            )

    async def discard(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool:
        """Publish nothing more of this change. ``False`` when it was discarded before.

        A commit that was pushed before stays public: see ``pushed_at_ms``.
        """
        async with self._storage.transaction() as conn:
            row = await _change(conn, ticket_id, attempt)
            if row["state"] == DISCARDED:
                return False
            if not await _step(
                conn, ticket_id, attempt, READY, DISCARDED, stage=NEEDS_YOU, now_ms=now_ms
            ):
                raise ChangeRefusedError("not_ready", row["state"])
            if await _found(conn, _WAITING, ticket_id):
                await _move_ticket(conn, ticket_id, QUEUED, None, now_ms)
            else:
                await _move_ticket(conn, ticket_id, ANSWERED, CHANGE_DISCARDED, now_ms)
            return True


# ── one transition ───────────────────────────────────────────────────────────


async def _found(conn: Any, sql: str, ticket_id: str) -> bool:
    async with conn.execute(f"{sql} LIMIT 1", (ticket_id,)) as cur:
        return await cur.fetchone() is not None


async def _change(conn: Any, ticket_id: str, attempt: int) -> Row:
    async with conn.execute(
        "SELECT c.*, t.repo FROM work_changes AS c JOIN work_tickets AS t "
        "ON t.ticket_id = c.ticket_id WHERE c.ticket_id = ? AND c.attempt = ?",
        (ticket_id, attempt),
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        raise ChangeRefusedError("not_found")
    return dict(row)


async def _step(
    conn: Any,
    ticket_id: str,
    attempt: int,
    leaves: str,
    to: str,
    *,
    stage: str,
    now_ms: int,
    **fields: Any,
) -> bool:
    """The one statement that decides: from *leaves* to *to*, while the ticket is in *stage*."""
    values = {"state_reason": None, **fields, "state": to, "updated_at_ms": now_ms}
    cur = await conn.execute(
        f"UPDATE work_changes SET {', '.join(f'{name} = ?' for name in values)} "
        f"WHERE ticket_id = ? AND attempt = ? AND state = ? AND {_ITS_TICKET}",
        (*values.values(), ticket_id, attempt, leaves, stage),
    )
    return bool(cur.rowcount)


async def _move_ticket(
    conn: Any, ticket_id: str, stage: str, reason: str | None, now_ms: int, **fields: Any
) -> None:
    """The ticket's side of a step that has just been decided."""
    values = {**fields, "stage": stage, "stage_reason": reason, "tries": 0, "updated_at_ms": now_ms}
    await conn.execute(
        f"UPDATE work_tickets SET {', '.join(f'{name} = ?' for name in values)} "
        "WHERE ticket_id = ?",
        (*values.values(), ticket_id),
    )


async def _wait_for_owner(conn: Any, ticket_id: str, reason: str, now_ms: int) -> str:
    """The change is ready. A request for another one that waits already goes first."""
    if await change_waits(conn, ticket_id):
        await supersede_ready(conn, ticket_id, now_ms)
        await _move_ticket(conn, ticket_id, QUEUED, None, now_ms)
        return SUPERSEDED
    await _move_ticket(conn, ticket_id, NEEDS_YOU, reason, now_ms)
    return READY
