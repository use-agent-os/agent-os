"""Shared records for the GitHub work tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from agentos.gateway.work_store import WorkStore
from agentos.session.storage import SessionStorage
from agentos.work.model import Comment, Policy
from tests.test_work import rig

REPO = "acme/site"
AGENT_ACCOUNT = 900
ALICE = 1
STRANGER = 2


@pytest.fixture(autouse=True)
async def nothing_left_open() -> AsyncIterator[None]:
    yield
    for left in list(rig.OPEN):
        await left.close()


@pytest.fixture
def policy() -> Policy:
    return Policy(
        account_id=AGENT_ACCOUNT,
        account_login="helper-bot",
        allowed_ids=frozenset({ALICE}),
        max_per_day=20,
    )


@pytest.fixture
def comment() -> Callable[..., Comment]:
    """``comment(3, "text", number=7, actor_id=ALICE, ...)``."""

    def _make(cid: int, text: str = "@helper-bot hi", *, number: int = 7, **fields: object):
        data: dict[str, object] = {
            "event_id": f"github:comment:{cid}",
            "thread_key": f"{REPO}#{number}",
            "number": number,
            "title": f"Thread {number}",
            "thread_url": f"https://github.invalid/{REPO}/issues/{number}",
            "text": text,
            "url": f"https://github.invalid/{REPO}/issues/{number}#issuecomment-{cid}",
            "created_at_ms": 1_000 + cid,
            "actor_id": ALICE,
            "actor_login": "alice",
        }
        data.update(fields)
        return Comment(**data)  # type: ignore[arg-type]

    return _make


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def store(storage: SessionStorage) -> WorkStore:
    counter = iter(range(1, 10_000))
    return WorkStore(storage, new_id=lambda: f"t{next(counter)}")
