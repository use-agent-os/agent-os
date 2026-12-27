"""Events, tickets and their transitions over a real database file."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.work_store import DAY_MS, WorkStore
from agentos.session.keys import allows_private_memory_prompt_injection
from agentos.session.storage import SessionStorage
from agentos.work.model import MAX_REFUSED_TEXT, MAX_TRIES

SOURCE = "github"
REPO = "acme/site"
ALLOWED = {1}
REPLY: dict[str, Any] = {"body": "the reply", "url": "url-1", "posted_at_ms": 1_500}


async def _page(store: WorkStore, policy, comments, *, now: int = 10_000, cursors=None):
    return await store.record_page(
        SOURCE,
        repo=REPO,
        agent_id="helper",
        policy=policy,
        comments=comments,
        cursors=cursors or {},
        now_ms=now,
    )


async def _counts(storage: SessionStorage) -> tuple[int, int]:
    out = []
    for table in ("work_events", "work_tickets"):
        async with storage.conn.execute(f"SELECT COUNT(*) FROM {table}") as cur:
            out.append((await cur.fetchone())[0])
    return out[0], out[1]


# ── one event, one ticket ────────────────────────────────────────────────────


async def test_the_same_page_twice_is_one_event_and_one_ticket(
    store, storage, policy, comment
) -> None:
    first = await _page(store, policy, [comment(1)])
    again = await _page(store, policy, [comment(1)])

    assert [d.outcome for _c, d in first] == ["accepted"]
    assert again == []
    assert await _counts(storage) == (1, 1)


async def test_two_intakes_at_once_make_one_ticket(tmp_path: Path, policy, comment) -> None:
    """Two connections to one database file read the same page at the same moment."""
    path = str(tmp_path / "shared.db")
    first, second = SessionStorage(path), SessionStorage(path)
    await first.connect()
    await second.connect()
    try:
        page = [comment(1), comment(2), comment(3, number=8)]
        results = await asyncio.gather(
            *(_page(WorkStore(s), policy, page) for s in (first, second, first, second))
        )
        assert sorted(len(r) for r in results) == [0, 0, 0, 3]
        assert await _counts(first) == (3, 2)
    finally:
        await first.close()
        await second.close()


async def test_one_open_ticket_per_thread_is_the_databases_rule(
    store, storage, policy, comment
) -> None:
    import sqlite3

    await _page(store, policy, [comment(1)])
    with pytest.raises(sqlite3.IntegrityError):
        await storage.conn.execute(
            "INSERT INTO work_tickets (ticket_id, source, thread_key, repo, number, stage, "
            "origin_event_id, agent_id, session_key, created_at_ms, updated_at_ms) "
            "VALUES ('x', 'github', 'acme/site#7', 'acme/site', 7, 'queued', 'other', 'a', 's', "
            "1, 1)"
        )
    await storage.conn.rollback()


async def test_an_edited_comment_already_on_record_is_not_decided_again(
    store, storage, policy, comment
) -> None:
    await _page(store, policy, [comment(1, "no mention here")])
    assert await _page(store, policy, [comment(1, "@helper-bot now with one")]) == []
    assert await _counts(storage) == (1, 0)


async def test_the_cursor_moves_with_the_page_or_not_at_all(
    store, storage, policy, comment, monkeypatch
) -> None:
    await _page(store, policy, [comment(1)], cursors={REPO: {"comments": "one"}})

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "_open_ticket", _boom)
    with pytest.raises(RuntimeError):
        await _page(
            store,
            policy,
            [comment(2, "plain follow-up"), comment(3, number=9)],
            cursors={REPO: {"comments": "two"}},
        )

    assert await _counts(storage) == (1, 1)
    row = await store.source(SOURCE)
    assert json.loads(row["cursors_json"]) == {REPO: {"comments": "one"}}


# ── what is kept ─────────────────────────────────────────────────────────────


async def test_a_refusal_is_kept_with_its_reason_and_starts_nothing(store, policy, comment) -> None:
    long = "@helper-bot " + "x" * 5_000
    decided = await _page(store, policy, [comment(1, long, actor_id=2, actor_login="mallory")])

    assert [(d.outcome, d.reason) for _c, d in decided] == [("refused", "sender_not_allowed")]
    (row,) = await store.events(limit=10)
    assert (row["decision"], row["reason"], row["ticket_id"]) == (
        "refused",
        "sender_not_allowed",
        None,
    )
    assert row["policy_version"] == policy.version
    assert len(row["text"]) <= MAX_REFUSED_TEXT
    assert await store.next_queued("acme/site") is None


async def test_a_ticket_records_who_asked_and_under_which_policy(store, policy, comment) -> None:
    await _page(store, policy, [comment(1)])
    ticket = await store.next_queued("acme/site")

    assert ticket["session_key"] is None
    ticket, _events, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    assert ticket["session_key"] == "agent:helper:github:channel:acme-site-7:t1-1"
    assert not allows_private_memory_prompt_injection(ticket["session_key"])
    assert (ticket["repo"], ticket["number"], ticket["title"]) == (REPO, 7, "Thread 7")
    assert json.loads(ticket["grant_json"]) == {
        "accept_mode": "observe",
        "actor_id": 1,
        "actor_login": "alice",
        "event_id": "github:comment:1",
        "granted_at_ms": 10_000,
        "policy_version": policy.version,
        "tools": ["list_dir", "read_file"],
    }


async def test_the_daily_limit_counts_accepted_requests_of_the_last_day(
    store, policy, comment
) -> None:
    policy = replace(policy, max_per_day=2)
    page = [comment(1, number=1), comment(2, number=1), comment(3, number=2)]
    page.insert(0, comment(9, number=5, actor_id=2))  # a refusal does not count
    decided = await _page(store, policy, page, now=DAY_MS)
    assert [d.reason for _c, d in decided] == [
        "sender_not_allowed",
        "direct_mention",
        "follow_up",
        "daily_limit",
    ]
    # The same limit a moment later, and room again a day after.
    (late,) = await _page(store, policy, [comment(4, number=3)], now=DAY_MS + 1)
    assert late[1].reason == "daily_limit"
    (fresh,) = await _page(store, policy, [comment(5, number=3)], now=2 * DAY_MS + 1)
    assert fresh[1].outcome == "accepted"


# ── runs ─────────────────────────────────────────────────────────────────────


async def test_follow_ups_during_a_run_are_one_next_run(store, policy, comment) -> None:
    await _page(store, policy, [comment(1)])
    ticket, first, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    assert [e["event_id"] for e in first] == ["github:comment:1"]
    # One run at a time.
    assert await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=21) == (None, [], 0)

    await _page(
        store, policy, [comment(2, "more context"), comment(3), comment(4, "@helper-bot and this")]
    )
    assert (await store.ticket("t1"))["stage"] == "running"
    assert await store.save_answer("t1", 1, "answer", now_ms=30)
    assert (await store.ticket("t1"))["stage"] == "replying"
    assert await store.record_reply("t1", 1, **REPLY, now_ms=40)

    queued = await store.next_queued("acme/site")
    assert (queued["ticket_id"], queued["stage"]) == ("t1", "queued")
    ticket, batch, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=50)
    assert [e["event_id"] for e in batch] == [f"github:comment:{n}" for n in (2, 3, 4)]
    assert (ticket["attempt"], ticket["tries"], ticket["answer_text"]) == (2, 1, None)


async def test_context_alone_does_not_start_a_run_and_joins_the_next(
    store, policy, comment
) -> None:
    await _page(store, policy, [comment(1)])
    await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    await store.save_answer("t1", 1, "a", now_ms=21)
    await store.record_reply("t1", 1, **REPLY, now_ms=22)

    await _page(store, policy, [comment(2, "just saying")])
    assert (await store.ticket("t1"))["stage"] == "answered"
    assert await store.next_queued("acme/site") is None

    await _page(store, policy, [comment(3)])
    _ticket, batch, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=30)
    assert [e["event_id"] for e in batch] == ["github:comment:2", "github:comment:3"]


async def test_a_failed_run_waits_for_the_owner_until_somebody_asks_again(
    store, policy, comment
) -> None:
    await _page(store, policy, [comment(1)])
    await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    assert await store.fail_run("t1", 1, "timed_out", now_ms=21)
    ticket = await store.ticket("t1")
    assert (ticket["stage"], ticket["stage_reason"]) == ("needs_you", "timed_out")
    assert await store.next_queued("acme/site") is None

    await _page(store, policy, [comment(2)])
    ticket = await store.next_queued("acme/site")
    assert (ticket["ticket_id"], ticket["stage_reason"], ticket["tries"]) == ("t1", None, 0)


async def test_a_run_the_gateway_cut_short_is_not_a_try(store, policy, comment) -> None:
    await _page(store, policy, [comment(1)])
    await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    assert await store.release_run("t1", 1, now_ms=21)
    ticket, batch, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=22)
    assert (ticket["attempt"], ticket["tries"]) == (2, 1)
    assert [e["event_id"] for e in batch] == ["github:comment:1"]


async def test_people_not_allowed_any_more_are_refused_when_a_run_is_claimed(
    store, policy, comment
) -> None:
    both = replace(policy, allowed_ids=frozenset({1, 2}))
    page = [comment(1), comment(2, "a note", actor_id=2), comment(3, actor_id=2, number=8)]
    await _page(store, both, page)
    _ticket, events, _ = await store.claim_run("t1", allowed_ids={1}, now_ms=20)
    assert [e["event_id"] for e in events] == ["github:comment:1"]
    assert (await store.claim_run("t2", allowed_ids={1}, now_ms=21))[0] is None
    ticket = await store.ticket("t2")
    assert (ticket["stage"], ticket["stage_reason"], ticket["attempt"]) == (
        "needs_you",
        "sender_not_allowed",
        0,
    )
    refused = {e["event_id"]: e["reason"] for e in await store.events(limit=9) if e["attempt"] == 0}
    assert refused == dict.fromkeys(["github:comment:2", "github:comment:3"], "sender_not_allowed")


async def test_the_rest_of_the_thread_is_allowed_comments_and_posted_replies(
    store, policy, comment
) -> None:
    await _page(
        store,
        policy,
        [
            comment(1, "before the mention"),
            comment(2, actor_id=2),  # a stranger's request, refused
            comment(3),
            comment(4, "elsewhere", number=8),
        ],
    )
    first, _events, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    await store.save_answer("t1", 1, "the reply", now_ms=21)
    await store.record_reply("t1", 1, **REPLY, now_ms=22)
    await store.record_reply("t1", 1, **REPLY, now_ms=23)  # found again after a crash
    await _page(store, policy, [comment(600), comment(700, "a note")])
    second, _events, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=30)

    async def _texts(ticket, allowed, limit=20) -> list[str]:
        rows = await store.earlier(ticket, allowed_ids=allowed, limit=limit)
        return [("YOU: " if row["replied"] else "") + row["text"] for row in rows]

    assert await _texts(first, ALLOWED) == [
        "before the mention",
        "YOU: the reply",
        "@helper-bot hi",
        "a note",
    ]
    whole = ["before the mention", "@helper-bot hi", "YOU: the reply"]
    assert await _texts(second, ALLOWED) == whole
    assert await _texts(second, ALLOWED, limit=2) == whole[1:]
    assert await _texts(second, {2}) == ["YOU: the reply"]


async def test_a_new_ticket_starts_without_what_was_before_the_last_one_ended(
    store, policy, comment
) -> None:
    await _page(store, policy, [comment(1, "a key by mistake"), comment(2)], now=10)
    await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    await store.save_answer("t1", 1, "a private line", now_ms=21)
    await store.stop("t1", by="operator", now_ms=22)
    await store.record_reply("t1", 1, **REPLY, now_ms=23)  # it was on its way
    await _page(store, policy, [comment(30, "written since")], now=30)
    await _page(store, policy, [comment(31)], now=31)
    ticket, _events, _ = await store.claim_run("t2", allowed_ids=ALLOWED, now_ms=40)
    rows = await store.earlier(ticket, allowed_ids=ALLOWED, limit=20)
    assert [row["text"] for row in rows] == ["written since"]


# ── stop ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stage", ["queued", "running", "replying", "answered", "needs_you"])
async def test_a_stop_ends_the_ticket_at_every_stage(store, policy, comment, stage) -> None:
    await _page(store, policy, [comment(1)])
    if stage != "queued":
        await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=20)
    if stage in ("replying", "answered"):
        await store.save_answer("t1", 1, "a", now_ms=21)
    if stage == "answered":
        await store.record_reply("t1", 1, **REPLY, now_ms=22)
    if stage == "needs_you":
        await store.fail_run("t1", 1, "run_failed", now_ms=22)
    assert (await store.ticket("t1"))["stage"] == stage

    assert await store.stop("t1", by="operator", now_ms=30)
    assert not await store.stop("t1", by="operator", now_ms=31)

    # Nothing that was under way changes it afterwards.
    assert (await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=32))[0] is None
    assert not await store.save_answer("t1", 1, "late", now_ms=33)
    assert not await store.fail_run("t1", 1, "late", now_ms=33)
    assert not await store.record_reply("t1", 1, **REPLY, now_ms=34)
    ticket = await store.ticket("t1")
    assert (ticket["stage"], ticket["ended_by"], ticket["ended_at_ms"]) == (
        "stopped",
        "operator",
        30,
    )


async def test_only_a_new_mention_by_an_allowed_person_opens_the_next_ticket(
    store, storage, policy, comment
) -> None:
    await _page(store, policy, [comment(1)])
    await store.stop("t1", by="operator", now_ms=30)

    await _page(
        store,
        policy,
        [
            comment(2, person=False, actor_id=77, actor_login="ci"),
            comment(3, "build passed", person=False, actor_id=77),
            comment(4, "ok thanks"),
            comment(5, actor_id=2),
        ],
    )
    assert (await _counts(storage))[1] == 1
    assert await store.next_queued("acme/site") is None

    await _page(store, policy, [comment(6)])
    fresh = await store.next_queued("acme/site")
    assert (fresh["ticket_id"], fresh["attempt"]) == ("t2", 0)
    assert (await store.ticket("t1"))["stage"] == "stopped"


# ── restart ──────────────────────────────────────────────────────────────────


async def test_an_interrupted_run_is_repeated_twice_then_left_to_the_owner(
    store, policy, comment
) -> None:
    await _page(store, policy, [comment(1)])
    for expected in range(1, MAX_TRIES + 1):
        ticket, batch, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=expected)
        assert ticket["tries"] == expected
        assert [e["event_id"] for e in batch] == ["github:comment:1"]
        again, given_up = await store.recover_interrupted(now_ms=expected)
        assert (again, given_up) == ((1, 0) if expected < MAX_TRIES else (0, 1))
    ticket = await store.ticket("t1")
    assert (ticket["stage"], ticket["stage_reason"]) == ("needs_you", "interrupted")
    assert await store.recover_interrupted(now_ms=99) == (0, 0)


async def test_failures_count_up_and_keep_the_cursor(store, policy, comment) -> None:
    await _page(store, policy, [comment(1)], cursors={REPO: {"comments": "one"}})
    assert await store.note_failure(SOURCE, now_ms=5, error="x" * 900) == 1
    assert await store.note_failure(SOURCE, now_ms=6, error="again") == 2
    row = await store.source(SOURCE)
    assert (row["failures"], row["last_error"]) == (2, "again")
    assert json.loads(row["cursors_json"]) == {REPO: {"comments": "one"}}
    await store.set_source(
        SOURCE, now_ms=7, account_id=900, last_ok_ms=7, last_error=None, failures=0
    )
    row = await store.source(SOURCE)
    assert (row["failures"], row["last_error"], row["last_ok_ms"], row["account_id"]) == (
        0,
        None,
        7,
        900,
    )


# ── reading costs the page, not the table ────────────────────────────────────


async def test_pages_walk_the_whole_list_once(store, policy, comment) -> None:
    await _page(store, policy, [comment(n, number=n) for n in range(1, 8)])
    seen: list[str] = []
    before = None
    while rows := await store.tickets(limit=3, before=before):
        assert len(rows) <= 3
        seen += [row["ticket_id"] for row in rows]
        before = (rows[-1]["created_at_ms"], rows[-1]["row_id"])
    assert seen == [f"t{n}" for n in range(7, 0, -1)]

    rows = await store.events(limit=5, ticket_id="t3")
    assert [row["event_id"] for row in rows] == ["github:comment:3"]


async def test_one_stage_is_paged_like_the_whole_list(store, policy, comment) -> None:
    await _page(store, policy, [comment(n, number=n) for n in range(1, 10)])
    for n in (2, 5, 6, 9):
        await store.stop(f"t{n}", by="operator", now_ms=n)
    seen: list[str] = []
    before = None
    while rows := await store.tickets(limit=3, before=before, stage="stopped"):
        seen += [row["ticket_id"] for row in rows]
        before = (rows[-1]["created_at_ms"], rows[-1]["row_id"])
    assert seen == ["t9", "t6", "t5", "t2"]
    assert [r["ticket_id"] for r in await store.tickets(limit=2, stage="queued")] == ["t8", "t7"]
    assert await store.tickets(limit=5, stage="needs_you") == []


async def test_one_stage_costs_its_page_among_many_other_tickets(store, storage) -> None:
    """The statement that ran, on a table where the stage asked for is rare."""
    async with storage.transaction() as conn:
        await conn.executemany(
            "INSERT INTO work_tickets (ticket_id, source, thread_key, repo, number, stage, "
            "origin_event_id, agent_id, session_key, created_at_ms, updated_at_ms, ended_at_ms) "
            "VALUES (?, 'github', ?, 'acme/site', ?, ?, ?, 'a', 's', ?, ?, ?)",
            [
                (f"m{n}", f"k{n}", n, "needs_you" if n % 1000 == 7 else "stopped", f"e{n}", n, n, n)
                for n in range(5_000)
            ],
        )
        await conn.execute("ANALYZE")
    ran: list[tuple[str, tuple[Any, ...]]] = []
    real = store._rows

    async def _spy(sql: str, params: Any = ()) -> Any:
        ran.append((sql, tuple(params)))
        return await real(sql, params)

    store._rows = _spy
    first = await store.tickets(limit=2, stage="needs_you")
    last = (first[-1]["created_at_ms"], first[-1]["row_id"])
    second = await store.tickets(limit=2, before=last, stage="needs_you")
    assert [r["number"] for r in first + second] == [4007, 3007, 2007, 1007]
    for sql, params in ran:
        async with storage.conn.execute(f"EXPLAIN QUERY PLAN {sql}", params) as cur:
            (step,) = [row[3] for row in await cur.fetchall()]
        assert step.startswith("SEARCH work_tickets USING INDEX idx_work_tickets_stage_created"), (
            step
        )


async def test_every_read_uses_an_index(store, storage, policy, comment) -> None:
    """EXPLAIN of the statements the store really ran, not of copies of them."""
    await _page(store, policy, [comment(n, number=n) for n in range(1, 5)])
    ran: list[tuple[str, tuple[Any, ...]]] = []
    real = store._rows

    async def _spy(sql: str, params: Any = ()) -> Any:
        ran.append((sql, tuple(params)))
        return await real(sql, params)

    store._rows = _spy
    await store.source(SOURCE)
    await store.ticket("t1")
    await store.known_events(["github:comment:1"])
    await store.open_threads(SOURCE, ["acme/site#1"])
    await store.tickets(limit=2)
    await store.tickets(limit=2, before=(5, 5))
    await store.events(limit=2)
    await store.events(limit=2, before=(5, 5))
    await store.events(limit=2, ticket_id="t1")
    await store.events(limit=2, ticket_id="t1", before=(5, 5))
    await store.next_queued("acme/site")
    await store.replying()
    ticket, _events, _ = await store.claim_run("t1", allowed_ids=ALLOWED, now_ms=5)
    await store.earlier(ticket, allowed_ids=ALLOWED, limit=5)
    assert len(ran) == 16

    # The intake's own reads, as SQLite saw them.
    traced: list[str] = []
    await storage.conn.set_trace_callback(traced.append)
    await _page(store, policy, [comment(50, number=50)])
    await storage.conn.set_trace_callback(None)
    ran += [(sql, ()) for sql in traced if sql.lstrip().startswith("SELECT")]
    assert len(ran) >= 17

    for sql, params in ran:
        async with storage.conn.execute(f"EXPLAIN QUERY PLAN {sql}", params) as cur:
            plan = [row[3] for row in await cur.fetchall()]
        for step in plan:
            assert "TEMP B-TREE" not in step or "attempt = ?" in sql, (sql, plan)
            if "json_each" in step:
                continue  # the ids that were asked for
            if step.startswith("SCAN") and "subquery" not in step.lower():
                assert "USING INDEX" in step or "USING COVERING INDEX" in step, (sql, plan)
                assert "LIMIT" in sql, (sql, plan)
