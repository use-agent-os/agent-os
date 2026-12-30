"""A turn's write token, and the store that checks it inside the insert's transaction.

``SessionManager.append_message(write_token=...)`` stores the row only while
the token is not revoked. The check is made when the transaction begins and
again right before the commit, so a write whose turn ended meanwhile stores
nothing however late it reaches the store, and a turn that revokes too late
(the commit has begun) is told the row stays.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.session.turn_write import TurnWriteRefusedError, TurnWriteToken

KEY = "agent:main:webchat:turn-write-token"


@pytest_asyncio.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def manager(storage: SessionStorage) -> SessionManager:
    manager = SessionManager(storage, inject_time_prefix=False)
    await manager.create(KEY)
    await manager.append_message(KEY, "user", "hi")
    return manager


async def _rows(storage: SessionStorage) -> list[tuple[str, str, str]]:
    async with storage.conn.execute(
        "SELECT message_id, role, content FROM transcript_entries ORDER BY id"
    ) as cursor:
        return [(row[0], row[1], row[2]) for row in await cursor.fetchall()]


def _run_before(storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, sql: str, act: Any):
    """Call *act* once, right before the connection runs a statement starting with *sql*."""
    real = storage.conn.execute
    seen: list[str] = []

    def execute(statement: str, *args: Any) -> Any:
        if statement.startswith(sql) and not seen:
            seen.append(statement)
            act()
        return real(statement, *args)

    monkeypatch.setattr(storage.conn, "execute", execute)
    return seen


def test_revoke_and_seal_exclude_each_other() -> None:
    revoked_first = TurnWriteToken()
    assert revoked_first.revoke() is True
    assert revoked_first.enter() is False
    assert revoked_first.seal() is False
    assert revoked_first.revoked and not revoked_first.sealed

    sealed_first = TurnWriteToken()
    assert sealed_first.enter() is True and sealed_first.in_store
    assert sealed_first.seal() is True
    # Too late: the commit has begun, the row stays.
    assert sealed_first.revoke() is False
    assert sealed_first.sealed and not sealed_first.revoked and not sealed_first.committed
    sealed_first.leave(committed=True)
    assert sealed_first.committed and not sealed_first.in_store
    assert sealed_first.revoke() is False


def test_a_sealed_token_whose_commit_failed_is_open_again() -> None:
    token = TurnWriteToken()
    assert token.enter() and token.seal()
    token.leave(committed=False)
    assert not token.sealed and not token.in_store
    # A retry may store the row under the same token, or the turn may revoke it.
    assert token.enter() and token.seal()
    token.leave(committed=None)  # the writer was cancelled under the commit
    assert token.sealed and token.revoke() is False


@pytest.mark.asyncio
async def test_a_write_under_a_live_token_is_stored_and_seals_it(
    storage: SessionStorage, manager: SessionManager
) -> None:
    token = TurnWriteToken()

    await manager.append_message(KEY, "assistant", "hello", message_id="reply-1", write_token=token)

    assert token.committed and not token.in_store
    assert token.revoke() is False
    assert [(role, content) for _, role, content in await _rows(storage)] == [
        ("user", "hi"),
        ("assistant", "hello"),
    ]
    # A repeat under the same token is the idempotent no-op it always was.
    await manager.append_message(KEY, "assistant", "hello", message_id="reply-1", write_token=token)
    assert len(await _rows(storage)) == 2


@pytest.mark.asyncio
async def test_a_write_under_a_revoked_token_is_refused_and_stores_nothing(
    storage: SessionStorage, manager: SessionManager
) -> None:
    token = TurnWriteToken()
    token.revoke()
    before = await storage.get_session(KEY)
    assert before is not None

    with pytest.raises(TurnWriteRefusedError):
        await manager.append_message(
            KEY, "assistant", "hello", token_count=7, message_id="reply-1", write_token=token
        )

    assert [role for _, role, _ in await _rows(storage)] == ["user"]
    # Refused before the session was touched: no tokens counted for it.
    after = await storage.get_session(KEY)
    assert after is not None
    assert (after.total_tokens, after.updated_at) == (before.total_tokens, before.updated_at)
    assert storage.conn.in_transaction is False


@pytest.mark.asyncio
async def test_a_token_revoked_between_the_insert_and_the_commit_rolls_the_row_back(
    storage: SessionStorage, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = TurnWriteToken()
    # The turn ends while the insert is on its way to the database.
    seen = _run_before(storage, monkeypatch, "INSERT INTO transcript_entries", token.revoke)

    with pytest.raises(TurnWriteRefusedError):
        await manager.append_message(
            KEY, "assistant", "hello", message_id="reply-1", write_token=token
        )

    assert seen, "the insert statement ran"
    assert storage.conn.in_transaction is False
    assert [role for _, role, _ in await _rows(storage)] == ["user"]
    assert token.revoked and not token.in_store


@pytest.mark.asyncio
async def test_a_refused_write_keeps_the_row_it_was_to_replace(
    storage: SessionStorage, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The in-progress row is deleted in the same transaction: it comes back too."""
    await manager.write_turn_progress(
        KEY, message_id="progress-1", tool_calls=None, provider_messages={"messages": []}
    )
    token = TurnWriteToken()
    _run_before(storage, monkeypatch, "INSERT INTO transcript_entries", token.revoke)

    with pytest.raises(TurnWriteRefusedError):
        await manager.append_message(
            KEY,
            "assistant",
            "hello",
            message_id="reply-1",
            replaces_message_id="progress-1",
            write_token=token,
        )

    assert [message_id for message_id, _, _ in await _rows(storage)][1:] == ["progress-1"]


@pytest.mark.asyncio
async def test_a_revoke_after_the_commit_began_is_too_late_and_the_row_stays(
    storage: SessionStorage, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = TurnWriteToken()
    real_commit = storage.conn.commit
    answers: list[bool] = []

    async def commit() -> None:
        # The store sealed the token before calling the commit.
        answers.append(token.revoke())
        await real_commit()

    monkeypatch.setattr(storage.conn, "commit", commit)

    await manager.append_message(KEY, "assistant", "hello", message_id="reply-1", write_token=token)

    assert answers[0] is False
    assert token.committed
    assert [role for _, role, _ in await _rows(storage)] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_a_failed_commit_leaves_the_token_open_for_a_retry(
    storage: SessionStorage, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = TurnWriteToken()
    real_commit = storage.conn.commit
    failures = [OSError("disk I/O error")]

    async def commit() -> None:
        if failures:
            raise failures.pop()
        await real_commit()

    monkeypatch.setattr(storage.conn, "commit", commit)

    with pytest.raises(OSError):
        await manager.append_message(
            KEY, "assistant", "hello", message_id="reply-1", write_token=token
        )
    assert not token.sealed and not token.in_store
    assert [role for _, role, _ in await _rows(storage)] == ["user"]

    await manager.append_message(KEY, "assistant", "hello", message_id="reply-1", write_token=token)
    assert token.committed
    assert [role for _, role, _ in await _rows(storage)] == ["user", "assistant"]
