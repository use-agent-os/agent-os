"""A gateway that writes changes: the real turn runner, tools, git and database.

The model follows a script, GitHub is in memory, and the repository and its fork are bare
ones on this disk. Checks run on a stand-in unless a test asks for the real ones.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agentos.gateway import work_checks
from agentos.gateway.session_services import get_session_storage
from agentos.gateway.work_checks import CheckRunner
from agentos.gateway.work_wiring import WorkService
from agentos.sandbox.backend.base import Backend
from agentos.sandbox.types import SandboxRequest, SandboxResult
from agentos.work.change import CHANGES_AVAILABLE
from agentos.work.repository import Repository
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_work_end_to_end import ALICE, Gateway
from tests.test_work.git_rig import REPO, Place, git

FORM = "@helper-bot change: serve on port 8080"
WRITE = ("write_file", {"path": "src/port.py", "content": "PORT = 8080\n"})
SAID = "I added src/port.py, which sets the port to 8080, as the issue asks."
#: Where a run can be cut off: during each of them, or right after.
STEPS = ("fetch", "export", "turn", "snapshot", "copy", "check")
FILES = {"src/app.py": "PORT = 80\n", "README.md": "# Site\n"}


class Stand(Backend):
    """Stands for bubblewrap. ``codes`` and ``probes`` are used up; their last one stays."""

    name = "stand"

    def __init__(self) -> None:
        self.codes, self.probes = [0], [True]
        self.output = "2 passed\n"
        self.result: dict[str, Any] = {}
        #: What each check found in its folder, and the folder.
        self.seen: list[dict[str, bytes]] = []
        self.folders: list[Path] = []
        self.probed = 0
        #: What bubblewrap says when a probe fails. Awaited in the middle of every probe.
        self.complaint = ""
        self.while_probing: Callable[[], Awaitable[None]] | None = None
        #: Awaited in the middle of the next check.
        self.during: Callable[[], Awaitable[None]] | None = None

    def available(self) -> bool:
        return True

    @staticmethod
    def _next(values: list[Any]) -> Any:
        return values.pop(0) if len(values) > 1 else values[0]

    async def run(self, request: SandboxRequest) -> SandboxResult:
        probing = request.argv[-3:] == work_checks._PROBE
        if probing:
            self.probed += 1
            if self.while_probing is not None:
                await self.while_probing()
            code = 37 if self._next(self.probes) else 1
        else:
            self.folders.append(request.cwd)
            self.seen.append(files_in(request.cwd))
            during, self.during = self.during, None
            if during is not None:
                await during()
            code = self._next(self.codes)
        return SandboxResult(
            returncode=code,
            stdout="" if probing else self.output,
            stderr=self.complaint if probing else f"{work_checks._STARTED}\n",
            wall_time_s=0.5,
            backend_used=self.name,
            **({} if probing else self.result),
        )


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


class ChangeGateway(Gateway):
    """A :class:`Gateway` whose allowed person may ask for changes."""

    def __init__(self, base: Path, hub: FakeGitHub, *, new: bool = True, **settings: Any) -> None:
        super().__init__(base, hub)
        self.place = Place(base / "git", new=new)
        if new:
            self.place.commit(FILES)
        self.stand = Stand()
        self.config.work.change = type(self.config.work.change)(
            **{
                "enabled": True,
                "allowed_users": [{"id": ALICE, "login": "alice"}],
                "check_command": ["make", "test"],
                **settings,
            }
        )
        self.available = CHANGES_AVAILABLE
        #: ``None``: the real ones, on this machine.
        self.new_checks: Callable[[], CheckRunner] | None = lambda: CheckRunner(
            ["make", "test"], timeout_s=5, backend=self.stand
        )
        self.change_timeout_s: float | None = 30.0

    async def open(self) -> ChangeGateway:
        await super().open()
        self.service = WorkService(
            self.config,
            storage=get_session_storage(self.sessions),
            session_manager=self.sessions,
            task_runtime=self.runtime,
            broadcast=self._ignore,
            runner=self.hub.run,
            clock=self.hub.now_ms,
            which=lambda name: f"/usr/bin/{name}",
            run_timeout_s=30,
            changes_available=self.available,
            # Where a gateway keeps it: a folder that is protected.
            repository=Repository(
                Path(self.config.state_dir).resolve() / "work" / "repos",
                REPO,
                address=f"file://{self.place.remotes}",
                protocol="file",
            ),
            new_checks=self.new_checks,
            change_timeout_s=self.change_timeout_s,
        )
        self.runs = self.service.change_runs
        return self

    def hook(self, step: str, act: Callable[[], Awaitable[None]], *, after: bool = False) -> None:
        """Do *act* once, in the middle of *step* of the next run, or right after it."""
        assert self.runs is not None
        if not after and step in ("turn", "check"):
            if step == "check":
                self.stand.during = act
            else:
                self.model.script.insert(1, act)
            return
        target, name = {
            "fetch": (self.runs.repository, "fetch"),
            "export": (self.runs.repository, "export"),
            "turn": (self.runs, "_turn"),
            "snapshot": (self.runs.repository, "snapshot"),
            "copy": (self.runs.repository, "export"),
            "check": (self.runs, "_remove"),
            "ready": (self.runs._changes, "ready"),
        }[step]
        real = getattr(target, name)
        # The second folder is written like the first, and goes away after the check.
        skip = {"copy": 1, "check": 1}.get(step, 0)

        async def _hooked(*args: Any, **how: Any) -> Any:
            nonlocal skip
            skip -= 1
            if skip != -1:
                return await real(*args, **how)
            first = not after or step == "check"
            if first:
                await act()
            done = await real(*args, **how)
            if not first:
                await act()
            return done

        setattr(target, name, _hooked)

    async def ask(self, text: str = FORM, number: int = 7) -> None:
        self.hub.say(number, ALICE, text)
        await self.service.poll_once()

    async def change(self, attempt: int | None = None) -> dict[str, Any]:
        (ticket,) = await self.tickets()
        row = await self.service.change_store.get(ticket["ticket_id"], attempt)
        assert row is not None
        return row

    async def states(self) -> list[tuple[int, str, str | None]]:
        """Every change there is: attempt, state and reason."""
        storage = self.service.store._storage
        sql = "SELECT attempt, state, state_reason FROM work_changes ORDER BY ticket_id, attempt"
        async with storage.conn.execute(sql) as cur:
            return [tuple(row) for row in await cur.fetchall()]

    async def where(self) -> tuple[str, str | None]:
        (ticket,) = await self.tickets()
        return ticket["stage"], ticket["stage_reason"]

    def left(self) -> list[str]:
        """What is in the folders of a run: nothing, between two of them."""
        assert self.runs is not None
        found = []
        for folder in (self.runs.trees, self.runs.copies):
            found += [path.name for path in folder.glob("*")]
        return found

    def refs(self) -> list[str]:
        assert self.runs is not None
        folder = self.runs.repository.git_dir / "refs" / "work"
        return sorted(path.relative_to(folder).as_posix() for path in folder.glob("*/*"))

    def shown(self, commit: str, path: str) -> bytes:
        """A file of a commit, read with plain git from the gateway's repository."""
        assert self.runs is not None
        return git("show", f"{commit}:{path}", cwd=self.runs.repository.git_dir)

    def nothing_public(self) -> bool:
        """No write reached GitHub, and nobody pushed to the repository or the fork."""
        posts = [args for args, _stdin in self.hub.calls if "--method" in args]
        writes = [args for args in posts if args[args.index("--method") + 1] != "GET"]
        heads = [
            git("for-each-ref", "--format=%(refname)", cwd=bare).decode().split()
            for bare in (self.place.fork, self.place.upstream)
        ]
        return not writes and heads == [[], ["refs/heads/main"]]


async def freeze() -> None:
    """The process stops here for good, as far as anybody outside can tell."""
    await asyncio.Event().wait()
