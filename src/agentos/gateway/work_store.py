"""Every statement that reads or writes the GitHub work tables.

Each change of a ticket is one transaction that names the state it leaves
(attempt, stage, still open), so of two callers racing for one transition one
wins, and a crash between two transitions leaves a state the next boot knows
how to continue (:meth:`WorkStore.recover_interrupted`, :meth:`WorkStore.replying`).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from agentos.gateway import work_change_store as changes
from agentos.work.change import CHANGE_REQUEST, PUT_BACK
from agentos.work.model import (
    ACCEPTED,
    ANSWERED,
    JOINED,
    MAX_EVENT_TEXT,
    MAX_REFUSED_TEXT,
    MAX_TRIES,
    NEEDS_YOU,
    QUEUED,
    REFUSED,
    REPLYING,
    RUNNING,
    STOPPED,
    TICKET_TOOLS,
    Comment,
    Decision,
    Policy,
    Row,
    cut,
)
from agentos.work.policy import decide

DAY_MS = 24 * 60 * 60 * 1000
#: ``attempt`` of a comment no run will take: its author may not ask any more.
NEVER_RUN = 0

_EVENT_COLUMNS = (
    "event_id, source, thread_key, kind, actor_id, actor_login, mentioned, text, url, "
    "created_at_ms, received_at_ms, decision, reason, policy_version, ticket_id, attempt"
)
_TICKET_COLUMNS = (
    "ticket_id, source, thread_key, repo, number, is_pull, title, url, stage, stage_reason, "
    "origin_event_id, grant_json, agent_id, session_key, attempt, tries, answer_text, "
    "reply_url, created_at_ms, updated_at_ms, ended_at_ms, ended_by"
)
#: A comment that asked for a run and has not been in one yet.
_WAITING_REQUEST = (
    "SELECT 1 FROM work_events WHERE ticket_id = ? AND attempt IS NULL AND mentioned = 1 LIMIT 1"
)
#: A change waits, and the last run answered a question beside it.
_BESIDE_A_CHANGE = (
    f"{changes.CHANGE_WAITS} AND NOT EXISTS (SELECT 1 FROM work_changes AS c "
    "WHERE c.ticket_id = work_tickets.ticket_id AND c.attempt = work_tickets.attempt)"
)
_RUNNING = (
    "SELECT ticket_id, attempt, tries FROM work_tickets "
    "WHERE stage = 'running' AND ended_at_ms IS NULL"
)


def session_key_for(agent_id: str, repo: str, number: int, ticket_id: str, attempt: int) -> str:
    """The session of one run, used by no other.

    The ``channel`` token keeps ``MEMORY.md``, ``USER.md`` and memory recall
    out of its prompt.
    """
    slug = "".join(ch if ch.isalnum() else "-" for ch in repo.lower())
    return f"agent:{agent_id}:github:channel:{slug}-{number}:{ticket_id}-{attempt}"


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


class WorkStore:
    """The work tables over one :class:`~agentos.session.storage.SessionStorage`."""

    def __init__(self, storage: Any, *, new_id: Callable[[], str] = _new_id) -> None:
        self._storage = storage
        self._new_id = new_id

    # ── reading ──────────────────────────────────────────────────────────────

    async def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[Row]:
        async with self._storage.conn.execute(sql, tuple(params)) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def source(self, source: str) -> Row | None:
        rows = await self._rows("SELECT * FROM work_sources WHERE source = ?", (source,))
        return rows[0] if rows else None

    async def ticket(self, ticket_id: str) -> Row | None:
        rows = await self._rows(
            f"SELECT {_TICKET_COLUMNS} FROM work_tickets WHERE ticket_id = ?", (ticket_id,)
        )
        return rows[0] if rows else None

    async def known_events(self, event_ids: Iterable[str]) -> set[str]:
        wanted = json.dumps(list(event_ids))
        rows = await self._rows(
            "SELECT event_id FROM work_events WHERE event_id IN (SELECT value FROM json_each(?))",
            (wanted,),
        )
        return {str(row["event_id"]) for row in rows}

    async def open_threads(self, source: str, thread_keys: Iterable[str]) -> set[str]:
        """Which of *thread_keys* have an open ticket."""
        rows = await self._rows(
            "SELECT thread_key FROM work_tickets WHERE source = ? "
            "AND thread_key IN (SELECT value FROM json_each(?)) AND ended_at_ms IS NULL",
            (source, json.dumps(sorted(set(thread_keys)))),
        )
        return {str(row["thread_key"]) for row in rows}

    async def tickets(
        self,
        *,
        limit: int,
        before: tuple[int, int] | None = None,
        stage: str | None = None,
    ) -> list[Row]:
        """Tickets, newest first, each with its ``row_id`` for the next page; of one *stage*."""
        where, params = _page("created_at_ms", before)
        if stage is not None:
            where = f"{where} AND stage = ?" if where else " WHERE stage = ?"
            params = (*params, stage)
        return await self._rows(
            f"SELECT {_TICKET_COLUMNS}, rowid AS row_id FROM work_tickets{where} "
            "ORDER BY created_at_ms DESC, rowid DESC LIMIT ?",
            (*params, limit),
        )

    async def events(
        self,
        *,
        limit: int,
        before: tuple[int, int] | None = None,
        ticket_id: str | None = None,
    ) -> list[Row]:
        """Decided comments, newest first; of one ticket when it is named."""
        where, params = _page("received_at_ms", before)
        if ticket_id is not None:
            where = f"{where} AND ticket_id = ?" if where else " WHERE ticket_id = ?"
            params = (*params, ticket_id)
        return await self._rows(
            f"SELECT {_EVENT_COLUMNS}, rowid AS row_id FROM work_events{where} "
            "ORDER BY received_at_ms DESC, rowid DESC LIMIT ?",
            (*params, limit),
        )

    async def run_events(self, ticket_id: str, attempt: int) -> list[Row]:
        """The comments one run answers, oldest first."""
        return await self._rows(
            f"SELECT {_EVENT_COLUMNS} FROM work_events WHERE ticket_id = ? AND attempt = ? "
            "ORDER BY created_at_ms ASC, rowid ASC",
            (ticket_id, attempt),
        )

    async def earlier(self, ticket: Row, *, allowed_ids: Iterable[int], limit: int) -> list[Row]:
        """What a run may know of its thread besides its own comments, oldest first.

        Stored comments by people who may ask now, and the replies that were
        really posted (``replied`` is true on those). ``waits`` is true on a request
        for a change that no run has taken. Nothing else: no session
        is read. Only what belongs to this ticket, or came in since the last
        one of the thread ended: ending a ticket is how the owner makes the
        agent forget.
        """
        comments = await self._rows(
            "SELECT actor_login, text, mentioned, created_at_ms, 0 AS replied, "
            f"(attempt IS NULL AND {changes.ASKS_FOR_CHANGE}) AS waits FROM work_events "
            "WHERE thread_key = ?1 AND decision != 'refused' "
            "AND actor_id IN (SELECT value FROM json_each(?2)) "
            "AND ((ticket_id = ?3 AND attempt IS NOT ?4) OR (ticket_id IS NULL "
            "AND received_at_ms > COALESCE((SELECT MAX(ended_at_ms) FROM work_tickets "
            "WHERE thread_key = ?1), 0))) "
            "ORDER BY created_at_ms DESC LIMIT ?5",
            (
                ticket["thread_key"],
                json.dumps(sorted(allowed_ids)),
                ticket["ticket_id"],
                ticket["attempt"],
                limit,
            ),
        )
        replies = await self._rows(
            "SELECT '' AS actor_login, body AS text, 0 AS mentioned, "
            "posted_at_ms AS created_at_ms, 1 AS replied, 0 AS waits FROM work_replies "
            "WHERE thread_key = ? AND ticket_id = ? ORDER BY posted_at_ms DESC LIMIT ?",
            (ticket["thread_key"], ticket["ticket_id"], limit),
        )
        merged = sorted(comments + replies, key=lambda row: row["created_at_ms"])
        return merged[-limit:]

    async def owner_notes(self, ticket: Row, *, limit: int) -> list[Row]:
        """What the owner asked for in earlier runs of *ticket*, oldest first.

        Only for a run that writes a change. For one that answers there are
        none: its answer is public, and the notes are not. Apart from
        :meth:`earlier`, so talk in the thread never pushes one out.
        """
        rows = await self._rows(
            "SELECT text, created_at_ms FROM work_events WHERE ticket_id = ?1 "
            "AND kind = 'owner_note' AND attempt < ?2 AND EXISTS (SELECT 1 FROM work_changes "
            "WHERE ticket_id = ?1 AND attempt = ?2) ORDER BY received_at_ms DESC LIMIT ?3",
            (ticket["ticket_id"], ticket["attempt"], limit),
        )
        return rows[::-1]

    async def next_queued(self, repo: str, *, changes_held: bool = True) -> Row | None:
        """The ticket of *repo* whose turn it is.

        The one that has waited longest, those whose next run is an answer first:
        a change takes much longer than that, so a question waits for the one
        under way and for no other. What keeps questions from holding changes back
        for good is ``[work] max_runs_per_day``: 20 of both together by default, and
        an answer takes ten minutes at most.

        While runs for a change are held, a ticket where somebody asked a question
        too has its turn for that one. Any other that :meth:`claim_run` put aside for
        the hold is passed over.
        """
        for due in (
            f"(NOT {changes.CHANGE_WAITS} OR (?2 AND {changes.QUESTION_WAITS}))",
            "(stage_reason IS NOT 'change_held' OR NOT ?2)",
        ):
            rows = await self._rows(
                f"SELECT {_TICKET_COLUMNS} FROM work_tickets WHERE stage = 'queued' "
                f"AND ended_at_ms IS NULL AND lower(repo) = ?1 AND {due} "
                "ORDER BY updated_at_ms ASC LIMIT 1",
                (repo.lower(), changes_held),
            )
            if rows:
                return rows[0]
        return None

    async def replying(self, limit: int = 200) -> list[Row]:
        """Tickets whose answer is saved and whose reply is not recorded."""
        return await self._rows(
            f"SELECT {_TICKET_COLUMNS} FROM work_tickets "
            "WHERE stage = 'replying' AND ended_at_ms IS NULL ORDER BY updated_at_ms ASC LIMIT ?",
            (limit,),
        )

    # ── the source ───────────────────────────────────────────────────────────

    async def set_source(self, source: str, *, now_ms: int, **fields: Any) -> None:
        """Set *fields* of the source's row, which is made when there is none."""
        async with self._storage.transaction() as conn:
            await _upsert_source(conn, source, now_ms, fields)

    async def note_failure(self, source: str, *, now_ms: int, error: str) -> int:
        """Record a failed read; how many in a row that makes. The cursor stays."""
        async with self._storage.transaction() as conn:
            await conn.execute(
                "INSERT INTO work_sources (source, last_error, failures, updated_at_ms) "
                "VALUES (?, ?, 1, ?) ON CONFLICT(source) DO UPDATE SET "
                "last_error = excluded.last_error, failures = failures + 1, "
                "updated_at_ms = excluded.updated_at_ms",
                (source, error[:500], now_ms),
            )
        row = await self.source(source)
        return int(row["failures"]) if row else 1

    # ── events and tickets ───────────────────────────────────────────────────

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
    ) -> list[tuple[Comment, Decision]]:
        """Decide *comments* and move the cursor past them, all in one transaction.

        A comment already on record is not decided again. Returns what was
        decided and stored now.
        """
        decided: list[tuple[Comment, Decision]] = []
        async with self._storage.transaction() as conn:
            for comment in comments:
                if await _exists(
                    conn, "SELECT 1 FROM work_events WHERE event_id = ?", comment.event_id
                ):
                    continue
                async with conn.execute(
                    "SELECT ticket_id, stage FROM work_tickets "
                    "WHERE source = ? AND thread_key = ? AND ended_at_ms IS NULL",
                    (source, comment.thread_key),
                ) as cur:
                    ticket = await cur.fetchone()
                async with conn.execute(
                    "SELECT COUNT(*) FROM (SELECT 1 FROM work_events WHERE source = ? "
                    "AND received_at_ms > ? AND mentioned = 1 AND ticket_id IS NOT NULL LIMIT ?)",
                    (source, now_ms - DAY_MS, policy.max_per_day),
                ) as cur:
                    accepted = int((await cur.fetchone())[0])
                decision = decide(
                    comment,
                    policy,
                    ticket_open=ticket is not None,
                    accepted_last_day=accepted,
                    changes_last_day=await _changes_last_day(conn, source, policy, now_ms),
                )
                if not decision.stored:
                    continue
                ticket_id: str | None = None
                if decision.outcome == ACCEPTED:
                    ticket_id = self._new_id()
                    await self._open_ticket(
                        conn, ticket_id, source, repo, agent_id, policy, comment, now_ms
                    )
                elif decision.outcome == JOINED and ticket is not None:
                    ticket_id = str(ticket["ticket_id"])
                    await conn.execute(
                        "UPDATE work_tickets SET title = ? WHERE ticket_id = ?",
                        (cut(comment.title, 300), ticket_id),
                    )
                    if decision.reason == CHANGE_REQUEST:
                        await changes.supersede_ready(conn, ticket_id, now_ms)
                    if (
                        decision.starts_run
                        and ticket["stage"] in (ANSWERED, NEEDS_YOU)
                        # A question waits as long as the owner has a change to decide on.
                        and not await changes.is_ready(conn, ticket_id)
                    ):
                        # A new request for a change is not the one that was tried.
                        tries = "0" if decision.reason == CHANGE_REQUEST else _unless_cut_off()
                        await conn.execute(
                            f"UPDATE work_tickets SET stage = ?, stage_reason = NULL, "
                            f"tries = {tries}, updated_at_ms = ? WHERE ticket_id = ?",
                            (QUEUED, now_ms, ticket_id),
                        )
                limit = MAX_REFUSED_TEXT if decision.outcome == REFUSED else MAX_EVENT_TEXT
                await conn.execute(
                    f"INSERT INTO work_events ({_EVENT_COLUMNS}) "
                    "VALUES (?, ?, ?, 'comment', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                    (
                        comment.event_id,
                        source,
                        comment.thread_key,
                        comment.actor_id,
                        comment.actor_login,
                        int(decision.mentioned),
                        cut(comment.text, limit),
                        comment.url,
                        comment.created_at_ms,
                        now_ms,
                        decision.outcome,
                        decision.reason,
                        policy.version,
                        ticket_id,
                    ),
                )
                decided.append((comment, decision))
            await _upsert_source(
                conn, source, now_ms, {"cursors_json": json.dumps(cursors, sort_keys=True)}
            )
        return decided

    async def _open_ticket(
        self,
        conn: Any,
        ticket_id: str,
        source: str,
        repo: str,
        agent_id: str,
        policy: Policy,
        comment: Comment,
        now_ms: int,
    ) -> None:
        grant = {
            "actor_id": comment.actor_id,
            "actor_login": comment.actor_login,
            "event_id": comment.event_id,
            "policy_version": policy.version,
            "accept_mode": policy.accept_mode,
            "tools": sorted(TICKET_TOOLS),
            "granted_at_ms": now_ms,
        }
        await conn.execute(
            "INSERT INTO work_tickets (ticket_id, source, thread_key, repo, number, is_pull, "
            "title, url, stage, origin_event_id, grant_json, agent_id, "
            "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ticket_id,
                source,
                comment.thread_key,
                repo,
                comment.number,
                int(comment.is_pull),
                cut(comment.title, 300),
                comment.thread_url,
                QUEUED,
                comment.event_id,
                json.dumps(grant, sort_keys=True),
                agent_id,
                now_ms,
                now_ms,
            ),
        )

    # ── one run ──────────────────────────────────────────────────────────────

    async def claim_run(
        self,
        ticket_id: str,
        *,
        allowed_ids: Iterable[int],
        change_ids: Iterable[int] | None = None,
        now_ms: int,
    ) -> tuple[Row | None, list[Row], int]:
        """Start the next attempt of a queued ticket, with every comment waiting for one.

        Comments whose author is not in *allowed_ids* any more are refused
        first; a ticket left without a request waits for the owner. The try is
        counted here, before anything runs. ``(the ticket, its comments, how
        many were refused)``; no ticket when nothing was claimed.

        A run is for a change when a comment it takes asks for one, or the
        owner's note does: its row in ``work_changes`` starts here. *change_ids*
        are the people who may ask for one now, looked at as *allowed_ids* are.
        ``None``: such runs are held. Then a run answers the questions that wait and
        leaves the request for a change where it is, and a ticket without a question
        stays queued with ``change_held``.
        """
        async with self._storage.transaction() as conn:
            async with conn.execute(
                "SELECT agent_id, repo, number, attempt FROM work_tickets "
                "WHERE ticket_id = ? AND stage = ? AND ended_at_ms IS NULL",
                (ticket_id, QUEUED),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None, [], 0
            cur = await conn.execute(
                "UPDATE work_events SET decision = ?, reason = 'sender_not_allowed', attempt = ? "
                "WHERE ticket_id = ? AND attempt IS NULL AND actor_id IS NOT NULL "
                "AND actor_id NOT IN (SELECT value FROM json_each(?))",
                (REFUSED, NEVER_RUN, ticket_id, json.dumps(sorted(allowed_ids))),
            )
            refused = int(cur.rowcount)
            no_change = 0
            if change_ids is not None:
                cur = await conn.execute(
                    "UPDATE work_events SET decision = ?, reason = 'change_not_allowed', "
                    "attempt = ? WHERE ticket_id = ? AND attempt IS NULL "
                    "AND reason = 'change_request' "
                    "AND actor_id NOT IN (SELECT value FROM json_each(?))",
                    (REFUSED, NEVER_RUN, ticket_id, json.dumps(sorted(change_ids))),
                )
                no_change = int(cur.rowcount)
                refused += no_change
            if not await _exists(conn, _WAITING_REQUEST, ticket_id):
                why = "change_not_allowed" if no_change else "sender_not_allowed"
                await conn.execute(
                    "UPDATE work_tickets SET stage = ?, stage_reason = ?, "
                    "updated_at_ms = ? WHERE ticket_id = ?",
                    (NEEDS_YOU, why, now_ms, ticket_id),
                )
                return None, [], refused
            for_change = await changes.change_waits(conn, ticket_id)
            left_out = ""
            if for_change and change_ids is None:
                if not await changes.question_waits(conn, ticket_id):
                    await conn.execute(
                        "UPDATE work_tickets SET stage_reason = 'change_held' WHERE ticket_id = ?",
                        (ticket_id,),
                    )
                    return None, [], refused
                for_change, left_out = False, f" AND NOT {changes.ASKS_FOR_CHANGE}"
            attempt = int(row["attempt"]) + 1
            session = session_key_for(
                row["agent_id"], row["repo"], row["number"], ticket_id, attempt
            )
            await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = NULL, attempt = ?, "
                "tries = tries + 1, session_key = ?, answer_text = NULL, updated_at_ms = ? "
                "WHERE ticket_id = ?",
                (RUNNING, attempt, session, now_ms, ticket_id),
            )
            await conn.execute(
                "UPDATE work_events SET attempt = ? "
                f"WHERE ticket_id = ? AND attempt IS NULL{left_out}",
                (attempt, ticket_id),
            )
            if for_change:
                await changes.begin(conn, ticket_id, attempt, now_ms)
        return await self.ticket(ticket_id), await self.run_events(ticket_id, attempt), refused

    async def release_run(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool:
        """Put back a run the gateway itself cut short; it does not count as a try."""
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, tries = tries - 1, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND stage = ? AND ended_at_ms IS NULL",
                (QUEUED, now_ms, ticket_id, attempt, RUNNING),
            )
            if cur.rowcount:
                await _unclaim(conn, ticket_id, attempt)
                await changes.end_writing(conn, ticket_id, attempt, PUT_BACK, now_ms)
            return bool(cur.rowcount)

    async def save_answer(self, ticket_id: str, attempt: int, text: str, *, now_ms: int) -> bool:
        """Keep the answer of the run that just ended; ``False`` once the ticket was stopped.

        Never of a run for a change: what that one writes, the owner sees first.
        """
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, answer_text = ?, "
                f"tries = {_tries('tries - 1')}, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND stage = ? AND ended_at_ms IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM work_changes AS c "
                "WHERE c.ticket_id = work_tickets.ticket_id AND c.attempt = work_tickets.attempt)",
                (REPLYING, text, now_ms, ticket_id, attempt, RUNNING),
            )
            return bool(cur.rowcount)

    async def fail_run(
        self, ticket_id: str, attempt: int, reason: str, *, now_ms: int, changes_held: bool = False
    ) -> bool:
        """The run gave no answer: the ticket waits for the owner, or for a waiting request.

        *changes_held*: not for a request for a change. Its run may be long in coming, and
        until then nobody would learn of the failure. See :meth:`resume_changes`.
        """
        async with self._storage.transaction() as conn:
            await changes.end_writing(conn, ticket_id, attempt, reason, now_ms)
            return await _settle(
                conn, ticket_id, attempt, RUNNING, NEEDS_YOU, reason, now_ms, changes_held
            )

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
    ) -> bool:
        """The reply will not be posted: the answer stays on the ticket for the owner.

        *changes_held* is that of :meth:`fail_run`. A ticket that goes back to the
        queue says so when it is not of *repo*, the one that is read now.
        """
        async with self._storage.transaction() as conn:
            if url:
                await conn.execute(
                    "UPDATE work_tickets SET reply_url = ? WHERE ticket_id = ? AND attempt = ?",
                    (url, ticket_id, attempt),
                )
            moved = await _settle(
                conn, ticket_id, attempt, REPLYING, NEEDS_YOU, reason, now_ms, changes_held
            )
            if moved and repo is not None:
                await _mark_elsewhere(conn, repo)
            return moved

    async def note_reply_error(self, ticket_id: str, attempt: int, error: str) -> bool:
        """Why the last try to post failed, while the ticket is still ``replying``.

        ``False`` when that is what it says already.
        """
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage_reason = ?1 WHERE ticket_id = ?2 AND attempt = ?3 "
                "AND stage = ?4 AND ended_at_ms IS NULL AND stage_reason IS NOT ?1",
                (error[:200], ticket_id, attempt, REPLYING),
            )
            return bool(cur.rowcount)

    async def record_reply(
        self, ticket_id: str, attempt: int, *, body: str, url: str, posted_at_ms: int, now_ms: int
    ) -> bool:
        """The reply is on GitHub at *url*. Kept when the ticket was stopped meanwhile."""
        async with self._storage.transaction() as conn:
            await conn.execute(
                "INSERT OR IGNORE INTO work_replies "
                "(ticket_id, attempt, thread_key, body, url, posted_at_ms) "
                "SELECT ticket_id, ?, thread_key, ?, ?, ? FROM work_tickets WHERE ticket_id = ?",
                (attempt, body, url, posted_at_ms, ticket_id),
            )
            await conn.execute(
                "UPDATE work_tickets SET reply_url = ? WHERE ticket_id = ? AND attempt = ?",
                (url, ticket_id, attempt),
            )
            return await _settle(conn, ticket_id, attempt, REPLYING, ANSWERED, None, now_ms)

    async def resume_changes(self, repo: str, *, now_ms: int) -> bool:
        """Changes are not held: queue the tickets where one waits behind a failed answer.

        One that is queued already waits for its turn alone from now on, and says so.
        """
        held = "stage = 'queued' AND stage_reason = 'change_held' AND lower(repo) = ?1"
        waiting = (
            "stage = 'needs_you' AND ended_at_ms IS NULL AND lower(repo) = ?1 "
            f"AND {changes.CHANGE_WAITS}"
        )
        if not await self._rows(
            f"SELECT 1 FROM work_tickets WHERE ({held}) OR ({waiting}) LIMIT 1", (repo.lower(),)
        ):
            return False
        async with self._storage.transaction() as conn:
            told = await conn.execute(
                f"UPDATE work_tickets SET stage_reason = NULL WHERE {held}", (repo.lower(),)
            )
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = 'queued', stage_reason = NULL, "
                f"tries = {_unless_cut_off()}, updated_at_ms = ?2 WHERE {waiting}",
                (repo.lower(), now_ms),
            )
            return bool(told.rowcount or cur.rowcount)

    # ── stop and restart ─────────────────────────────────────────────────────

    async def stop(self, ticket_id: str, *, by: str, now_ms: int) -> bool:
        """End a ticket, and with it a change that is not published. ``False``: it was not open."""
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = NULL, ended_at_ms = ?, "
                "ended_by = ?, updated_at_ms = ? WHERE ticket_id = ? AND ended_at_ms IS NULL",
                (STOPPED, now_ms, by, now_ms, ticket_id),
            )
            if cur.rowcount:
                await changes.discard_live(conn, ticket_id, now_ms)
            return bool(cur.rowcount)

    async def retire(self, *, agent_id: str, repo: str, now_ms: int) -> int:
        """Set aside tickets that belong to an earlier configuration; how many.

        A ticket of another agent ends: it must neither run as that agent nor
        post what that agent wrote. A waiting one of another repository only
        says so: it goes on when that repository is configured again.
        """
        async with self._storage.transaction() as conn:
            ended = await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = 'agent_changed', "
                "ended_at_ms = ?, ended_by = 'gateway', updated_at_ms = ? "
                "WHERE ended_at_ms IS NULL AND agent_id != ?",
                (STOPPED, now_ms, now_ms, agent_id),
            )
            if ended.rowcount:
                await changes.discard_of_ended(conn, now_ms)
            return int(ended.rowcount) + await _mark_elsewhere(conn, repo)

    async def recover_interrupted(self, *, now_ms: int) -> tuple[int, int]:
        """Runs nobody is running any more. ``(run again, given up)``.

        A ticket whose comments were already tried :data:`MAX_TRIES` times waits
        for the owner instead: the run may be what takes the process down.
        """
        again = given_up = 0
        if not await self._rows(_RUNNING):
            return again, given_up
        async with self._storage.transaction() as conn:
            async with conn.execute(_RUNNING) as cur:
                rows = await cur.fetchall()
            for row in rows:
                if int(row["tries"]) >= MAX_TRIES:
                    given_up += 1
                    stage, reason = NEEDS_YOU, "interrupted"
                else:
                    again += 1
                    stage, reason = QUEUED, None
                    await _unclaim(conn, row["ticket_id"], row["attempt"])
                await changes.end_writing(
                    conn, row["ticket_id"], row["attempt"], reason or PUT_BACK, now_ms
                )
                await conn.execute(
                    "UPDATE work_tickets SET stage = ?, stage_reason = ?, updated_at_ms = ? "
                    "WHERE ticket_id = ?",
                    (stage, reason, now_ms, row["ticket_id"]),
                )
        return again, given_up


