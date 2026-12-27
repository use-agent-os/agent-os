"""One process of GitHub work over a database file: the real engine, store and outbox.

``Rig.crash_after`` / ``crash_before`` end the "process" at one step; opening
another :class:`Rig` on the same file is the restart.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from agentos.gateway.work_store import WorkStore
from agentos.gateway.work_wiring import KIND, REPLY_BACKOFF_S, REPLY_MAX_AGE_S, _Replies
from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import DurableOutbox, OutboxWorker
from agentos.work import github as gh
from agentos.work.engine import Engine, RunResult, Settings
from agentos.work.model import Row
from agentos.work.reply import public_reply
from tests.fakes.fake_github import FakeGitHub

ALICE, MALLORY, BOT, AGENT = 1, 2, 3, 900


class Crash(BaseException):
    """The process went away here."""


class Rig:
    def __init__(self, path: Path, hub: FakeGitHub, *, accept_mode: str = "observe") -> None:
        self.path = path
        self.hub = hub
        self.accept_mode = accept_mode
        self.runs: list[tuple[str, int, list[str]]] = []
        self.cancelled: list[str | None] = []
        self.changes: list[str] = []
        #: What the next turns answer; the last one repeats.
        self.answers: list[RunResult] = [RunResult(answer="It is in config.toml.")]
        self.during_run: Callable[[Row], Awaitable[None]] | None = None
        self.max_per_day = 20

    async def open(self) -> Rig:
        self.storage = SessionStorage(str(self.path))
        await self.storage.connect()
        self.store = WorkStore(self.storage)
        self.outbox = DurableOutbox(
            self.storage,
            KIND,
            clock=self.hub.now_ms,
            on_dropped=self._expired,
            backoff_s=REPLY_BACKOFF_S,
            max_pending_age_s=REPLY_MAX_AGE_S,
            ordered_attempts=0,
            owner=uuid.uuid4().hex,
        )
        self.engine = Engine(
            settings=Settings(
                repo="acme/site",
                account_id=AGENT,
                agent_id="helper",
                allowed_ids=frozenset({ALICE}),
                accept_mode=self.accept_mode,
                max_per_day=self.max_per_day,
            ),
            store=self.store,
            github=gh.GitHub(self.hub.run, "acme/site"),
            outbox=_Replies(self.outbox),
            start_turn=self._turn,
            cancel_turn=self._cancel,
            clean=lambda answer, _ticket: public_reply(answer, redact=lambda text: text),
            clock=self.hub.now_ms,
            changed=self.changes.append,
        )
        self.worker = OutboxWorker(self.outbox, self.engine.deliver)
        await self.outbox.recover()
        await self.engine.recover()
        return self

    async def _expired(self, row: Row, _reason: str) -> None:
        payload = row["payload"]
        await self.engine.reply_dropped(payload["ticket_id"], payload["attempt"], "reply_not_sent")

    async def _turn(
        self, ticket: Row, events: Sequence[Row], on_task: Callable[[str], Awaitable[None]]
    ) -> RunResult:
        self.runs.append(
            (ticket["ticket_id"], ticket["attempt"], [event["text"] for event in events])
        )
        await on_task(f"task-{ticket['attempt']}")
        if self.during_run is not None:
            await self.during_run(ticket)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    async def _cancel(self, ticket: Row) -> None:
        self.cancelled.append(ticket["task_id"])

    async def close(self) -> None:
        await self.storage.close()

    async def settle(self) -> None:
        """Read, run and post until nothing is left to do."""
        await self.engine.poll()
        while await self.engine.run_next():
            pass
        self.hub.tick(3600)  # past any pause between two tries at posting
        await self.worker.run_once()

    async def tickets(self) -> list[Row]:
        return await self.store.tickets(limit=100)

    def replies(self, number: int = 7) -> list[str]:
        return [c["body"] for c in self.hub.in_thread(number, AGENT)]

    def crash_after(self, target: Any, name: str) -> None:
        real = getattr(target, name)

        async def _then_crash(*args: Any, **kwargs: Any) -> Any:
            await real(*args, **kwargs)
            raise Crash(name)

        setattr(target, name, _then_crash)

    def crash_before(self, target: Any, name: str) -> None:
        async def _crash(*_args: Any, **_kwargs: Any) -> Any:
            raise Crash(name)

        setattr(target, name, _crash)
