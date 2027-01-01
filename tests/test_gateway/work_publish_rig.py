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

#: What the first publication of a ticket calls, one after another, from the approval to
#: the reply. A test cuts in before or after each of them, by its place in here.
FIRST = (
    *("account", "upstream", "pulls", "account", "create_fork", "upstream"),
    *("account", "pulls", "account", "push", "note_pushed"),
    *("account", "pulls", "account", "create_pull", "published", "stage_reply"),
    *("account", "find_reply", "post_reply", "record_reply"),
)
#: The same for a later version, whose fork and pull request are known.
NEXT = (
    *("account", "upstream", "account", "pull", "account", "push", "note_pushed"),
    *("account", "pull", "published", "stage_reply"),
    *("account", "find_reply", "post_reply", "record_reply"),
)
#: Those that write to GitHub, and what they leave there.
WRITES = {"create_fork": "forks", "create_pull": "pulls", "post_reply": "issues"}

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
        #: The calls since the last approval, and what to do at one of them.
        self.trace: list[str] = []
        self._cuts: list[tuple[int | str, bool, Callable[[], Awaitable[None]]]] = []
        self.reasons: list[str] = []
        self.how: dict[str, Any] = {}

    async def open(self, *, looks: bool = True) -> Desk:
        """*looks*: at this machine, before anything else, as the run loop does."""
        OPEN.append(self)
        self.storage = SessionStorage(str(self.base / "sessions.db"))
        await self.storage.connect()
        self.repository = Repository(
            Path(self.config.state_dir).resolve() / "work" / "repos",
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
        self._watch()
        await service.start()
        for task in service._tasks:
            task.cancel()  # the tests take the turns of the loops
        service._tasks = []
        work_wiring.set_work_service(service)
        if looks:
            await service._changes_ready()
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

    async def ask(
        self, text: str = FORM, *, files: dict[str, str] | None = None, number: int = 7
    ) -> dict[str, Any]:
        """Alice asks in the thread, and a run answers; the newest change."""
        if files is not None:
            self.turns = [(files, SAID)]
        login = self.hub.state["users"][str(self.hub.state["signed_in"])]["login"]
        self.hub.say(number, ALICE, text.replace("@helper-bot", f"@{login}"))
        await self.service.poll_once()
        await self.service.run_waiting()
        return await self.change()

    async def approve(self) -> dict[str, Any]:
        """The owner approves what the page shows, by the real call."""
        shown = await self.shown()
        answer = await call("work.change.approve", approval(shown))
        assert answer.error is None and answer.payload["approved"], answer
        self.trace.clear()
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

    def _watch(self) -> None:
        service = self.service
        changes = service.change_store
        for owner, names in (
            (
                service.publisher._github,
                ("account", "upstream", "create_fork", "pulls", "pull", "create_pull"),
            ),
            (service.engine._github, ("account", "find_reply", "post_reply")),
            (self.repository, ("push",)),
            (changes, ("note_pushed", "published")),
            (service.engine, ("stage_reply",)),
            (service.store, ("record_reply",)),
        ):
            for name in names:
                setattr(owner, name, self._watched(name, getattr(owner, name)))
        service.publisher._stage_reply = service.engine.stage_reply

    def _watched(self, name: str, real: Callable[..., Awaitable[Any]]) -> Any:
        async def _call(*args: Any, **how: Any) -> Any:
            place = len(self.trace)
            self.trace.append(name)
            due = [cut for cut in self._cuts if cut[0] in (place, name)]
            self._cuts = [cut for cut in self._cuts if cut not in due]
            for _at, after, act in due:
                if not after:
                    await act()
            answer = await real(*args, **how)
            for _at, after, act in due:
                if after:
                    await act()
            return answer

        return _call

    def cut(
        self, at: int | str, act: Callable[[], Awaitable[None]], *, after: bool = False
    ) -> None:
        """Do *act* once: right before the call at that place since the approval, or the
        next one of that name, or right after it."""
        self._cuts.append((at, after, act))

    async def reach(self, at: int | str, *, after: bool = False) -> asyncio.Task[None]:
        """Publish and post up to that call, and hang there for good."""
        reached = asyncio.Event()

        async def _hang() -> None:
            reached.set()
            await asyncio.Event().wait()

        self.cut(at, _hang, after=after)
        running = asyncio.create_task(self.round())
        waiting = asyncio.create_task(reached.wait())
        await asyncio.wait({running, waiting}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        assert reached.is_set(), f"it never got to {at}: {self.trace}"
        return running
