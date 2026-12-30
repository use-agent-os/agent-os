"""Git built-in tools: git_status, git_diff, git_commit, git_log."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import json
import os
import re
import shlex
import shutil
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from agentos.redact import redact_sensitive_text
from agentos.sandbox.integration import (
    SandboxWorkdirError,
    confine_sandbox_cwd,
    get_runtime,
    run_under_backend,
    sandbox_workspace_root,
    sandboxed,
)
from agentos.sandbox.policy import build_policy, select_level
from agentos.sandbox.procio import terminate_process_group
from agentos.tools.authority import sandbox_requirement_unmet
from agentos.tools.builtin import filesystem
from agentos.tools.confined_git import (
    CONFINED_ENV,
    HIDDEN,
    INDEX_LISTING,
    SUBCOMMAND_OPTIONS,
    UNREADABLE_INDEX,
    UNREADABLE_SETTINGS,
    UNREADABLE_TREE,
    ConfinedGit,
    Found,
    Repository,
    both,
    commit_question,
    confine,
    find,
    leaving_out,
    list_tree,
    listing_for,
    names_in,
    refused,
    top_options,
    unknown,
)
from agentos.tools.path_policy import reject_foreign_host_path
from agentos.tools.registry import tool
from agentos.tools.types import SafeToolError, ToolError, current_tool_context


def _effective_workdir(workdir: str | None, tool_name: str = "git") -> str | None:
    ctx = current_tool_context.get()
    if filesystem._strict_read_roots():
        return str(filesystem.confined_read_path(tool_name, workdir))
    if workdir:
        workspace = (
            Path(ctx.workspace_dir).expanduser().resolve(strict=False)
            if ctx is not None and ctx.workspace_dir
            else None
        )
        reject_foreign_host_path(workdir, platform=os.name, workspace=workspace)
        # A relative workdir must be joined onto the workspace, mirroring
        # ``shell._effective_workdir``. Returning it raw made ``_run_git``
        # resolve it against the process CWD instead — inspecting a different
        # repository than the caller asked for when the gateway runs anywhere
        # but the workspace (#1566).
        raw = Path(workdir).expanduser()
        if not raw.is_absolute() and ctx and ctx.workspace_dir:
            return str((Path(ctx.workspace_dir).expanduser().resolve() / raw).resolve())
        return str(raw.resolve())
    if ctx and ctx.workspace_dir:
        return str(Path(ctx.workspace_dir).expanduser().resolve())
    return None


def _reject_foreign_git_path(path: str) -> None:
    ctx = current_tool_context.get()
    workspace = (
        Path(ctx.workspace_dir).expanduser().resolve(strict=False)
        if ctx is not None and ctx.workspace_dir
        else None
    )
    reject_foreign_host_path(path, platform=os.name, workspace=workspace)


def _pathspec(tool_name: str, path: str, cwd: str | None) -> str:
    """*path* as given to git, refused where the file tools refuse to read it.

    Git itself refuses a path outside the repository. In a strict workspace
    the file tools' check comes first, and an alias of the workspace means
    here what it means to them.
    """
    _reject_foreign_git_path(path)
    if not filesystem._strict_read_roots():
        return path
    given = Path(path).expanduser()
    if given.is_absolute():
        resolved = filesystem.confined_read_path(tool_name, path)
        return path if given.resolve(strict=False) == resolved else str(resolved)
    resolved = filesystem.confined_read_path(tool_name, str(Path(cwd or ".") / path), shown=path)
    # git tidies a path up as text, where ``link/..`` is another folder. So it is
    # given the place that was checked.
    return str(resolved) if ".." in given.parts else path


def _redact_git_output(output: str) -> str:
    """Mask credentials in git output before it reaches the model.

    ``git_diff`` hands back arbitrary repository content — a committed ``.env``
    is common enough not to be treated as the exotic case — so the assignment
    pass runs unconditionally (``code_file=False``) rather than being gated on
    the command shape the way :func:`redact_terminal_output` gates it: the git
    argv says nothing about what kind of content is coming back.

    ``file_read=True`` for the same reason the file surfaces use it: a diff is
    file content, and an agent that pipes one back through ``git apply`` must
    not write a head/tail mask that reads as a real-but-truncated credential.
    The sentinel is syntactically invalid, so the round trip fails loudly.
    """
    redacted = redact_sensitive_text(output, force=True, code_file=False, file_read=True)
    return redacted if redacted is not None else output


#: How this tool call runs git, worked out once for the commands it is made of.
_prepared: contextvars.ContextVar[ConfinedGit | None] = contextvars.ContextVar(
    "git_prepared", default=None
)


async def _read(
    *args: str,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    most: int | None = None,
    may_fail: bool = False,
    keep: bool = True,
) -> bytes:
    """What git prints for a check of a repository, or a refusal.

    *most* is how much that may be. With *may_fail* a git that fails before it
    printed a word is one that has nothing to say. Without *keep* it may be no
    more than the zero bytes that end each line.
    """
    returncode, out = await _exec_git(
        args, str(cwd), confined=True, listing=True, env=env, most=most, keep=keep
    )
    if returncode == 127:  # what the shell, or env, says that starts it
        raise SafeToolError("git blocked: there is no git on the PATH here.")
    if returncode != 0 and may_fail:
        if out:
            raise refused(UNREADABLE_TREE)
        return b""
    if returncode == 129 and "--show-scope" in args:
        raise SafeToolError(
            "git blocked: a turn confined to its workspace needs git 2.26 or newer here."
        )
    if returncode != 0:
        settings = "--show-scope" in args
        raise refused(UNREADABLE_SETTINGS if settings else UNREADABLE_INDEX)
    return out


async def _find(cwd: str | None) -> Found:
    """The repository a confined turn works in when it starts in *cwd*."""
    roots = filesystem._strict_read_roots()
    protected = filesystem.protected_places(roots)
    return await find(Path(cwd or Path.cwd()), roots, protected)


@contextlib.asynccontextmanager
async def _repository(
    cwd: str | None, *, writes: bool = False, tree: bool = True
) -> AsyncIterator[ConfinedGit | None]:
    """One tool call in *cwd*: for a confined turn, how git runs in all of it.

    ``None`` for any other turn.
    """
    if not filesystem._strict_read_roots():
        yield None
        return
    async with _confined(await _find(cwd), writes=writes, tree=tree) as confined:
        yield confined


@contextlib.asynccontextmanager
async def _confined(
    found: Found, *, writes: bool, tree: bool = True, index: Path | None = None
) -> AsyncIterator[ConfinedGit]:
    """Run git as a confined turn does in the repository *found*, with *index* for its index."""
    confined = await confine(found, writes=writes, git=_read, tree=tree, index=index)
    if confined.commit_needs is not None:
        raise SafeToolError(
            f"git_commit blocked: {confined.commit_needs}. The changes are left as they are:"
            " commit them from your own turn or a terminal."
        )
    token = _prepared.set(confined)
    try:
        yield confined
    finally:
        _prepared.reset(token)


def _with_notes(output: str, notes: tuple[str, ...]) -> str:
    """*output* and, under it, what a confined turn's git left out of it."""
    if not notes:
        return output
    if output and not output.endswith("\n"):
        output += "\n"
    return output + "\n".join(notes)


