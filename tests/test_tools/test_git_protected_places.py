"""Git and the protected places a workspace can have in it.

A workspace that is the home folder holds credentials and what AgentOS keeps for
itself. No tool reads them for a confined turn, so git does not either: not as a
repository, and not as files of the one around them.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import threading
import time
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import pytest

from agentos.sandbox import sensitive_paths
from agentos.sandbox.sensitive_paths import ProtectedPlaces, floor_only, sensitive_path_marker
from agentos.tools import confined_git
from agentos.tools.builtin import filesystem
from agentos.tools.builtin import git as git_tools
from agentos.tools.confined_git import HIDDEN
from agentos.tools.types import ToolContext, WorkspaceAccessError, current_tool_context
from agentos.work import repository
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import TOOLS, _caller, _git, _repo

_host, ws = shared._host, shared.ws


@pytest.fixture
def state(ws: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """AgentOS's own folder, in the workspace."""
    folder = ws / ".agentos"
    folder.mkdir()
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(folder))
    return folder


def _own_repository(state: Path, source: Path) -> Path:
    """One as the gateway keeps it for a change it was asked for."""
    site = state / "state" / "work" / "repos" / "acme" / "site.git"
    site.mkdir(parents=True)
    _git(site, "init", "-q", "--bare")
    _git(source, "push", "-q", str(site), f"HEAD:{repository._BASE_REF}")
    (site / "HEAD").write_text(repository._HEAD, encoding="utf-8")
    (site / "config").write_text(repository._CONFIG, encoding="utf-8")
    return site


