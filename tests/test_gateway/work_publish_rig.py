"""One gateway process that writes and publishes changes, without a model.

The service, the stores, the outbox, the run and git are the real ones. A turn is a
function that writes the files it is given. GitHub is in memory, over bare repositories on
this disk. Another :class:`Desk` on the same folder is the next process.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agentos.gateway import work_wiring
from agentos.gateway.work_checks import CheckRunner
from agentos.gateway.work_wiring import WorkService
from agentos.paths import state_dir
from agentos.session.storage import SessionStorage
from agentos.work.engine import RunResult
from agentos.work.repository import Repository
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_work_change import approval, call
from tests.test_gateway.test_work_service import AGENT, ALICE, _config
from tests.test_gateway.work_change_rig import FILES, FORM, Stand
from tests.test_work.git_rig import REPO, Place, git

SAID = "I added src/port.py, which sets the port to 8080, as the issue asks."
FORK = "helper-bot/site"
LINK = "https://github.invalid/acme/site/pull/8"

#: Every call a publication makes, in the order it makes them, and whose it is.
CALLS = {
    "account": "github",
    "upstream": "github",
    "create_fork": "github",
    "pulls": "github",
    "push": "git",
    "note_pushed": "changes",
    "create_pull": "github",
    "published": "changes",
    "stage_reply": "engine",
    "find_reply": "github",
    "post_reply": "github",
    "record_reply": "store",
}

#: Every :class:`Desk` that was opened and not closed yet.
OPEN: list[Desk] = []


class Desk:
    def __init__(self, base: Path, hub: FakeGitHub, *, new: bool = True, **settings: Any) -> None:
        self.base, self.hub = base, hub
        self.place = Place(base / "git", new=new)
        if new:
            self.place.commit(FILES)
            shutil.rmtree(self.place.fork)  # GitHub makes it, when it is asked to
            hub.serve(self.place.remotes)
        github = settings.pop("github", {})
        self.config = _config(
            base,
            github=github,
            work={
                "change": {
                    "enabled": True,
                    "allowed_users": [{"id": ALICE, "login": "alice"}],
                    "check_command": ["make", "test"],
                    **settings,
                }
            },
        )
        self.stand = Stand()
        #: What the next turns write, one after another, and what they say.
        self.turns: list[tuple[dict[str, str], str]] = [
            ({"src/port.py": "PORT = 8080\n"}, SAID),
        ]
        self.naps: list[float] = []
        self.reasons: list[str] = []
        self.how: dict[str, Any] = {}

    async def open(self) -> Desk:
        OPEN.append(self)
        self.storage = SessionStorage(str(self.base / "sessions.db"))
        await self.storage.connect()
        self.repository = Repository(
            state_dir("work").resolve() / "repos",
            REPO,
            **{"address": f"file://{self.place.remotes}", "protocol": "file", **self.how},
        )
        self.service = WorkService(
            self.config,
            storage=self.storage,
            session_manager=None,
            task_runtime=SimpleNamespace(admitting=True),
            broadcast=self._broadcast,
            runner=self.hub.run,
            clock=self.hub.now_ms,
            which=lambda name: f"/usr/bin/{name}",
            changes_available=True,
            repository=self.repository,
            new_checks=lambda: CheckRunner(["make", "test"], timeout_s=5, backend=self.stand),
        )
        service = self.service
        service.change_runs._turn = self._turn
        service.publisher._sleep = self._nap
        # Another process than the one before it, although both are in this one.
        service.outbox._owner = service.publications._owner = uuid.uuid4().hex
        told = service._on_change
        service.publisher._changed = lambda reason: (self.reasons.append(reason), told(reason))
        await service.start()
        for task in service._tasks:
            task.cancel()  # the tests take the turns of the loops
        service._tasks = []
        work_wiring.set_work_service(service)
        return self

    async def close(self) -> None:
        if self in OPEN:
            OPEN.remove(self)
            await self.service.close()
            await self.storage.close()

    async def _broadcast(self, _name: str, _payload: dict[str, Any]) -> None:
        return None

    async def _nap(self, seconds: float) -> None:
        self.naps.append(seconds)

    async def _turn(self, _ticket: Any, _message: str, tree: Path) -> RunResult:
        files, said = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        for name, text in files.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(text, encoding="utf-8")
        return RunResult(answer=said)

    # ── what people do ───────────────────────────────────────────────────────

    async def ask(self, text: str = FORM, *, files: dict[str, str] | None = None) -> dict[str, Any]:
        """Alice asks in the thread, and a run answers; the newest change."""
        if files is not None:
            self.turns = [(files, SAID)]
        self.hub.say(7, ALICE, text)
        await self.service.poll_once()
        await self.service.run_waiting()
        return await self.change()

    async def approve(self) -> dict[str, Any]:
        """The owner approves what the page shows, by the real call."""
        shown = (await call("work.change.get", {"ticketId": self.ticket_id})).payload["change"]
        answer = await call("work.change.approve", approval(shown))
        assert answer.error is None and answer.payload["approved"], answer
        return shown

    async def owner(self, method: str, **params: Any) -> dict[str, Any]:
        answer = await call(method, {"ticketId": self.ticket_id, **params})
        assert answer.error is None, answer.error
        return answer.payload

    async def round(self) -> None:
        """What the loops do once: publish, then post."""
        await self.service.publish_waiting()
        await self.service.post_waiting()

    async def settle(self, rounds: int = 3) -> None:
        for _ in range(rounds):
            await self.round()
            self.hub.tick(1900)  # past the longest pause between two tries

    # ── what is there ────────────────────────────────────────────────────────

    @property
    def ticket_id(self) -> str:
        return self._ticket["ticket_id"]

    async def ticket(self) -> dict[str, Any]:
        """The newest ticket."""
        self._ticket = (await self.service.store.tickets(limit=5))[0]
        return self._ticket

    async def change(self, attempt: int | None = None) -> dict[str, Any]:
        ticket = await self.ticket()
        row = await self.service.change_store.get(ticket["ticket_id"], attempt)
        assert row is not None
        return row

    async def where(self) -> tuple[str, str | None, str, str | None]:
        """``(stage, its reason, the state of the newest change, its reason)``."""
        change, ticket = await self.change(), await self.ticket()
        return ticket["stage"], ticket["stage_reason"], change["state"], change["state_reason"]

    async def shown(self) -> dict[str, Any]:
        """The change as the page gets it."""
        await self.ticket()
        return (await call("work.change.get", {"ticketId": self.ticket_id})).payload["change"]

    async def delivery(self) -> dict[str, Any]:
        """The outbox row of the newest version's publication."""
        change = await self.change()
        name = f"work:{change['ticket_id']}:{change['attempt']}:publish"
        row = await self.service.publications.get(name)
        assert row is not None
        return row

    def replies(self) -> list[str]:
        """What stands in the thread by the agent, without the hidden marker."""
        return [said["body"].split("\n", 1)[1] for said in self.hub.in_thread(7, AGENT)]

    def refs(self, repo: str = FORK) -> dict[str, str]:
        """Every branch of a repository but its default one, and the commit it is at."""
        bare = self.place.remotes / f"{repo}.git"
        if not bare.exists():
            return {}
        listed = git("for-each-ref", "--format=%(refname:short) %(objectname)", cwd=bare)
        found = dict(line.split() for line in listed.decode().splitlines())
        found.pop("main", None)
        return found

    def sent(self) -> list[str]:
        """The writes to GitHub, by what they made."""
        return [path.split("/")[3] for path, _body in self.hub.writes()]

    # ── cutting in ───────────────────────────────────────────────────────────

    def hook(self, name: str, act: Callable[[], Awaitable[None]], *, after: bool = False) -> None:
        """Do *act* once, right before the next call of *name* or right after it."""
        service = self.service
        owner = {
            "github": service.engine._github,
            "git": self.repository,
            "changes": service.change_store,
            "engine": service.engine,
            "store": service.store,
        }[CALLS[name]]
        real, done = getattr(owner, name), False

        async def _hooked(*args: Any, **how: Any) -> Any:
            nonlocal done
            first, done = not done, True
            if first and not after:
                await act()
            answer = await real(*args, **how)
            if first and after:
                await act()
            return answer

        setattr(owner, name, _hooked)
        if name == "stage_reply":
            service.publisher._stage_reply = _hooked

    async def cut_off(self, name: str, *, after: bool = False) -> asyncio.Task[None]:
        """Publish and post until *name* is called, and stop there for good."""
        reached = asyncio.Event()

        async def _hang() -> None:
            reached.set()
            await asyncio.Event().wait()

        self.hook(name, _hang, after=after)
        running = asyncio.create_task(self.round())
        waiting = asyncio.create_task(reached.wait())
        await asyncio.wait({running, waiting}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        assert reached.is_set(), f"it never got to {name}"
        return running