#: How a line begins in which git says so. What it shows of files begins otherwise.
_OUT_OF_MEMORY = re.compile(
    rb"^[^\s+-](?:\S*[ :]{0,3}(?:(?:in|de)flate\w{0,9}: o|O)ut of memory\b"
    rb"|[^\s:]* ?: .*: Cannot allocate memory$)",
    re.MULTILINE,
)
_IF_OUT_OF_MEMORY = " A very large file can be why: leave it out, or do this in your own turn."


def _out_of_memory(command: str) -> str:
    said = f"git {command} ran out of memory."
    if command == "add":  # which only git_commit runs
        said += " No commit was made."
    if sys.platform == "linux":
        said += (
            f" In a turn confined to its workspace each git may take {_MEMORY_KB / 1024**2:g} GB."
        )
    return said + _IF_OUT_OF_MEMORY


async def _run_git(*args: str, cwd: str | None = None) -> str:
    unmet = sandbox_requirement_unmet(current_tool_context.get())
    if unmet is not None:
        # git runs hooks and writes .git/: a process like any other.
        raise ToolError(f"git blocked: {unmet}")
    confined = _prepared.get()
    if confined is None and filesystem._strict_read_roots():
        raise RuntimeError("a confined turn runs git only as _confined prepares it")
    left_out = False
    if confined is None:
        returncode, out = await _exec_git(args, cwd, writes=args[0] in {"add", "commit"})
    else:
        returncode, out, left_out = await _run_confined(confined, args, cwd)
    output = _redact_git_output(out.decode("utf-8", errors="replace"))
    if returncode != 0 and confined is not None and _OUT_OF_MEMORY.search(out):
        raise SafeToolError(_out_of_memory(args[0]))
    if returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed (exit {returncode}):\n{output}")
    return _with_notes(output, (HIDDEN,) if left_out else ())


