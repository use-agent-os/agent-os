"""The run that writes a change of the code, and what this machine needs for one.

Nothing here publishes anything. A run takes these steps. Before each it asks whether
changes are still not held and the ticket is still open:

1. Fetch the repository, or go on from an earlier version, and write that out as plain
   files in ``state/work/trees``.
2. One turn with the tools of ``work.model.CHANGE_TOOLS``, which reach that folder only.
3. Commit what is there, once the turn and every tool call of it have ended.
4. Write the commit out again in ``state/work/repos``, where no tool of an agent may
   write, and run the owner's check on that copy.
5. Put the change on record in one transaction: it is ``ready`` and waits for the owner.

Runs go one at a time, and a run that was cut off is done again from the start under a new
number. So whatever is in the two folders between two runs is a leftover
(:meth:`ChangeRuns.tidy`).

What people, files, the check and the model wrote never gets into a log line or an error.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import structlog

from agentos.gateway.work_change_store import ChangeStore
from agentos.gateway.work_checks import (
    CANNOT_CONFINE,
    CannotConfineError,
    CheckRunner,
    read_path_allowed,
)
from agentos.gateway.work_store import WorkStore
from agentos.work import change
from agentos.work.config import WorkConfig
from agentos.work.engine import RunResult, RunSpoiledError
from agentos.work.model import SOURCE, Row, cut
from agentos.work.prompt import MAX_NOTES, change_message
from agentos.work.repository import (
    NO_CHANGE,
    Author,
    FileDiff,
    Repository,
    RepositoryError,
    Snapshot,
    remove_folder,
    work_ref,
)

log = structlog.get_logger(__name__)

#: How long changes stay held after a check could not be confined although the probe
#: before it worked. As long as an answer of the probe is good for.
UNCONFINED_MS = 10 * 60 * 1000
_REF = re.compile(r"([A-Za-z0-9_-]{1,64})/([1-9][0-9]{0,8})")


class _NotNowError(Exception):
    """Changes are held, or the ticket was stopped: the run ends before its next step."""


@dataclass(frozen=True, slots=True)
class _Start:
    """What a version is made from. The owner is shown *parent* against its commit."""

    branch: str
    base: str
    parent: str
    files: str


#: ``turn(ticket, message, folder)``: one turn that writes in *folder*.
Turn = Callable[[Row, str, Path], Awaitable[RunResult]]


class ChangeRuns:
    """Writes the changes of one repository, one after another."""

    def __init__(
        self,
        work: WorkConfig,
        *,
        folder: Path,
        repository: Repository,
        new_checks: Callable[[], CheckRunner],
        private: Sequence[Path],
        store: WorkStore,
        changes: ChangeStore,
        turn: Turn,
        hold: Callable[[], str | None],
        clean: Callable[[str, Path], str],
        clock: Callable[[], int],
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        """*folder* is ``state/work``, without a link in it. *hold* includes :attr:`held`.

        *private* is what no check may read. *clean* makes a text safe to publish that may
        name the folder it is given.
        """
        self.trees = folder / "trees"
        #: Protected, as all of ``repos`` is. No GitHub account has a name like this.
        self.copies = folder / "repos" / ".checks"
        self.repository = repository
        self._work = work
        self._new_checks = new_checks
        self._checks: CheckRunner | None = None
        self._private = tuple(private)
        self._store = store
        self._changes = changes
        self._turn = turn
        self._hold = hold
        self._clean = clean
        self._clock = clock
        self._which = which
        #: What :meth:`look` found last.
        self.held: str | None = None
        self._unconfined_at_ms: int | None = None
        self._running: tuple[str, asyncio.Task[RunResult]] | None = None
        #: A run or a decision may have left something for :meth:`tidy`.
        self.untidy = True

    # ── what this machine needs ──────────────────────────────────────────────

    async def look(self) -> str | None:
        """What this machine lacks for a change, as one fixed word; ``None`` when nothing.

        Proving that a check can be confined takes a moment, so that answer is kept for
        ten minutes. A run asks again before it pays for a turn, and before its check.
        """
        self.held = await self._lacks()
        return self.held

    async def _lacks(self) -> str | None:
        for path in self._work.change.check_read_paths:
            if not await asyncio.to_thread(read_path_allowed, path, self._private):
                return "check_path_refused"
        if self._which("git") is None:
            return "git_not_found"
        if self._unconfined_at_ms is not None:
            if 0 <= self._clock() - self._unconfined_at_ms < UNCONFINED_MS:
                return CANNOT_CONFINE
            self._unconfined_at_ms = None
        self._checks = self._checks or self._new_checks()
        return await self._checks.hold_reason()

    # ── one run ──────────────────────────────────────────────────────────────

    async def run(self, ticket: Row, events: Sequence[Row], earlier: Sequence[Row]) -> RunResult:
        """Write, check and record one change for a ticket that was just claimed for it."""
        work = asyncio.ensure_future(self._attempt(ticket, events, earlier))
        self._running = (ticket["ticket_id"], work)
        try:
            return await work
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # the gateway is stopping
            return RunResult(failed="run_failed")  # the ticket was stopped, so nobody reads it
        finally:
            self._running = None

    def cancel(self, ticket_id: str) -> None:
        """End the run of *ticket_id* at whatever step it is, if that is what runs now."""
        if self._running is not None and self._running[0] == ticket_id:
            self._running[1].cancel()

    async def _attempt(
        self, ticket: Row, events: Sequence[Row], earlier: Sequence[Row]
    ) -> RunResult:
        """The steps, and what each way to fail means for the ticket."""
        name = f"{ticket['ticket_id']}-{ticket['attempt']}"
        tree, copy = self.trees / name, self.copies / name
        self.untidy = True
        try:
            return await self._steps(ticket, events, earlier, tree, copy)
        except _NotNowError:
            return RunResult(put_back=True)
        except CannotConfineError:
            self._unconfined_at_ms = self._clock()
            await self.look()
            return RunResult(lost=change.NOT_CONFINED)
        except RepositoryError as exc:
            # Fixed words, and the only place where trouble of the machine is told.
            log.warning("work.change_failed", ticket_id=ticket["ticket_id"], error=str(exc))
            return RunResult(failed=change.failure(exc.code, exc.detail))
        except RunSpoiledError:
            raise
        except Exception as exc:  # noqa: BLE001 - its text may be what somebody wrote
            log.warning(
                "work.change_failed", ticket_id=ticket["ticket_id"], error=type(exc).__name__
            )
            return RunResult(failed="run_failed")
        finally:
            await self._remove(tree)
            await self._remove(copy)

    async def _steps(
        self, ticket: Row, events: Sequence[Row], earlier: Sequence[Row], tree: Path, copy: Path
    ) -> RunResult:
        ticket_id, attempt, number = ticket["ticket_id"], ticket["attempt"], ticket["number"]
        login = str((await self._store.source(SOURCE) or {}).get("account_login") or "")
        if not login:
            return RunResult(failed="run_failed")  # nobody a commit could name as its author
        await self._go_on(ticket)
        start = await self._start(ticket_id)
        await self._go_on(ticket)
        await self.repository.export(start.files, tree)
        message = change_message(
            ticket,
            events,
            earlier=earlier,
            notes=await self._store.owner_notes(ticket, limit=MAX_NOTES),
            fence=_fenced,
            files=await self.repository.files(start.files),
            carries_on=start.files != start.base,
            max_files=change.MAX_FILES,
            max_diff_kb=self._work.change.max_diff_kb,
        )
        # Asked anew, not from the last ten minutes: a turn costs, and without a check
        # there is no change to look at.
        self._checks = checks = self._new_checks()
        await self.look()
        await self._go_on(ticket)

        ended = await self._turn(ticket, message, tree)
        if ended.failed or ended.put_back:
            return ended
        await self._go_on(ticket)
        title = change.pull_title(
            ticket["title"], number, clean=lambda text: self._clean(text, tree)
        )
        snapshot = await self._snapshot(ticket, start, tree, login, title)
        await self._remove(tree)
        await self._go_on(ticket)
        await self.repository.export(snapshot.commit, copy)
        await self._go_on(ticket)
        started_at_ms = self._clock()
        done = await checks.run(copy)
        await self._remove(copy)
        check = change.CheckResult(
            state=done.state,
            command=tuple(self._work.change.check_command),
            exit_code=done.exit_code,
            started_at_ms=started_at_ms,
            duration_ms=done.duration_ms,
            output=done.output,
            output_cut=done.output_cut,
        )

        def clean(text: str) -> str:
            # Half a character of two cannot be stored, and a model can write one.
            return self._clean(text.encode("utf-8", "replace").decode(), tree)

        prepared = change.Prepared(
            base_branch=start.branch,
            base_sha=start.base,
            parent_sha=start.parent,
            commit_sha=snapshot.commit,
            head_owner=login,
            head_owner_id=self._work.github.account_id or 0,
            branch=change.branch_name(number, ticket_id),
            title=title,
            body=change.pull_body(ended.answer, number, check, clean=clean),
            reply=change.issue_reply(ended.answer, clean=clean),
            commit_message=change.commit_message(title, number),
            summary=cut(clean(ended.answer), change.MAX_SUMMARY_CHARS),
            files=tuple(map(_changed_file, snapshot.files)),
            check=check,
        )
        await self._go_on(ticket)
        await self._changes.ready(ticket_id, attempt, prepared, now_ms=self._clock())
        return RunResult(recorded=True)

    async def _go_on(self, ticket: Row) -> None:
        """Asked before each step: may it still be taken?"""
        if self._hold() is not None:
            raise _NotNowError
        now = await self._store.ticket(ticket["ticket_id"])
        if now is None or now["ended_at_ms"] is not None:
            raise _NotNowError

    async def _start(self, ticket_id: str) -> _Start:
        """Where this version starts.

        The base is the one that the version it goes on from was made on, or the commit
        that is public already. A newer one would put into the change whatever the
        repository did meanwhile, backwards. Only a first version, or one after a discard
        of everything there was, starts from what the repository has now.
        """
        files, parent = await self._changes.start_point(ticket_id)
        known = parent or files
        if known is None:
            branch = await self.repository.default_branch()
            base = await self.repository.fetch(branch)
        else:
            branch, base = await self._changes.base_of(ticket_id, known)
        return _Start(branch, base, parent or base, files or base)

    async def _snapshot(
        self, ticket: Row, start: _Start, tree: Path, login: str, title: str
    ) -> Snapshot:
        """Commit what the turn left in *tree*, if the turn changed anything."""
        snapshot = await self.repository.snapshot(
            tree,
            parent=start.parent,
            ref=work_ref(ticket["ticket_id"], ticket["attempt"]),
            author=Author(
                login, f"{self._work.github.account_id}+{login}@users.noreply.github.com"
            ),
            at=self._clock() // 1000,
            message=change.commit_message(title, ticket["number"]),
            max_diff_bytes=self._work.change.max_diff_kb * 1024,
        )
        # Not the parent: an earlier version has changes against that one by itself.
        if start.files != start.parent:
            if not await self.repository.diff(start.files, snapshot.commit):
                raise RepositoryError(NO_CHANGE)
        return snapshot

    # ── what is left behind ──────────────────────────────────────────────────

    async def _remove(self, folder: Path) -> None:
        with contextlib.suppress(RepositoryError):  # tidy() tries again, and says so
            await remove_folder(folder)

    async def tidy(self) -> None:
        """Delete what a run left in its folders, and the commits nobody needs any more.

        Between two runs only. A commit goes when its run did not finish, or when the
        owner discarded a change that was never approved. All others stay, as the owner
        can still read them and a later version may start from them.
        """
        if not self.untidy:
            return
        try:
            for folder in (self.trees, self.copies):
                await remove_folder(folder)
            kept = await self._changes.kept()
            for ticket_id, attempt in await asyncio.to_thread(_refs, self.repository.git_dir):
                if (ticket_id, attempt) not in kept:
                    await self.repository.drop(work_ref(ticket_id, attempt))
            self.untidy = False
        except RepositoryError as exc:
            log.warning("work.change_not_tidied", error=str(exc))


def _refs(git_dir: Path) -> list[tuple[str, int]]:
    """The versions the repository keeps a commit of. Blocking.

    Read from its folder: every ref is a file there, as nothing ever packs them.
    """
    files = (git_dir / "refs" / "work").glob("*/*")
    names = [_REF.fullmatch(f"{file.parent.name}/{file.name}") for file in files]
    return [(name[1], int(name[2])) for name in names if name]


def _fenced(text: str, source: str) -> str:
    from agentos.safety.injection_guard import wrap_untrusted_boundary

    return wrap_untrusted_boundary(text, source)


def _changed_file(file: FileDiff) -> change.ChangedFile:
    # The lines before the first hunk are git's own, ``+++ b/name`` among them.
    _head, _, hunks = file.text.partition("\n@@")
    added = "".join(f"{line[1:]}\n" for line in hunks.split("\n") if line.startswith("+"))
    return change.ChangedFile(
        path=file.path,
        status=file.status,
        added=file.added,
        removed=file.removed,
        old_path=file.old_path,
        flags=change.file_flags(
            file.path,
            old_path=file.old_path,
            executable=file.mode == "100755",
            added_text=added,
        ),
    )
