"""One process of GitHub work over a database file: the real engine, store and outbox.

``Rig.crash_after`` / ``crash_before`` end the "process" at one step; opening
another :class:`Rig` on the same file is the restart.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from agentos.gateway import rpc_work
from agentos.gateway.work_store import WorkStore
from agentos.gateway.work_wiring import KIND, REPLY_BACKOFF_S, REPLY_MAX_AGE_S, _Replies
from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import DurableOutbox, OutboxWorker
from agentos.work import github as gh
from agentos.work.engine import Engine, RunResult, Settings
from agentos.work.model import SOURCE, Row
from agentos.work.reply import public_reply
from tests.fakes.fake_github import FakeGitHub

ALICE, MALLORY, BOT, AGENT = 1, 2, 3, 900


#: Every :class:`Rig` that was opened and not closed yet. One that a failed test
#: did not close would keep the process from ending.
OPEN: list[Rig] = []


class Crash(BaseException):
    """The process went away here."""


class Rig:
    def __init__(
        self,
        path: Path,
        hub: FakeGitHub,
        *,
        accept_mode: str = "observe",
        agent_id: str = "helper",
        repo: str = "acme/site",
        allowed: tuple[int, ...] = (ALICE,),
    ) -> None:
        self.path = path
        self.hub = hub
        self.settings = Settings(
            repo=repo,
            account_id=AGENT,
            agent_id=agent_id,
            allowed_ids=frozenset(allowed),
            accept_mode=accept_mode,
            max_per_day=20,
        )
        #: ``(ticket, attempt, the comments the run answers)`` of every run.
        self.runs: list[tuple[str, int, list[str]]] = []
        #: The rest of the thread each run was given: ``(replied, text)``.
        self.earlier: list[list[tuple[bool, str]]] = []
        self.sessions: list[str] = []
        self.cancelled: list[str] = []
        self.changes: list[str] = []
        self.held: str | None = None
        #: What the next turns answer; the last one repeats.
        self.answers: list[RunResult] = [RunResult(answer="It is in config.toml.")]
        self.during_run: Callable[[Row], Awaitable[None]] | None = None

    async def open(self) -> Rig:
        OPEN.append(self)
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
            settings=self.settings,
            store=self.store,
            github=gh.GitHub(self.hub.run, self.settings.repo),
            outbox=_Replies(self.outbox),
            start_turn=self._turn,
            cancel_turn=self._cancel,
            clean=lambda answer: public_reply(answer, redact=lambda text: text),
            hold=lambda: self.held,
            clock=self.hub.now_ms,
            changed=self.changes.append,
        )
        self.worker = OutboxWorker(self.outbox, self.engine.deliver)
        await self.outbox.recover()
        await self.engine.recover()
        await self.engine.set_aside()
        return self

    async def _expired(self, row: Row, _reason: str) -> None:
        payload = row["payload"]
        await self.engine.reply_dropped(payload["ticket_id"], payload["attempt"], "reply_not_sent")

    async def _turn(self, ticket: Row, events: Sequence[Row], earlier: Sequence[Row]) -> RunResult:
        self.runs.append(
            (ticket["ticket_id"], ticket["attempt"], [event["text"] for event in events])
        )
        self.earlier.append([(bool(row["replied"]), row["text"]) for row in earlier])
        self.sessions.append(ticket["session_key"])
        if self.during_run is not None:
            await self.during_run(ticket)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    async def _cancel(self, ticket_id: str) -> None:
        self.cancelled.append(ticket_id)

    async def close(self) -> None:
        if self in OPEN:
            OPEN.remove(self)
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

    async def shown(self) -> dict[str, Any]:
        """What ``work.status``, ``work.tickets`` and ``work.events`` show, by reason word.

        Without the time of the last read, which moves with every quiet read.
        """
        source = await self.store.source(SOURCE) or {}
        return {
            "source": [source.get(name) for name in ("account_login", "last_error", "failures")],
            "events": [rpc_work._event(row) for row in await self.store.events(limit=100)],
            "tickets": [rpc_work._ticket(row) for row in await self.tickets()],
        }

    async def told(self, step: Awaitable[Any]) -> tuple[set[str], set[str]]:
        """Run *step*, also when it fails: ``(what shows a change, what was reported)``."""
        before = await self.shown()
        self.changes.clear()
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await step
        after = await self.shown()
        return {name for name in before if before[name] != after[name]}, set(self.changes)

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