async def _run_confined(
    confined: ConfinedGit, args: tuple[str, ...], cwd: str | None
) -> tuple[int, bytes, bool]:
    """Run git as *confined* has it: exit code, output, and whether something was left out."""
    command, *rest = args
    own = (command, *SUBCOMMAND_OPTIONS.get(command, ()))
    listing, env = listing_for(command, rest), confined.repository.env
    writes = command in {"add", "commit"}
    left_out: set[str] = set()
    while True:
        # A status takes the lock of the index to note new file times in it, and is in
        # the owner's way then. A diff may still do it: git has no switch for that alone.
        argv = ("--no-optional-locks", *confined.options, *own, *rest)
        argv += tuple(leaving_out(left_out, rest))
        answer = _exec_git(argv, cwd, writes=writes, confined=True, env=env)
        if listing is None:
            return *(await answer), False
        question = (*listing, *leaving_out(left_out, listing))
        (returncode, out), said = await both(answer, _ask(confined.options, question, cwd))
        if returncode != 0:  # what git fails with is not shown
            return returncode, out, False
        await _require_known(confined, question, said)
        # Asked again without what no tool reads, until the list has none of it. A file
        # somebody changes and changes back just now can be in the answer and not in the
        # list, whichever of them git makes first.
        more = await _protected_in(confined, question, said)
        if not more:
            return returncode, out, bool(left_out)
        if more & left_out:
            raise refused("git cannot leave the protected files out of this answer")
        left_out |= more


async def _ask(
    options: tuple[str, ...],
    listing: tuple[str, ...],
    cwd: str | None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, bytes]:
    argv = ("--no-optional-locks", *options, *listing)
    return await _exec_git(argv, cwd, confined=True, listing=True, env=env)


#: How many paths are compared in one go. A thread cannot be stopped, so this
#: is what a call that is given up still does.
_NAMES_AT_ONCE = 5_000


async def _protected_in(
    confined: ConfinedGit, listing: tuple[str, ...], said: tuple[int, bytes], **only: bool
) -> set[str]:
    """What of the paths git *said* for *listing* no tool reads for this turn."""
    names = names_in(listing, _listed(said), **only)
    found: set[str] = set()

    def some() -> set[str] | None:
        part = list(itertools.islice(names, _NAMES_AT_ONCE))
        return confined.places.among(part, confined.trees) if part else None

    while (more := await asyncio.to_thread(some)) is not None:
        found |= more
    return found


def _listed(said: tuple[int, bytes]) -> bytes:
    """The list git *said*, which is no empty one when it could not make it."""
    returncode, listed = said
    if returncode != 0:
        raise refused("git cannot say what it takes for a repository here")
    return listed


async def _require_known(
    confined: ConfinedGit, listing: tuple[str, ...], said: tuple[int, bytes]
) -> None:
    """Refuse when git *said* that it goes to a repository that was not looked at."""
    new = await asyncio.to_thread(confined.require_known, listing, _listed(said))
    for name, child, commit in new:
        returncode, at = await _ask((), commit_question(child), str(child.top))
        if returncode != 0 or at.strip() != commit:
            raise unknown(name)


async def _to_the_end[T](work: Awaitable[T]) -> T:
    """What *work* comes to, waited for even when the call is given up meanwhile."""
    task = asyncio.ensure_future(work)
    given_up: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            given_up = exc
        except Exception:
            break  # it is raised below
    if given_up is not None:
        raise given_up
    return task.result()


async def _given_time[T](work: Awaitable[T], seconds: float) -> T:
    """What *work* comes to. It gets *seconds* to end by itself when the call is given up."""
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(asyncio.CancelledError):
            await _to_the_end(asyncio.wait({task}, timeout=seconds))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _to_the_end(asyncio.gather(task, return_exceptions=True))
        raise


#: How long a commit waits for another git to be done with the index.
_LOCK_SECONDS = 2.0
#: What ``git commit`` gets to end by itself. Stopped just while it moves the
#: branch it leaves ``HEAD.lock``, and nobody can commit there any more.
_COMMIT_SECONDS = 1.0
#: How often git is asked which commit a repository is at, if it fails to say.
_ASKED = 3
#: The waits between the tries to rename the index, and in all no longer than
#: git's own. On Windows that fails while another program has the index open.
_RENAME_WAITS = (0.001, 0.01, 0.02, 0.04)


