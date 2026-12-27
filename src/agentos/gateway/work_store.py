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

from agentos.work.model import (
    ACCEPTED,
    ANSWERED,
    JOINED,
    MAX_EVENT_TEXT,
    MAX_REFUSED_TEXT,
    MAX_TRIES,
    NEEDS_YOU,
    QUEUED,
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

_EVENT_COLUMNS = (
    "event_id, source, thread_key, kind, actor_id, actor_login, mentioned, text, url, "
    "created_at_ms, received_at_ms, decision, reason, policy_version, ticket_id, attempt"
)
_TICKET_COLUMNS = (
    "ticket_id, source, thread_key, repo, number, is_pull, title, url, stage, stage_reason, "
    "origin_event_id, grant_json, agent_id, session_key, attempt, tries, task_id, answer_text, "
    "reply_url, created_at_ms, updated_at_ms, ended_at_ms, ended_by"
)
#: A comment that asked for a run and has not been in one yet.
_WAITING_REQUEST = (
    "SELECT 1 FROM work_events WHERE ticket_id = ? AND attempt IS NULL AND mentioned = 1 LIMIT 1"
)


def session_key_for(agent_id: str, repo: str, number: int, ticket_id: str) -> str:
    """A ticket's own session. The ``channel`` token keeps private memory out of its prompt."""
    slug = "".join(ch if ch.isalnum() else "-" for ch in repo.lower())
    return f"agent:{agent_id}:github:channel:{slug}-{number}:{ticket_id}"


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
        wanted = list(event_ids)
        found: set[str] = set()
        for at in range(0, len(wanted), 500):
            chunk = wanted[at : at + 500]
            marks = ", ".join("?" for _ in chunk)
            rows = await self._rows(
                f"SELECT event_id FROM work_events WHERE event_id IN ({marks})", chunk
            )
            found.update(str(row["event_id"]) for row in rows)
        return found

    async def open_threads(self, source: str, thread_keys: Iterable[str]) -> set[str]:
        """Which of *thread_keys* have an open ticket."""
        wanted = sorted(set(thread_keys))
        found: set[str] = set()
        for at in range(0, len(wanted), 500):
            chunk = wanted[at : at + 500]
            marks = ", ".join("?" for _ in chunk)
            rows = await self._rows(
                "SELECT thread_key FROM work_tickets WHERE source = ? "
                f"AND thread_key IN ({marks}) AND ended_at_ms IS NULL",
                (source, *chunk),
            )
            found.update(str(row["thread_key"]) for row in rows)
        return found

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

    async def next_queued(self) -> Row | None:
        """The ticket that has waited longest for a run."""
        rows = await self._rows(
            f"SELECT {_TICKET_COLUMNS} FROM work_tickets "
            "WHERE stage = 'queued' AND ended_at_ms IS NULL ORDER BY updated_at_ms ASC LIMIT 1"
        )
        return rows[0] if rows else None

    async def replying(self, limit: int = 200) -> list[Row]:
        """Tickets whose answer is saved and whose reply is not recorded."""
        return await self._rows(
            f"SELECT {_TICKET_COLUMNS} FROM work_tickets "
            "WHERE stage = 'replying' AND ended_at_ms IS NULL ORDER BY updated_at_ms ASC LIMIT ?",
            (limit,),
        )

    # ── the source ───────────────────────────────────────────────────────────

    async def note_ok(self, source: str, *, now_ms: int, **fields: Any) -> None:
        """The source was read: clear its error, and set *fields* (account, repo)."""
        await self._put_source(
            source, now_ms, {**fields, "last_ok_ms": now_ms, "last_error": None, "failures": 0}
        )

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

    async def _put_source(self, source: str, now_ms: int, fields: dict[str, Any]) -> None:
        async with self._storage.transaction() as conn:
            await _upsert_source(conn, source, now_ms, fields)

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
                    comment, policy, ticket_open=ticket is not None, accepted_last_day=accepted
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
                    if decision.starts_run and ticket["stage"] in (ANSWERED, NEEDS_YOU):
                        await conn.execute(
                            "UPDATE work_tickets SET stage = ?, stage_reason = NULL, tries = 0, "
                            "updated_at_ms = ? WHERE ticket_id = ?",
                            (QUEUED, now_ms, ticket_id),
                        )
                limit = MAX_EVENT_TEXT if ticket_id else MAX_REFUSED_TEXT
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
            "title, url, stage, origin_event_id, grant_json, agent_id, session_key, "
            "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                session_key_for(agent_id, repo, comment.number, ticket_id),
                now_ms,
                now_ms,
            ),
        )

    # ── one run ──────────────────────────────────────────────────────────────

    async def claim_run(self, ticket_id: str, *, now_ms: int) -> tuple[Row, list[Row]] | None:
        """Start the next attempt of a queued ticket, with every comment waiting for one.

        The try is counted here, before anything runs. ``None`` when the
        ticket is not queued any more.
        """
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = NULL, attempt = attempt + 1, "
                "tries = tries + 1, task_id = NULL, answer_text = NULL, updated_at_ms = ? "
                "WHERE ticket_id = ? AND stage = ? AND ended_at_ms IS NULL",
                (RUNNING, now_ms, ticket_id, QUEUED),
            )
            if not cur.rowcount:
                return None
            await conn.execute(
                "UPDATE work_events SET attempt = "
                "(SELECT attempt FROM work_tickets WHERE ticket_id = ?) "
                "WHERE ticket_id = ? AND attempt IS NULL",
                (ticket_id, ticket_id),
            )
        ticket = await self.ticket(ticket_id)
        assert ticket is not None
        return ticket, await self.run_events(ticket_id, ticket["attempt"])

    async def set_task(self, ticket_id: str, attempt: int, task_id: str) -> None:
        async with self._storage.transaction() as conn:
            await conn.execute(
                "UPDATE work_tickets SET task_id = ? WHERE ticket_id = ? AND attempt = ?",
                (task_id, ticket_id, attempt),
            )

    async def release_run(self, ticket_id: str, attempt: int, *, now_ms: int) -> bool:
        """Put back a run that never started; it does not count as a try."""
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, tries = tries - 1, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND stage = ? AND ended_at_ms IS NULL",
                (QUEUED, now_ms, ticket_id, attempt, RUNNING),
            )
            if cur.rowcount:
                await _unclaim(conn, ticket_id, attempt)
            return bool(cur.rowcount)

    async def save_answer(self, ticket_id: str, attempt: int, text: str, *, now_ms: int) -> bool:
        """Keep the answer of the run that just ended; ``False`` once the ticket was stopped."""
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, answer_text = ?, tries = 0, "
                "updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND stage = ? AND ended_at_ms IS NULL",
                (REPLYING, text, now_ms, ticket_id, attempt, RUNNING),
            )
            return bool(cur.rowcount)

    async def fail_run(self, ticket_id: str, attempt: int, reason: str, *, now_ms: int) -> bool:
        """The run gave no answer: the ticket waits for the owner, or for a waiting request."""
        return await self._settle(ticket_id, attempt, RUNNING, NEEDS_YOU, reason, now_ms)

    async def reply_failed(self, ticket_id: str, attempt: int, reason: str, *, now_ms: int) -> bool:
        """The reply will not be posted: the answer stays on the ticket for the owner."""
        return await self._settle(ticket_id, attempt, REPLYING, NEEDS_YOU, reason, now_ms)

    async def record_reply(self, ticket_id: str, attempt: int, url: str, *, now_ms: int) -> bool:
        """The reply is on GitHub at *url*. Kept on a stopped ticket too."""
        async with self._storage.transaction() as conn:
            await conn.execute(
                "UPDATE work_tickets SET reply_url = ? WHERE ticket_id = ? AND attempt = ?",
                (url, ticket_id, attempt),
            )
        return await self._settle(ticket_id, attempt, REPLYING, ANSWERED, None, now_ms)

    async def _settle(
        self,
        ticket_id: str,
        attempt: int,
        leaves: str,
        stage: str,
        reason: str | None,
        now_ms: int,
    ) -> bool:
        async with self._storage.transaction() as conn:
            if await _exists(conn, _WAITING_REQUEST, ticket_id):
                stage, reason = QUEUED, None
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = ?, "
                "tries = CASE WHEN ? = 'queued' THEN 0 ELSE tries END, updated_at_ms = ? "
                "WHERE ticket_id = ? AND attempt = ? AND stage = ? AND ended_at_ms IS NULL",
                (stage, reason, stage, now_ms, ticket_id, attempt, leaves),
            )
            return bool(cur.rowcount)

    # ── stop and restart ─────────────────────────────────────────────────────

    async def stop(self, ticket_id: str, *, by: str, now_ms: int) -> bool:
        """End a ticket. ``False`` when it was not open."""
        async with self._storage.transaction() as conn:
            cur = await conn.execute(
                "UPDATE work_tickets SET stage = ?, stage_reason = NULL, ended_at_ms = ?, "
                "ended_by = ?, updated_at_ms = ? WHERE ticket_id = ? AND ended_at_ms IS NULL",
                (STOPPED, now_ms, by, now_ms, ticket_id),
            )
            return bool(cur.rowcount)

    async def recover_interrupted(self, *, now_ms: int) -> tuple[int, int]:
        """At boot: runs the previous process did not finish. ``(run again, given up)``.

        A ticket whose comments were already tried :data:`MAX_TRIES` times waits
        for the owner instead: the run may be what takes the process down.
        """
        again = given_up = 0
        running = (
            "SELECT ticket_id, attempt, tries FROM work_tickets "
            "WHERE stage = 'running' AND ended_at_ms IS NULL"
        )
        if not await self._rows(running):
            return again, given_up
        async with self._storage.transaction() as conn:
            async with conn.execute(running) as cur:
                rows = await cur.fetchall()
            for row in rows:
                if int(row["tries"]) >= MAX_TRIES:
                    given_up += 1
                    stage, reason = NEEDS_YOU, "interrupted"
                else:
                    again += 1
                    stage, reason = QUEUED, None
                    await _unclaim(conn, row["ticket_id"], row["attempt"])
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


async def _exists(conn: Any, sql: str, value: str) -> bool:
    async with conn.execute(sql, (value,)) as cur:
        return await cur.fetchone() is not None


async def _unclaim(conn: Any, ticket_id: str, attempt: int) -> None:
    await conn.execute(
        "UPDATE work_events SET attempt = NULL WHERE ticket_id = ? AND attempt = ?",
        (ticket_id, attempt),
    )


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