def _page(column: str, before: tuple[int, int] | None) -> tuple[str, tuple[Any, ...]]:
    if before is None:
        return "", ()
    return f" WHERE ({column}, rowid) < (?, ?)", before


async def _changes_last_day(conn: Any, source: str, policy: Policy, now_ms: int) -> int:
    """How many requests for a change were accepted, no further than the limit counts."""
    if policy.change is None:
        return 0
    async with conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM work_events WHERE source = ? "
        "AND received_at_ms > ? AND mentioned = 1 AND ticket_id IS NOT NULL "
        "AND reason = 'change_request' LIMIT ?)",
        (source, now_ms - DAY_MS, policy.change.max_per_day),
    ) as cur:
        return int((await cur.fetchone())[0])


async def _exists(conn: Any, sql: str, value: str) -> bool:
    async with conn.execute(sql, (value,)) as cur:
        return await cur.fetchone() is not None


async def _unclaim(conn: Any, ticket_id: str, attempt: int) -> None:
    await conn.execute(
        "UPDATE work_events SET attempt = NULL WHERE ticket_id = ? AND attempt = ?",
        (ticket_id, attempt),
    )


def _tries(beside: str, otherwise: str = "0") -> str:
    """What a statement sets ``tries`` to: *beside* a change that waits, or *otherwise*.

    The count is the change's then. If an answer set it back, a question now and then would
    let a change that can never be checked pay for one turn after another.
    """
    return f"CASE WHEN {_BESIDE_A_CHANGE} THEN {beside} ELSE {otherwise} END"