class _Index:
    """The index of *repo* while a commit is made, and the copy the commit works in.

    The copy is git's own lock, so no other git changes the index meanwhile, and
    git makes its changes the same way: nobody sees one that is not finished.
    When this process dies the index is as it was and the lock stays, as after a
    git that dies. If the commit was made by then the lock holds its index.
    """

    def __init__(self, repo: Repository) -> None:
        self._repo = repo
        self._path = repo.git_dir / "index"
        self.copy = repo.git_dir / "index.lock"
        self._held = False

    async def take(self) -> None:
        clock = asyncio.get_running_loop().time
        until = clock() + _LOCK_SECONDS
        while not self._held:
            try:
                os.close(os.open(self.copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self._held = True
            except FileExistsError:
                if clock() > until:
                    raise SafeToolError(
                        "git_commit blocked: another git is using the index of this repository."
                        " Try again in a moment. If no git is running there, one was stopped and"
                        " left index.lock behind in the git directory: the owner can delete it."
                    ) from None
                await asyncio.sleep(0.05)
            except OSError as exc:
                raise refused("the index of the repository cannot be locked") from exc

    async def fill(self) -> None:
        if self._path.is_symlink():
            raise refused("the index of the repository is a link")
        if self._path.exists():
            await _to_the_end(asyncio.to_thread(self._fill))
        else:
            # An empty file is no index to git, but a broken one.
            env = replace(self._repo, index=self.copy).env
            empty = (*top_options(self._repo), "read-tree", "--empty")
            await _read(*empty, cwd=self._repo.top, env=env)

    def _fill(self) -> None:
        shutil.copyfile(self._path, self.copy)
        # With its time, by which git knows what can have changed since.
        shutil.copystat(self._path, self.copy)

    def put(self, made: str = "The commit is made, but") -> None:
        """The copy is the index from now on."""
        self._held = False
        with contextlib.suppress(OSError):
            os.unlink(f"{self.copy}.lock")  # git's own, for the copy, if it was stopped
        for wait in (*_RENAME_WAITS, None):
            try:
                os.replace(self.copy, self._path)
                return
            except OSError as exc:
                if wait is None:
                    raise SafeToolError(
                        f"{made} the index could not be written. index.lock in"
                        " the git directory is the new one: rename it to index."
                    ) from exc
                time.sleep(wait)

    def drop(self) -> None:
        """Leave the index as it is. Nothing to do after :meth:`put`."""
        if self._held:
            self._held = False
            for left in (f"{self.copy}.lock", self.copy):
                with contextlib.suppress(OSError):
                    os.unlink(left)


async def _commit_confined(message: str, files: list[str] | None, cwd: str | None) -> str:
    """Stage *files* (``None``: everything) and commit, for a confined turn.

    All of it in a copy of the index, the look at the repository included, so
    that what is checked is what is recorded.
    """
    found = await _find(cwd)
    index = _Index(found.repository)
    await index.take()
    try:
        await index.fill()
        async with _confined(found, writes=True, index=index.copy) as confined:
            repo = confined.repository
            left_out = await _stage_confined(confined, files, cwd)
            # A commit takes the trees an index says it was made of, whatever its entries are.
            as_tree = (*confined.top_options, "write-tree")
            returncode, tree = await _exec_git(
                as_tree, str(repo.top), writes=True, confined=True, listing=True, env=repo.env
            )
            if returncode == 0:  # else the commit fails too, and says why
                await _require_small(confined, tree)

            async def last_commit() -> bytes | None:
                """The commit this is at, empty if there is none; ``None`` if git cannot say."""
                for _ in range(_ASKED):
                    with contextlib.suppress(OSError):  # there was no room to start it
                        returncode, at = await _ask((), commit_question(repo), str(repo.top))
                        # With 1 there is none, which cannot be so after there was one.
                        if returncode == 0 or (returncode == 1 and not before):
                            return at
                return None

            async def keep() -> bool | None:
                """Whether the commit was made, if git can say, and its index put into place.

                An older index would undo the commit. So it is also put there when git
                cannot say: without a commit it has the changes staged, and nothing is lost.
                """
                at = await last_commit()
                made = None if at is None else at != before
                if made is None:
                    index.put("Git cannot say whether the commit is made, and")
                elif made:
                    index.put()
                return made

            before: bytes | None = b""
            before = await last_commit()
            if before is None:
                raise refused("git cannot say which commit this repository is at")
            try:
                commit = _run_git("commit", "-m", message, cwd=cwd)
                answer = await _given_time(commit, _COMMIT_SECONDS)
            except BaseException as exc:
                made = await _to_the_end(keep())
                if made is not False and isinstance(exc, Exception):
                    what = "the commit is made, but git failed after that. Do not make it again."
                    if made is None:
                        what = (
                            "git failed, and cannot say whether the commit was made. Look at the"
                            " log first: if it is not there, its changes are staged."
                        )
                    if isinstance(exc, SafeToolError):
                        what += f" {exc}".removesuffix(_IF_OUT_OF_MEMORY)
                    raise SafeToolError(f"git_commit: {what}") from exc
                if isinstance(exc, SafeToolError):
                    raise SafeToolError(f"git_commit: no commit was made. {exc}") from exc
                if left_out and isinstance(exc, RuntimeError):
                    staged = ("diff", "--cached", "--quiet")
                    said = await _ask(confined.top_options, staged, str(repo.top), repo.env)
                    if said[0] == 0:
                        raise SafeToolError(
                            "git_commit: protected files were left out, and without them there"
                            " is nothing to commit."
                        ) from exc
                raise
            index.put()
            return _with_notes(answer, (HIDDEN,) if left_out else ())
    finally:
        index.drop()


async def _stage_confined(confined: ConfinedGit, files: list[str] | None, cwd: str | None) -> bool:
    """:func:`_stage` without what no tool reads, and whether there was any of it.

    What is staged is looked at afterwards: other repositories, and a protected
    file that was not there yet when git was asked for the changes.
    """
    top, env = str(confined.repository.top), confined.repository.env
    left_out: set[str] = set()
    if files != []:
        changes = (*(listing_for("status", ()) or ()), "--", *(files or ()))
        said = await _ask(confined.options, changes, cwd, env)
        left_out = await _protected_in(confined, changes, said, on_disk=True)
        await _stage(files, cwd, leaving_out(left_out, ("--",) if files else ()))
    before, after = await both(
        _ask(confined.top_options, INDEX_LISTING, top),
        _ask(confined.top_options, INDEX_LISTING, top, env),
    )
    await _require_known(confined, INDEX_LISTING, after)
    was, now = _listed(before), _listed(after)
    new = await asyncio.to_thread(lambda: set(now.split(b"\0")) - set(was.split(b"\0")))
    if await _protected_in(confined, INDEX_LISTING, (0, b"\0".join(new))):
        raise refused("a protected file would be in it (if it was made just now, try again)")
    return bool(left_out)


async def _stage(files: list[str] | None, cwd: str | None, more: Sequence[str] = ()) -> None:
    # ``files`` omitted (None) means "stage everything"; an explicitly empty
    # list means "stage nothing" and commit what the caller already staged.
    # Collapsing the two with ``if files:`` swept untracked files the caller
    # never named into the commit.
    if files is None:
        await _run_git("add", "-A", *more, cwd=cwd)
    elif files:
        await _run_git("add", "--", *files, *more, cwd=cwd)


#: What is read of a listing. It goes to nobody, so the limit that keeps an
#: answer short does not apply.
_LISTING_BYTES = 256 * 1024 * 1024
_TOO_LARGE = "the settings, the index or a commit of this repository are too large to be read"
#: What the kernel is given to end what ran in a sandbox that was stopped.
_SANDBOX_ENDS_SECONDS = 0.1


#: What one git of a confined turn, or a program it starts, may take of memory in KB.
#: git asks for 0.2 GB in an ordinary repository, however large, and for some
#: five times the size of a text file to compare it.
_MEMORY_KB = 2 * 1024 * 1024
_STACK_KB = 8 * 1024


def _with_limit(argv: tuple[str, ...]) -> tuple[str, ...]:
    """*argv* with a limit on its memory, on Linux. Other systems have none that is set this way.

    What a repository holds can be far larger in memory than on disk, and not
    all of that can be counted before git runs. The limit is on data, not on the
    address space, which the packs git maps would use up. git starts up to 20
    threads, and the stack of each counts with all it may grow to, so that is
    set to what is usual. Where the system allows less than one of the two, that
    stays.
    """
    if sys.platform != "linux":
        return argv
    limits = f"ulimit -d {_MEMORY_KB} 2>/dev/null; ulimit -S -s {_STACK_KB} 2>/dev/null"
    return ("sh", "-c", f'{limits}; exec "$@"', "sh", *argv)


async def _exec_git(
    args: tuple[str, ...],
    cwd: str | None,
    *,
    writes: bool = False,
    confined: bool = False,
    listing: bool = False,
    env: Mapping[str, str] | None = None,
    most: int | None = None,
    keep: bool = True,
) -> tuple[int, bytes]:
    """Run git, in the sandbox when there is one: its exit code and its output.

    *listing* is for what the gateway reads itself: without git's messages,
    whole, and byte for byte, and refused when it is longer than *most*. Without
    *keep* no more than its zero bytes are kept, where it comes in pieces. *env*
    is added for a confined turn. Its git has ended when this does, with what that
    started in its process group; a filter of the owner's can leave a program
    behind in a session of its own.
    """
    added = {**CONFINED_ENV, **(env or {})} if confined else {}
    most = most or _LISTING_BYTES
    runtime = get_runtime()
    if runtime is not None and runtime.effective.sandbox_enabled:
        # The configured workspace is the mount; the repository directory is
        # only where git starts inside it. Mounting ``cwd`` itself let a
        # model-chosen workdir ('/', $HOME) become the writable /workspace.
        workspace = sandbox_workspace_root(runtime)
        action_kind = "git.write" if writes else "git.read"
        level = (
            select_level(action_kind)
            if runtime.effective.grading_enabled
            else runtime.effective.default_level
        )
        policy = build_policy(
            level,
            action_kind,
            workspace,
            runtime.settings,
            trusted=True,
        )
        try:
            run_cwd = confine_sandbox_cwd(Path(cwd) if cwd else workspace, policy)
        except SandboxWorkdirError as exc:
            raise RuntimeError(str(exc)) from exc
        request = build_request_for_git(args, run_cwd, action_kind, policy)
        if added and os.name == "posix":
            # The sandbox passes on only the variables it knows.
            variables = [f"{name}={value}" for name, value in added.items()]
            request = replace(request, argv=_with_limit(("env", *variables, *request.argv)))
        if listing:
            request = replace(request, output_cap=most)
        try:
            result = await run_under_backend(request, runtime=runtime)
        except asyncio.CancelledError:
            if confined:
                await _to_the_end(asyncio.sleep(_SANDBOX_ENDS_SECONDS))
            raise
        if confined and result.timed_out:
            await _to_the_end(asyncio.sleep(_SANDBOX_ENDS_SECONDS))
        if not listing:
            return result.returncode, (result.stdout + result.stderr).encode("utf-8", "replace")
        if result.stdout_bytes is None:
            raise refused("this sandbox does not pass on what git prints as it is")
        if result.truncated_stdout:
            raise refused(_TOO_LARGE)
        return result.returncode, result.stdout_bytes
    argv = ("git", *args)
    proc = await asyncio.create_subprocess_exec(
        *(_with_limit(argv) if confined else argv),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL if listing else asyncio.subprocess.STDOUT,
        cwd=cwd,
        env={**os.environ, **added} if confined else None,
        start_new_session=confined and os.name == "posix",
    )
    listed, size = bytearray(), 0
    try:
        while listing and proc.stdout and (chunk := await proc.stdout.read(1024 * 1024)):
            listed += chunk if keep else bytes(chunk.count(0))
            size += len(chunk)
            if size > most:
                raise refused(_TOO_LARGE)
        stdout, _ = await proc.communicate()
        return proc.returncode or 0, bytes(listed) + stdout
    finally:
        # Somebody else's repository can keep git busy when nobody waits any more.
        if confined and proc.returncode is None:
            await _to_the_end(_stop(proc))


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """End a git that leads a process group of its own, and wait until it has."""
    if os.name == "posix":
        await terminate_process_group(proc, grace=1.0)
    else:
        # The git.exe on the PATH only starts the real one, which goes on without it.
        from agentos.tools.builtin.shell import _terminate_exec_process_tree

        await _terminate_exec_process_tree(proc)


def build_request_for_git(args: tuple[str, ...], cwd: Path, action_kind: str, policy):
    from agentos.sandbox.integration import build_request

    return build_request(
        action_kind=action_kind,
        argv=("git", *args),
        cwd=cwd,
        policy=policy,
        env={},
    )


@tool(
    name="git_status",
    concurrency="parallel",
    read_only=True,
    description="Show the working tree status.",
    params={
        "workdir": {"type": "string", "description": "Git repository directory (default: cwd)."},
    },
    required=[],
)
@sandboxed(
    kind="git.read",
    argv_factory=lambda a: ("git", "status", "--short", "--branch"),
    record_payload=False,
)
async def git_status(workdir: str | None = None) -> str:
    cwd = _effective_workdir(workdir, "git_status")
    async with _repository(cwd) as confined:
        notes = confined.notes if confined else ()
        return _with_notes(await _run_git("status", "--short", "--branch", cwd=cwd), notes)


async def _diff_revision(cwd: str | None) -> str | None:
    """``"HEAD"`` when the repository has a commit to diff against, else ``None``.

    ``git diff HEAD`` is the spelling that reports staged and unstaged work in
    one pass, but it exits 128 with ``ambiguous argument 'HEAD'`` before the
    first commit lands. There the caller diffs against the empty tree instead
    (see ``_empty_tree``); ``git_log`` relies on the ``None`` to report "no
    commits yet" (#2737).
    """
    try:
        await _run_git("rev-parse", "--verify", "--quiet", "HEAD", cwd=cwd)
    except RuntimeError:
        return None
    return "HEAD"


# The empty tree's id depends on the repository's object format, so a SHA-1 id
# hard-coded into a SHA-256 repository is an ``ambiguous argument`` (#3072).
_EMPTY_TREES = {
    "sha1": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256": "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}


async def _empty_tree(cwd: str | None) -> str | None:
    """The empty tree's id for this repository's object format, else ``None``.

    Diffing against it before the first commit reports staged and unstaged work
    together, as ``git diff HEAD`` does once a commit exists. ``_run_git`` has
    no stdin, so the id is picked by ``--show-object-format`` rather than asked
    of ``git hash-object --stdin`` the way the bundled ``git-diff`` skill does.
    ``None`` (an old git, an unknown format) keeps the ``--cached`` fallback.
    """
    try:
        object_format = await _run_git("rev-parse", "--show-object-format", cwd=cwd)
    except RuntimeError:
        return None
    return _EMPTY_TREES.get(object_format.strip())


# A revision the model names is passed to git as one argument. It must not be
# readable as an option (a leading "-"), and nothing outside the characters
# git's own revision syntax uses is needed to name a branch, tag or commit.
_REVISION_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./@^~{}-]*")


def _validate_revision(revision: str) -> None:
    if not _REVISION_RE.fullmatch(revision) or ".." in revision:
        raise SafeToolError(
            f"Invalid base {revision!r}: name one branch, tag or commit (e.g. 'main',"
            " 'origin/main', 'v1.2.0', 'HEAD~3')."
        )


def _git_diff_argv(a: dict[str, Any]) -> tuple[str, ...]:
    # Mirrors the ``git_diff`` body (#614). ``HEAD`` is spelled unconditionally
    # here because the fingerprint is derived before the repository is
    # inspected; the body swaps it out in a repository without a first commit,
    # which is the one case this argv describes more precisely than it runs.
    argv = ["git", "diff"]
    if a.get("stat"):
        argv.append("--stat")
    if a.get("staged"):
        argv.append("--cached")
    base = a.get("base")
    if base:
        argv += ["--merge-base", str(base)]
    else:
        argv.append("HEAD")
    path = a.get("path")
    if path:
        argv += ["--", str(path)]
    return tuple(argv)


@tool(
    name="git_diff",
    concurrency="parallel",
    read_only=True,
    description=(
        "Show a git diff. By default: uncommitted changes against HEAD (staged + "
        "unstaged). With base (a branch, tag or commit, e.g. 'main' or 'origin/main'): "
        "everything the current branch changed since it forked from base, committed and "
        "uncommitted -- the change set to read when reviewing a branch or pull request. "
        "For a large change, call with stat=true first to see which files changed, then "
        "diff them one path at a time."
    ),
    params={
        "path": {"type": "string", "description": "Limit diff to this path."},
        "staged": {
            "type": "boolean",
            "description": "Show only staged changes (omit for staged + unstaged).",
        },
        "base": {
            "type": "string",
            "description": (
                "Branch, tag or commit to compare against, from the point the current "
                "branch forked from it (its merge base with HEAD)."
            ),
        },
        "stat": {
            "type": "boolean",
            "description": "Return the per-file summary of changed lines instead of the diff.",
        },
        "workdir": {"type": "string", "description": "Git repository directory (default: cwd)."},
    },
    required=[],
)
@sandboxed(
    kind="git.read",
    argv_factory=_git_diff_argv,
    record_payload=False,
)
async def git_diff(
    path: str | None = None,
    staged: bool = False,
    workdir: str | None = None,
    base: str | None = None,
    stat: bool = False,
) -> str:
    cwd = _effective_workdir(workdir, "git_diff")
    if path:
        path = _pathspec("git_diff", path, cwd)
    async with _repository(cwd) as confined:
        notes = confined.notes if confined else ()
        return _with_notes(await _diff(path, staged, base, stat, cwd), notes)


async def _require_small_fork(base: str, cwd: str | None) -> None:
    """Refuse in a confined turn when the commit *base* and ``HEAD`` have in common is too much.

    ``HEAD`` was looked at already. Where git finds no such commit the diff does not
    run: it takes some names for a commit that ``merge-base`` does not.
    """
    confined = _prepared.get()
    if confined is not None:
        returncode, fork = await _ask(confined.options, ("merge-base", base, "HEAD"), cwd)
        if returncode != 0:
            raise SafeToolError(
                f"git_diff: {base!r} is no commit here, or has none in common with HEAD."
            )
        await _require_small(confined, fork)


async def _require_small(confined: ConfinedGit, tree: bytes) -> None:
    commit, top = tree.decode().strip(), confined.repository.top
    await list_tree(confined.top_options, top, commit, _read, keep=False)


async def _diff(
    path: str | None, staged: bool, base: str | None, stat: bool, cwd: str | None
) -> str:
    if base:
        # ``--merge-base`` diffs against the commit the branch forked from, so
        # work that landed on *base* afterwards does not show up as this
        # branch's deletions the way a plain ``git diff <base>`` reports it.
        _validate_revision(base)
        await _require_small_fork(base, cwd)
        args = ["diff"]
        if stat:
            args.append("--stat")
        if staged:
            args.append("--cached")
        args += ["--merge-base", base]
        if path:
            args += ["--", path]
        return await _run_git(*args, cwd=cwd)
    # Bare ``git diff`` compares the working tree against the *index*, so every
    # staged hunk — and every staged new file — is invisible in the output the
    # description promises. On a tree the caller has just ``git add -A``-ed
    # that is the whole change set, returned as an empty string with no error,
    # which reads as "nothing to review" rather than as a wrong question (#1963).
    # ``HEAD`` is the revision that reports both halves, and is the spelling the
    # bundled ``git-diff`` skill already uses.
    revision = await _diff_revision(cwd)
    if revision is None and not staged:
        # Bare ``--cached`` would drop every edit made after staging (#3072);
        # ``staged=True`` keeps it, since it already compares the index
        # against the empty tree before the first commit.
        revision = await _empty_tree(cwd)
    args = ["diff"]
    if stat:
        args.append("--stat")
    if staged or revision is None:
        args.append("--cached")
    if revision is not None:
        args.append(revision)
    if path:
        args += ["--", path]
    return await _run_git(*args, cwd=cwd)


@tool(
    name="git_commit",
    description="Stage specified files (or all changes) and create a commit.",
    params={
        "message": {"type": "string", "description": "Commit message."},
        "files": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Files to stage. If omitted, stages all changes (git add -A). "
                "Pass an empty array to stage nothing and commit only what is "
                "already staged."
            ),
        },
        "workdir": {"type": "string", "description": "Git repository directory (default: cwd)."},
        "approval_id": {
            "type": "string",
            "description": "If the commit asked: the approved id, to retry.",
        },
    },
    required=["message"],
    exposed_by_default=False,
)
@sandboxed(
    kind="git.write",
    argv_factory=lambda a: (
        "git",
        "commit",
        str(a.get("message", "")),
        str(len(a.get("files") or [])),
    ),
    record_payload=False,
)
async def git_commit(
    message: str,
    files: list[str] | None = None,
    workdir: str | None = None,
    approval_id: str | None = None,
) -> str:
    cwd = _effective_workdir(workdir, "git_commit")
    if files:
        files = [_pathspec("git_commit", file_path, cwd) for file_path in files]
    async with _repository(cwd, writes=True):
        pass  # what is refused is refused before the question below
    # It writes the repository and runs its hooks: decided like a command.
    from agentos.tools.builtin.shell import command_permission

    # What it commits is part of what is approved: the files, by name.
    if files is None:
        staged = " (all changes)"
    elif files:
        staged = " -- " + " ".join(shlex.quote(str(path)) for path in files)
    else:
        staged = " (staged changes)"
    shown = f"git commit -m {message!r}{staged}"
    refusal = await command_permission("git_commit", shown, workdir=cwd, approval_id=approval_id)
    if refusal is not None:
        return json.dumps(refusal)
    if filesystem._strict_read_roots():
        # Looked at again: an answer to the question above may have taken minutes.
        return await _commit_confined(message, files, cwd)
    await _stage(files, cwd)
    return await _run_git("commit", "-m", message, cwd=cwd)


@tool(
    name="git_log",
    concurrency="parallel",
    read_only=True,
    description="Show recent git commit log.",
    params={
        "count": {"type": "integer", "description": "Number of commits to show (default 10)."},
        "workdir": {"type": "string", "description": "Git repository directory (default: cwd)."},
    },
    required=[],
)
@sandboxed(
    kind="git.read",
    argv_factory=lambda a: ("git", "log", str(a.get("count", 10))),
    record_payload=False,
)
async def git_log(count: int = 10, workdir: str | None = None) -> str:
    cwd = _effective_workdir(workdir, "git_log")
    async with _repository(cwd, tree=False):
        if await _diff_revision(cwd) is None:
            await _run_git("rev-parse", "--git-dir", cwd=cwd)
            return "No commits yet in repository."
        return await _run_git(
            "log",
            f"--max-count={count}",
            "--oneline",
            "--decorate",
            cwd=cwd,
        )