@pytest.mark.parametrize("form", ["a .git file", "commondir", "borrowed objects", "a link"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_gateways_own_repositories_are_not_used(
    ws: Path, state: Path, tool: str, form: str
) -> None:
    site = _own_repository(state, _repo(ws.parent / "source", "OWN-HISTORY", "OWN-TEXT"))
    base = _git(site, "rev-parse", repository._BASE_REF)
    folder = ws / "job"
    if form == "a .git file":
        folder.mkdir()
        (folder / ".git").write_text(f"gitdir: {site.as_posix()}\n", encoding="utf-8")
    elif form == "commondir":
        (folder / ".git").mkdir(parents=True)
        (folder / ".git" / "HEAD").write_text(f"ref: {repository._BASE_REF}\n", encoding="utf-8")
        (folder / ".git" / "commondir").write_text(f"{site.as_posix()}\n", encoding="utf-8")
    else:
        _repo(folder)
        if form == "a link":
            # Not the place itself, but the folder it is in.
            os.symlink(state, folder / ".git" / "refs" / "x", target_is_directory=True)
        else:
            borrowed = folder / ".git" / "objects" / "info" / "alternates"
            store = (site / "objects").as_posix()
            borrowed.write_text(f"{store}\n", encoding="utf-8", newline="\n")
    (folder / "b.txt").write_text("two\n", encoding="utf-8")

    result = await _caller(ws, confined=True)(tool, workdir="job")
    assert "git blocked: this leads to a protected place" in result.content
    assert "OWN" not in result.content
    assert _git(site, "rev-parse", repository._BASE_REF) == base

    # It is git that would go there.
    if form != "a link":
        _git(folder, "cat-file", "-e", base)


async def test_protected_files_are_left_out_of_the_repository_around_them(
    ws: Path, state: Path
) -> None:
    """Whoever made it, and whatever its index says."""
    vault, copy = state / "wallets" / "w.json", state / "config.toml.backup.1"
    protected = (vault, state / "config.toml", copy)
    vault.parent.mkdir()
    for path in (*protected, state / "note.txt"):
        path.write_text("one\n", encoding="utf-8")
    repo = _repo(ws)
    call = _caller(ws, confined=True)

    # Not added, wherever the call starts, and not named.
    status = await call("git_status", workdir=".agentos")
    assert "wallets" not in status.content and HIDDEN in status.content
    assert HIDDEN in (await call("git_commit", workdir=".agentos")).content
    assert _git(repo, "ls-files") == ".agentos/note.txt\na.txt"

    # Not shown where the owner has them in the index.
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "all")
    for path in (*protected, state / "note.txt"):
        path.write_text(f"NEW {path.name}\n", encoding="utf-8")
    for arguments in ({}, {"path": ".agentos"}, {"path": f"{ws}/.agentos"}, {"base": "HEAD"}):
        shown = (await call("git_diff", **arguments)).content
        assert "NEW note.txt" in shown and shown.count("NEW") == 1, (arguments, shown)
        assert HIDDEN in shown
    assert (await call("git_status")).content.count(" M ") == 1
    assert not (await call("git_commit")).is_error
    assert _git(repo, "show", "--format=", "--name-only") == ".agentos/note.txt"

    # The owner's own turn sees and commits all of it, as before.
    owner = _caller(ws, confined=False)
    assert "NEW w.json" in (await owner("git_diff")).content
    assert not (await owner("git_commit")).is_error
    assert _git(repo, "status", "--short") == ""


async def test_a_repository_without_protected_files_is_told_nothing(ws: Path) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    for tool in TOOLS:
        assert HIDDEN not in (await _caller(ws, confined=True)(tool, workdir="repo")).content


# ── The same history in another tree ────────────────────────────────────────


def _dotfiles(home: Path, git_dir: str) -> str:
    """The owner's repository for the files in *home*, kept in *git_dir*. The commit it is at."""
    of = ("--git-dir", str(home / git_dir), "--work-tree", str(home))
    (home / ".agentos" / "wallets").mkdir(parents=True, exist_ok=True)
    (home / git_dir).parent.mkdir(exist_ok=True)
    names = (".agentos/config.toml", ".agentos/wallets/w.json", "note.txt")
    # Not with --work-tree, which git would write into the settings.
    _git(home, "init", "-q", "-b", "main", "--bare", git_dir)
    _git(home, *of, "config", "core.bare", "false")
    for text in ("old", "new"):
        for name in names:
            (home / name).write_text(f"{text.upper()} {Path(name).name}\n", encoding="utf-8")
        _git(home, *of, "add", "-f", *names)
        _git(home, *of, "commit", "-qm", text)
    return _git(home, *of, "rev-parse", "HEAD")


def _write(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = folder / ".git" / name if name else folder / ".git"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}\n", encoding="utf-8", newline="\n")


@pytest.mark.parametrize(
    "form",
    [
        "commondir",
        "worktree",
        "the owner's worktree",
        "alternates",
        "a chain of alternates",
        "bare",
        "bare elsewhere",
    ],
)
async def test_protected_files_are_left_out_of_another_tree_of_their_history(
    ws: Path, state: Path, form: str
) -> None:
    """In another folder they have the same names, and what is committed is the same."""
    kept = {"bare": ".cfg", "bare elsewhere": "repos/dotfiles.git"}.get(form, ".git")
    commit = _dotfiles(ws, kept)
    job, main = ws / "job", "ref: refs/heads/main"
    if form == "commondir":
        _write(job, {"HEAD": main, "commondir": "../../.git"})
    elif form == "worktree":
        _write(job, {"": "gitdir: ../.git/worktrees/job"})
        own = {"HEAD": main, "commondir": "../..", "gitdir": f"{(job / '.git').as_posix()}"}
        _write(ws, {f"worktrees/job/{name}": text for name, text in own.items()})
    elif form == "the owner's worktree":
        _git(ws, "worktree", "add", "-q", "-b", "topic", "job")
    elif "alternates" in form:
        borrowed = "objects/info/alternates"
        if form == "a chain of alternates":
            _write(ws / "b", {borrowed: "../../../c/.git/objects"})
            _write(ws / "c", {borrowed: "../../../.git/objects"})
        lender = "" if form == "alternates" else "b/"
        _write(job, {"HEAD": commit, "refs/k": "", borrowed: f"../../../{lender}.git/objects"})
    else:
        _write(job, {"": f"gitdir: ../{kept}"})
    call = _caller(ws, confined=True)

    shown = (await call("git_diff", workdir="job", base="HEAD~1")).content
    assert "OLD note.txt" in shown and shown.count("OLD") == 1, shown
    assert HIDDEN in shown
    for arguments in ({}, {"staged": True}, {"stat": True}):
        shown = (await call("git_diff", workdir="job", **arguments)).content
        assert "config.toml" not in shown and "wallets" not in shown, (arguments, shown)
    status = (await call("git_status", workdir="job")).content
    assert "config.toml" not in status and "wallets" not in status
    # It is all of the history, but for the one who may see it.
    assert _git(job, "diff", "HEAD~1", "--cached").count("OLD") == 3


async def test_a_common_folder_that_names_another_one(ws: Path, state: Path) -> None:
    """git does not go on from there, so nothing of that history is shown."""
    _dotfiles(ws, ".git")
    main = "ref: refs/heads/main"
    _write(ws / "b", {"HEAD": main, "commondir": "../../.git", "refs/k": "", "objects/k": ""})
    _write(ws / "job", {"HEAD": main, "commondir": "../../b/.git"})
    call = _caller(ws, confined=True)
    for arguments in ({}, {"base": "HEAD~1"}, {"staged": True}):
        shown = (await call("git_diff", workdir="job", **arguments)).content
        assert "OLD" not in shown and "NEW" not in shown, (arguments, shown)


@pytest.mark.parametrize("via", ["commondir", "alternates"])
@pytest.mark.parametrize(
    "written", ["config", "in quotes", "config.worktree", "after its section", "included"]
)
async def test_the_folder_that_settings_name_is_a_tree_as_well(
    ws: Path, state: Path, written: str, via: str
) -> None:
    """A known way to keep dotfiles: the repository in a folder, its files in the home folder."""
    if (written, via) == ("included", "alternates"):
        pytest.skip("not followed: only what the turn's own repository includes is")
    commit = _dotfiles(ws, "dots/.git")
    settings = ws / "dots" / ".git" / "config"
    text = {
        "config": "[core]\n\tworktree = ../..\n",
        "in quotes": '[core]\n\tworkTree = "../.." ; where they are\n',
        "after its section": "[core] worktree=../..\n",
        "included": "[include]\n\tpath = ../../mine\n",
        "config.worktree": "[extensions]\n\tworktreeConfig = true\n",
    }[written]
    with settings.open("a", encoding="utf-8") as file:
        file.write(text)
    other = {"included": "mine", "config.worktree": "dots/.git/config.worktree"}.get(written)
    if other is not None:
        (ws / other).write_text("[core]\n\tworktree = ../..\n", encoding="utf-8")
    job = ws / "a" / "job"  # not as deep as the other one, so the same path leads elsewhere
    if via == "commondir":
        _write(job, {"HEAD": "ref: refs/heads/main", "commondir": "../../../dots/.git"})
    else:
        borrowed = {"objects/info/alternates": "../../../../dots/.git/objects"}
        _write(job, {"HEAD": commit, "refs/k": "", **borrowed})

    shown = (await _caller(ws, confined=True)("git_diff", workdir="a/job", base="HEAD~1")).content
    assert "OLD note.txt" in shown and shown.count("OLD") == 1, shown


async def test_the_settings_of_a_lender_are_only_read(
    ws: Path, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git is not asked about them, so nothing they name is run or opened."""
    commit = _dotfiles(ws, "dots/.git")
    outside = ws.parent / "outside"
    outside.write_text("[no settings\n", encoding="utf-8")
    with (ws / "dots" / ".git" / "config").open("a", encoding="utf-8") as file:
        file.write(f"[include]\n\tpath = {outside.as_posix()}\n[core]\n\tworktree = ../..\n")
    borrowed = {"objects/info/alternates": "../../../dots/.git/objects"}
    _write(ws / "job", {"HEAD": commit, "refs/k": "", **borrowed})
    asked: list[str] = []
    real = git_tools._exec_git

    async def noted(args: tuple[str, ...], *more: object, **how: object) -> object:
        asked.extend(args)
        return await real(args, *more, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(git_tools, "_exec_git", noted)
    shown = await _caller(ws, confined=True)("git_diff", workdir="job")
    assert not shown.is_error and "note.txt" in shown.content and "wallets" not in shown.content
    assert asked and not any("dots" in arg for arg in asked)


@pytest.mark.parametrize("written", ["in the file", "behind a link", "further down"])
async def test_what_is_not_read_of_the_settings_of_a_lender(
    ws: Path, state: Path, written: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal says what is in them, so nothing outside may lead to one."""
    commit = _dotfiles(ws, "dots/.git")
    settings = ws / "dots" / ".git" / "config"
    if written == "behind a link":
        settings.unlink()
        settings.symlink_to(ws.parent / "outside")
    elif written == "further down":
        monkeypatch.setattr(confined_git, "_MAX_SETTINGS_BYTES", settings.stat().st_size)
    with settings.open("a", encoding="utf-8") as file:
        file.write(f"[core]\n\tworktree = {(state / 'wallets').as_posix()}\n")
    borrowed = {"objects/info/alternates": "../../../dots/.git/objects"}
    _write(ws / "job", {"HEAD": commit, "refs/k": "", **borrowed})
    shown = (await _caller(ws, confined=True)("git_diff", workdir="job")).content
    assert ("leads to a protected place" in shown) == (written == "in the file")
    assert ("note.txt" in shown) == (written != "in the file")


async def test_settings_count_by_their_size(
    ws: Path, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 900)
    call = _caller(ws, confined=True)
    assert not (await call("git_status", workdir="repo")).is_error
    with (repo / ".git" / "config").open("a", encoding="utf-8") as file:
        file.write("# more\n" * 9_000)
    assert "has more than 900 files" in (await call("git_status", workdir="repo")).content


async def test_a_repository_that_names_another_folder_for_its_files(ws: Path, state: Path) -> None:
    """git is told of the folder it was found in, where all of them are missing."""
    before = _dotfiles(ws, "dots/.git")
    settings = str(ws / "dots" / ".git" / "config")
    _git(ws, "config", "--file", settings, "core.worktree", "../..")
    call = _caller(ws, confined=True)
    shown = (await call("git_diff", workdir="dots")).content
    assert "NEW note.txt" in shown and shown.count("NEW") == 1 and HIDDEN in shown
    for files in (None, ["note.txt"], []):  # a commit would record that
        refused = await call("git_commit", workdir="dots", files=files)
        assert "name another folder for its files" in refused.content
    assert _git(ws, "--git-dir=dots/.git", "rev-parse", "HEAD") == before
    # Where it is this folder, as git writes it for a submodule, all is well.
    _git(ws, "config", "--file", settings, "core.worktree", "..")
    assert not (await call("git_commit", workdir="dots")).is_error


@pytest.mark.parametrize("there", ["checked out", "put away"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_submodule_that_is_a_protected_place(
    ws: Path, state: Path, tool: str, there: str
) -> None:
    """Such as a private repository for keys. Its names are ordinary from anywhere else."""
    source = _repo(ws.parent / "keys", "KEYS-HISTORY", "KEYS-TEXT")
    repo = _repo(ws)
    add = ("submodule", "add", "-q", str(source), ".agentos/wallets")
    _git(repo, "-c", "protocol.file.allow=always", *add)
    _git(repo, "commit", "-qm", "submodule")
    if there == "put away":  # git forgets the folder then, but not the history
        _git(repo, "submodule", "deinit", "-q", "-f", ".agentos/wallets")
    kept = ws / ".git" / "modules" / ".agentos" / "wallets"
    assert bool(_git(kept, "config", "--get", "--default", "", "core.worktree")) == (
        there == "checked out"
    )
    main = {"HEAD": "ref: refs/heads/main", "commondir": "../../.git/modules/.agentos/wallets"}
    _write(ws / "job", main)
    result = await _caller(ws, confined=True)(tool, workdir="job")
    assert "git blocked: this leads to a protected place" in result.content


async def test_a_submodule_is_seen_from_its_own_folder(ws: Path, state: Path) -> None:
    """Not from each folder around the project, where its names could be protected ones."""
    source = _repo(ws.parent / "source")
    (ws / "proj").mkdir()
    proj = _repo(ws / "proj")
    _git(proj, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _write_all(proj / "sub", (".agentos/config.toml",), "NEW")
    assert _reads(ws, proj / "sub" / ".agentos" / "config.toml")
    status = await _caller(ws, confined=True)("git_status", workdir="proj/sub")
    assert status.content.splitlines()[1:] == ["?? .agentos/"]


def _spelled(folders: Iterable[Path]) -> set[str]:
    """As the places are compared: on a Mac, which ignores case, in lower case."""
    return {sensitive_paths._place(folder) for folder in folders}


def test_where_the_files_of_a_git_directory_can_be(ws: Path, state: Path) -> None:
    look = confined_git._Look((ws,), ProtectedPlaces.of((ws,), workspace=ws))
    kept = {
        ".git": {"."},
        "a/.git": {"a"},
        "a/.git/modules/b": {"a/b"},
        "a/.git/modules/b/c": {"a/b/c"},
        "a/.git/modules/b/modules/c": {"a/b/c"},
        "a/.git/modules/b/.git": {"a/.git/modules/b"},
    }
    for name, trees in kept.items():
        assert look._trees_of(ws / name) == {ws / tree for tree in trees}, name
    # Of the folders around a bare one those with a protected place in them.
    around = look._trees_of(ws / "deep" / "down" / "x.git")
    assert _spelled({ws}) <= _spelled(around)
    assert not _spelled({ws / "deep"}) & _spelled(around)


async def _confine(repo: Path, ws: Path) -> confined_git.ConfinedGit:
    async def git(*args: str, cwd: Path, **_: object) -> bytes:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    found = await confined_git.find(repo, (ws,), ProtectedPlaces.of((ws,), workspace=ws))
    return await confined_git.confine(found, writes=False, git=git)


@pytest.mark.parametrize("line", ["../{}/.git/o", "../{}/.env/.git/o", "../{}/bare/o"])
async def test_few_folders_count_however_many_are_borrowed_from(
    ws: Path, state: Path, line: str
) -> None:
    """Each name is compared with each of them."""
    (state / "wallets").mkdir()
    repo = _repo(ws / "job")
    lines = "\n".join(line.format(n) for n in range(2000))
    borrowed = repo / ".git" / "objects" / "info" / "alternates"
    borrowed.write_text(lines, encoding="utf-8", newline="\n")
    trees = (await _confine(repo, ws)).trees
    assert repo in trees
    assert _spelled(trees) <= _spelled({repo, ws, *ws.parents})


@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_the_event_loop_does_not_compare_names(
    ws: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    threads: list[int] = []
    real = ProtectedPlaces.among

    def noted(places: ProtectedPlaces, *args: Any) -> set[str]:
        threads.append(threading.get_ident())
        return real(places, *args)

    monkeypatch.setattr(ProtectedPlaces, "among", noted)
    assert not (await _caller(ws, confined=True)(tool, workdir="repo")).is_error
    assert threads and threading.get_ident() not in threads


async def test_a_call_that_is_given_up_stops_comparing(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    _write_all(repo, [f"f{n}" for n in range(200)], "NEW")
    compared: list[list[str]] = []
    first = threading.Event()

    def slowly(places: ProtectedPlaces, names: list[str], trees: object) -> set[str]:
        compared.append(names)
        first.set()
        time.sleep(0.01)
        return set()

    monkeypatch.setattr(ProtectedPlaces, "among", slowly)
    assert git_tools._NAMES_AT_ONCE == 5_000
    monkeypatch.setattr(git_tools, "_NAMES_AT_ONCE", 2)
    call = asyncio.create_task(_caller(ws, confined=True)("git_status", workdir="repo"))
    await asyncio.to_thread(first.wait, 20)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    at_the_end = len(compared)
    await asyncio.sleep(0.1)
    assert at_the_end < 20 and len(compared) <= at_the_end + 1
    assert all(len(names) == 2 for names in compared)


async def test_an_ordinary_name_is_not_taken_for_one_of_another_folder(
    ws: Path, state: Path
) -> None:
    """A project has a ``config.toml`` and a ``wallets`` of its own, as ``read_file`` has it."""
    repo = _repo(ws / "repo")
    names = ("config.toml", "config.toml.backup.1", "wallets/w.json", ".agentos/config.toml")
    _write_all(repo, names, "NEW")
    assert all(_reads(ws, repo / name) for name in names)
    assert not (await _caller(ws, confined=True)("git_commit", workdir="repo")).is_error
    assert len(_git(repo, "ls-files").splitlines()) == 5


# ── Names that are protected anywhere ───────────────────────────────────────

NAMES = (
    *(".env", "sub/.env.local", ".npmrc", "keys/id_rsa", "copy/unlock.key", "a [b]*/.netrc"),
    *("img/root/.ssh/config", "spaced/.env "),
)
ORDINARY = (".env.example", "keys/id_rsa.pub", "a [b]*/x", ".env.d/x")


def _reads(ws: Path, path: Path) -> bool:
    """Whether the file tools read *path* for a confined turn."""
    ctx = ToolContext(workspace_dir=str(ws), workspace_strict=True)
    token = current_tool_context.set(ctx)
    try:
        filesystem.confined_read_path("read_file", str(path))
    except (confined_git.SafeToolError, WorkspaceAccessError):
        return False
    finally:
        current_tool_context.reset(token)
    return True


def _write_all(repo: Path, names: Sequence[str], text: str) -> None:
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(f"{text} {name}\n", encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="the names are those of POSIX")
@pytest.mark.parametrize("tracked", [True, False])
async def test_what_read_file_refuses_is_left_out(ws: Path, tracked: bool) -> None:
    repo = _repo(ws / "repo")
    assert not any(_reads(ws, repo / name) for name in NAMES)
    assert all(_reads(ws, repo / name) for name in ORDINARY)
    if tracked:
        _write_all(repo, (*NAMES, *ORDINARY), "OLD")
        _git(repo, "add", "-f", "-A")
        _git(repo, "commit", "-qm", "all")
    _write_all(repo, (*NAMES, *ORDINARY), "NEW")
    call = _caller(ws, confined=True)

    status = (await call("git_status", workdir="repo")).content
    assert HIDDEN in status and ".env.example" in status
    assert not any(name.rpartition("/")[2] in status.split() for name in NAMES), status
    if tracked:
        for arguments in ({}, {"base": "HEAD"}, {"path": "."}):
            shown = (await call("git_diff", workdir="repo", **arguments)).content
            assert all(f"+NEW {name}\n" in shown for name in ORDINARY)
            assert not any(f" {name}\n" in shown for name in NAMES), shown
            assert HIDDEN in shown

    committed = await call("git_commit", workdir="repo", files=["keys"])
    assert HIDDEN in committed.content
    assert _git(repo, "show", "--format=", "--name-only") == "keys/id_rsa.pub"
    committed = await call("git_commit", workdir="repo", files=["a.txt", ".env.example"])
    assert HIDDEN not in committed.content  # nothing of what was asked for
    assert HIDDEN in (await call("git_commit", workdir="repo")).content
    changed = _git(repo, "-c", "core.quotePath=false", "status", "--short", "-uall")
    assert len(changed.splitlines()) == len(NAMES)
    # Now there is nothing else, and it says why.
    refused = await call("git_commit", workdir="repo")
    assert refused.is_error and "without them there is nothing to commit" in refused.content

    # The owner's own turn has it as before.
    owner = _caller(ws, confined=False)
    assert HIDDEN not in (await owner("git_status", workdir="repo")).content
    assert not (await owner("git_commit", workdir="repo")).is_error
    assert _git(repo, "status", "--short") == ""


async def test_what_the_owner_staged_is_committed_and_nothing_said(ws: Path) -> None:
    repo = _repo(ws / "repo")
    call = _caller(ws, confined=True)
    for text, files in (("ONE", None), ("TWO", [])):
        _write_all(repo, (".env", "b.txt"), text)
        _git(repo, "add", ".env", *(["b.txt"] if files == [] else []))
        committed = await call("git_commit", workdir="repo", files=files)
        assert not committed.is_error and HIDDEN not in committed.content
        assert _git(repo, "show", "--format=", "--name-only") == ".env\nb.txt"


async def test_a_commit_that_fails_for_another_reason_does_not_blame_them(ws: Path) -> None:
    repo = _repo(ws / "repo")
    _write_all(repo, (".env", "b.txt"), "NEW")
    failed = await _caller(ws, confined=True)("git_commit", workdir="repo", message="")
    assert failed.is_error and "left out" not in failed.content


async def test_a_name_that_git_does_not_leave_out_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS git composes the letters of its arguments, and an index can have them apart."""
    repo = _repo(ws / "repo")
    # A Mac's git also composes what it adds. The index here has them apart everywhere.
    _git(repo, "config", "core.precomposeunicode", "false")
    apart = unicodedata.normalize("NFD", "Übung")
    _write_all(repo, (f"{apart}/.env", "b.txt"), "OLD")
    _git(repo, "add", "-f", "-A")
    _git(repo, "commit", "-qm", "all")
    _write_all(repo, (f"{apart}/.env", "b.txt"), "NEW")
    real = git_tools._exec_git

    async def composes(args: tuple[str, ...], *more: object, **how: object) -> object:
        args = tuple(unicodedata.normalize("NFC", arg) for arg in args)
        return await real(args, *more, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(git_tools, "_exec_git", composes)
    for tool in ("git_status", "git_diff"):
        refused = await _caller(ws, confined=True)(tool, workdir="repo")
        assert "cannot leave the protected files out of this answer" in refused.content
    refused = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert "a protected file would be in it" in refused.content
    assert _git(repo, "log", "-1", "--format=%s") == "all"


async def test_too_many_to_leave_out_is_refused(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(ws / "repo")
    _write_all(repo, [f"d{n}/.env" for n in range(20)], "NEW")
    monkeypatch.setattr(confined_git, "_MAX_OPTION_BYTES", 400)
    refused = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "too many protected files" in refused.content


async def test_a_name_that_appears_while_git_answers(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer is asked for again until the list beside it has no more of them."""
    repo = _repo(ws / "repo")
    _write_all(repo, (".env", "b.txt"), "NEW")
    real, answers = git_tools._exec_git, []

    async def another_one(args: tuple[str, ...], *more: object, **how: object) -> object:
        if "--short" in args:
            answers.append(args)
            if len(answers) == 2:
                _write_all(repo, (".npmrc",), "NEW")
        return await real(args, *more, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(git_tools, "_exec_git", another_one)
    status = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert status.content == f"## main\n?? b.txt\n{HIDDEN}"
    assert len(answers) == 3


# ── Backups of the config ───────────────────────────────────────────────────


async def test_a_backup_of_the_config_is_one_whether_it_is_there_or_not(
    ws: Path, state: Path
) -> None:
    repo = _repo(ws)
    names = (".agentos/config.toml.backup.1", ".agentos/.config.toml.x1.tmp")
    _write_all(repo, names, "OLD")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "backups")
    for name in names:
        (repo / name).unlink()
    call = _caller(ws, confined=True)
    for arguments in ({}, {"base": "HEAD"}):
        shown = (await call("git_diff", **arguments)).content
        assert shown == HIDDEN, shown
    _git(repo, "commit", "-qam", "gone")
    assert (await call("git_diff", base="HEAD~1")).content == HIDDEN


async def test_a_backup_made_while_the_commit_runs_is_not_recorded(
    ws: Path, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    stage = git_tools._stage

    async def just_then(*args: object) -> None:
        _write_all(repo, (".agentos/config.toml.backup.1",), "NEW")
        await stage(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(git_tools, "_stage", just_then)
    refused = await _caller(ws, confined=True)("git_commit")
    assert "a protected file would be in it (if it was made just now" in refused.content
    assert _git(repo, "log", "--format=%s") == "first"
    monkeypatch.setattr(git_tools, "_stage", stage)
    assert HIDDEN in (await _caller(ws, confined=True)("git_commit")).content
    assert _git(repo, "show", "--format=", "--name-only") == "a.txt"


# ── The list, read once ─────────────────────────────────────────────────────


@pytest.mark.skipif(os.name == "nt", reason="the names are those of POSIX")
@pytest.mark.parametrize("name", ["st[a]te", "st*te", ":(top)state", "st\\ate", "Übung é", "a\nb"])
async def test_a_state_folder_with_an_odd_name(
    ws: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(ws / name))
    repo = _repo(ws)
    # The last one is another folder, which some of these names would match as a pattern.
    names = (*(f"{name}/{file}" for file in ("wallets/w", "config.toml", "note")), "state/wallets")
    for text in ("OLD", "NEW"):
        _write_all(repo, names, text)
        if text == "OLD":
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "all")
    shown = (await _caller(ws, confined=True)("git_diff")).content
    assert "/note\n" in shown and "NEW state/wallets\n" in shown
    assert "wallets/w" not in shown and "config.toml" not in shown


@pytest.mark.parametrize("folds", [True, False])
def test_letter_case_counts_where_the_system_says_so(
    ws: Path, folds: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also of letters that git's own way to ignore case does not know."""
    if os.name == "nt" and not folds:
        pytest.skip("it does not count there")
    monkeypatch.setattr(sensitive_paths, "_CASE_INSENSITIVE_HOST", folds)
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(ws / "Übung"))
    places = ProtectedPlaces.of((ws,), workspace=ws)
    names = ["ÜBUNG/Wallets/w", "übung/CONFIG.toml", "übung/config.toml.BACKUP.1", "x/ID_RSA"]
    found = places.among([*names, "Übung/wallets/w", "Übung/x"], [ws])
    # As git has them, and a folder once for all that is in it.
    every = {"ÜBUNG/Wallets", *names[1:], "Übung/wallets"}
    assert found == (every if folds else {"Übung/wallets"})


def _paths(ws: Path, state: Path) -> list[Path]:
    home = Path.home()
    return [
        *(ws, ws / "repo", ws / "repo" / ".git", state, state / "state" / "work"),
        *(state / "wallets", state / "wallets" / "w.json", state / "walletsx"),
        *(state / "config.toml", state / "config.toml.backup.1", state / "config.tom"),
        *(state / "state" / "work" / "repos" / "a.git", state / "state" / "trading.sqlite-wal"),
        *(state / ".config.toml.x1.tmp", ws / "config.toml.backup.1", ws / ".agentos\\wallets"),
        *(ws / ".env", ws / ".env.local", ws / ".env.example", ws / "keys" / "id_rsa"),
        *(ws / ".ENV", ws / "ID_RSA", ws / ".env" / "lib" / "x.py", ws / "a\\id_rsa"),
        *(ws / "img/root/.ssh/config", ws / "img/root/.ssh", ws / "img/root/.sshx", ws / "root/x"),
        *(ws / ".env ", ws / "id_rsa ", ws / ".env /x", state / "wallets "),
        *(home / ".ssh", home / ".ssh" / "config", home / ".sshx", home / "file"),
    ]


@pytest.mark.parametrize("floor", [False, True])
def test_the_list_read_once_says_the_same(ws: Path, state: Path, floor: bool) -> None:
    paths = _paths(ws, state)
    with floor_only() if floor else contextlib.nullcontext():
        places = ProtectedPlaces.of((ws, Path.home()), workspace=ws)
        expected = {path: sensitive_path_marker(str(path), workspace=ws) for path in paths}
    # Asked later, when the tier is no longer set.
    assert {path: places.hold(path) for path in paths} == {
        path: marker is not None for path, marker in expected.items()
    }
    assert places.within(ws) and places.within(state)
    assert not places.within(ws / "repo") and not places.within(state / "wallets")


@pytest.mark.skipif(os.name == "nt", reason="the system folders are those of POSIX")
def test_a_workspace_that_is_protected_itself(ws: Path) -> None:
    ssh = Path.home() / ".ssh"
    assert ProtectedPlaces.of((ssh,), workspace=ssh).hold(ssh / "repo" / ".git")


@pytest.mark.skipif(os.name == "nt", reason="the system folders are those of POSIX")
def test_a_container_has_everything_in_the_folder_of_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """That alone protects nothing there, or git would be refused for each confined turn."""
    monkeypatch.setenv("HOME", "/root")
    monkeypatch.setenv("AGENTOS_STATE_DIR", "/root/.agentos")
    root = Path("/root/.agentos/workspace")
    token = current_tool_context.set(ToolContext(workspace_dir=str(root), workspace_strict=True))
    try:
        places = filesystem.protected_places((root,))
    finally:
        current_tool_context.reset(token)
    assert not places.hold(root / "repo" / ".git")
    assert places.hold(root / "repo" / ".env")


async def test_a_folder_below_one_with_a_listed_name(ws: Path) -> None:
    """An old habit is a virtual environment called ``.env``. ``read_file`` works in there."""
    repo = _repo(ws / "repo")
    (repo / ".env" / "lib").mkdir(parents=True)
    inner = _repo(repo / ".env" / "src", "inner")
    call = _caller(ws, confined=True)
    assert "first" in (await call("git_log", workdir="repo/.env/lib")).content
    assert "inner" in (await call("git_log", workdir="repo/.env/src")).content
    assert _reads(ws, inner / "a.txt")


def test_a_mode_that_opens_secrets_leaves_the_vault_closed(ws: Path, state: Path) -> None:
    def places(elevated: str | None) -> ProtectedPlaces:
        ctx = ToolContext(workspace_dir=str(ws), workspace_strict=True, elevated=elevated)
        token = current_tool_context.set(ctx)
        try:
            return filesystem.protected_places((ws, Path.home()))
        finally:
            current_tool_context.reset(token)

    key = Path.home() / ".ssh" / "config"
    assert places("on").hold(key) and not places("full").hold(key)
    assert places("on").hold(state / "wallets") and places("full").hold(state / "wallets")