def _unless_cut_off() -> str:
    """The same for a ticket that goes on. Three answers that were cut off say nothing of
    the change beside them."""
    return f"CASE WHEN stage_reason = 'interrupted' THEN 0 ELSE {_tries('tries')} END"


async def _mark_elsewhere(conn: Any, repo: str) -> int:
    """Queued tickets of another repository than *repo* say why they wait; how many did not."""
    cur = await conn.execute(
        "UPDATE work_tickets SET stage_reason = 'repository_changed' "
        "WHERE ended_at_ms IS NULL AND stage = 'queued' AND lower(repo) != ? "
        "AND stage_reason IS NOT 'repository_changed'",
        (repo.lower(),),
    )
    return int(cur.rowcount)


async def _settle(
    conn: Any,
    ticket_id: str,
    attempt: int,
    leaves: str,
    stage: str,
    reason: str | None,
    now_ms: int,
    changes_held: bool = False,
) -> bool:
    """Move a ticket out of *leaves*; back to the queue when a request waits.

    With *changes_held* only when one waits that a run would answer now. A run that
    answered beside a change takes its own try back.
    """
    if (
        await changes.question_waits(conn, ticket_id)
        if changes_held
        else await _exists(conn, _WAITING_REQUEST, ticket_id)
    ):
        stage, reason = QUEUED, None
    own = "tries - 1" if leaves == RUNNING else "tries"
    tries = _tries(own, "0" if stage == QUEUED else "tries")
    cur = await conn.execute(
        f"UPDATE work_tickets SET stage = ?1, stage_reason = ?2, tries = {tries}, "
        "updated_at_ms = ?3 WHERE ticket_id = ?4 AND attempt = ?5 AND stage = ?6 "
        "AND ended_at_ms IS NULL",
        (stage, reason, now_ms, ticket_id, attempt, leaves),
    )
    return bool(cur.rowcount)


async def _upsert_source(conn: Any, source: str, now_ms: int, fields: dict[str, Any]) -> None:
    fields = {**fields, "updated_at_ms": now_ms}
    names = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    changes = ", ".join(f"{name} = excluded.{name}" for name in fields)
    await conn.execute(
        f"INSERT INTO work_sources (source, {names}) VALUES (?, {marks}) "
        f"ON CONFLICT(source) DO UPDATE SET {changes}",
        (source, *fields.values()),
    )
