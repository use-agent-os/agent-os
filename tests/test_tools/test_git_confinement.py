"""The git tools of a turn confined to its workspace, and of one that is not.

A strict workspace confined the file tools and left git out: any folder could be
the working directory, git found a repository above the workspace, and the
repository's own settings named programs that ``git_status`` ran. Every call here
goes through the real tool dispatcher and a real git.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.sandbox.sensitive_paths import ProtectedPlaces
from agentos.tool_boundary import ToolCall, ToolResult
from agentos.tools import confined_git
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, InteractionMode, ToolContext

READS = ("git_status", "git_diff", "git_log")
TOOLS = (*READS, "git_commit")
Call = Callable[..., Awaitable[ToolResult]]

posix_programs = pytest.mark.skipif(os.name == "nt", reason="the programs are shell scripts")
_symlink = os.symlink


def _link_or_skip(target: object, link: object, *args: object, **how: object) -> None:
    """``os.symlink`` on Windows, where not every user may make links."""
    try:
        _symlink(target, link, *args, **how)  # type: ignore[arg-type]
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:  # a privilege is not held
            raise
    if not os.path.islink(link):  # type: ignore[arg-type]
        pytest.skip("this user can make no links on this system")


@pytest.fixture(autouse=True)
def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The owner's git configuration is this file and nothing else."""
    if os.name == "nt":
        monkeypatch.setattr(os, "symlink", _link_or_skip)
    config = tmp_path / "owner.gitconfig"
    config.write_text("[user]\n\tname = t\n\temail = t@example.com\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "no-such-gitconfig"))
    configure_runtime(SandboxSettings(sandbox=False), workspace=tmp_path)
    try:
        yield
    finally:
        reset_runtime()


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    workspace = tmp_path / "outer" / "ws"
    workspace.mkdir(parents=True)
    return workspace


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(path: Path, subject: str = "first", text: str = "one") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text(f"{text}\n", encoding="utf-8", newline="\n")
    _git(path, "add", "a.txt")
    _git(path, "commit", "-qm", subject)
    return path


def _write_over(dot_git: Path, data: bytes) -> None:
    """A ``.git`` file git made, with *data* in it from now on.

    Deleted first: git hides it on Windows, which opens no hidden file to write it anew.
    """
    dot_git.unlink()
    dot_git.write_bytes(data)


def _caller(ws: Path, *, confined: bool) -> Call:
    """A turn's tools: confined as a group chat or a scheduled job is, or the owner's own."""
    if confined:
        ctx = ToolContext(
            caller_kind=CallerKind.CHANNEL,
            interaction_mode=InteractionMode.UNATTENDED,
            workspace_dir=str(ws),
            workspace_strict=True,
            allowed_tools=set(TOOLS),
        )
    else:
        ctx = ToolContext(
            caller_kind=CallerKind.CLI,
            workspace_dir=str(ws),
            elevated="bypass",
            allowed_tools=set(TOOLS),
        )
    handler = build_tool_handler(get_default_registry(), ctx)

    async def call(name: str, **arguments: object) -> ToolResult:
        if name == "git_commit":
            arguments.setdefault("message", "made by the tool")
        return await handler(ToolCall(tool_use_id="1", tool_name=name, arguments=arguments))

    return call


# ── Where the repository is ─────────────────────────────────────────────────


@pytest.mark.parametrize("form", ["absolute", "dotdot", "link"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_working_directory_outside_is_refused(ws: Path, tool: str, form: str) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY", "OTHER-TEXT")
    (other / "a.txt").write_text("OTHER-CHANGE\n", encoding="utf-8")
    os.symlink(other, ws / "link", target_is_directory=True)
    workdir = {"absolute": str(other), "dotdot": "../other", "link": "link"}[form]

    refused = await _caller(ws, confined=True)(tool, workdir=workdir)
    assert refused.is_error
    assert "outside active read roots" in refused.content
    assert "OTHER" not in refused.content
    assert _git(other, "log", "--format=%s") == "OTHER-HISTORY"

    # The owner's own turn works in any folder, by any spelling, as before.
    allowed = await _caller(ws, confined=False)(tool, workdir=workdir)
    assert not allowed.is_error, allowed.content


@pytest.mark.parametrize("form", ["relative", "absolute", "link", "alias", "subfolder"])
@pytest.mark.parametrize("confined", [True, False])
async def test_a_repository_in_the_workspace_works(ws: Path, confined: bool, form: str) -> None:
    repo = _repo(ws / "repo")
    (repo / "sub").mkdir()
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    os.symlink(repo, ws / "link", target_is_directory=True)
    workdir = {
        "relative": "repo",
        "absolute": str(repo),
        "link": "link",
        "alias": "/workspace/repo",
        "subfolder": "repo/sub",
    }[form]
    if form == "alias" and (not confined or os.name == "nt" or Path("/workspace").exists()):
        pytest.skip("the alias is what a confined turn's file tools accept")
    call = _caller(ws, confined=confined)

    assert "a.txt" in (await call("git_status", workdir=workdir)).content
    assert "+two" in (await call("git_diff", workdir=workdir)).content
    assert "first" in (await call("git_log", workdir=workdir)).content
    assert not (await call("git_commit", workdir=workdir)).is_error
    assert _git(repo, "log", "--format=%s") == "made by the tool\nfirst"


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_repository_above_the_workspace_is_not_used(ws: Path, tool: str) -> None:
    above = _repo(ws.parent, "ABOVE-HISTORY")
    (above / "a.txt").write_text("two\n", encoding="utf-8")

    refused = await _caller(ws, confined=True)(tool)
    assert refused.is_error
    assert "no git repository here inside the workspace" in refused.content
    assert _git(above, "log", "--format=%s") == "ABOVE-HISTORY"

    allowed = await _caller(ws, confined=False)(tool)
    assert not allowed.is_error, allowed.content


@pytest.mark.parametrize("form", ["absolute", "dotdot", "link"])
async def test_a_path_argument_outside_is_refused(ws: Path, form: str) -> None:
    repo = _repo(ws / "repo")
    outside = ws.parent / "outside.txt"
    outside.write_text("x\n", encoding="utf-8")
    os.symlink(outside, repo / "link")
    path = {"absolute": str(outside), "dotdot": "../../outside.txt", "link": "link"}[form]
    call = _caller(ws, confined=True)

    for refused in (
        await call("git_diff", workdir="repo", path=path),
        await call("git_commit", workdir="repo", files=[path]),
    ):
        assert refused.is_error
        assert "outside active read roots" in refused.content
    assert _git(repo, "log", "--format=%s") == "first"


async def test_a_path_argument_is_the_place_that_was_checked(ws: Path) -> None:
    """For git ``link/../a.txt`` is the file beside the link, for the check it is not."""
    repo = _repo(ws / "repo")
    (repo / "deep" / "er").mkdir(parents=True)
    (repo / "deep" / "a.txt").write_text("DEEP\n", encoding="utf-8")
    os.symlink(repo / "deep" / "er", repo / "link", target_is_directory=True)
    _git(repo, "add", "-A")
    (repo / "a.txt").write_text("BESIDE\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    shown = (await call("git_diff", workdir="repo", path="link/../a.txt")).content
    if os.name == "nt":  # there the system tidies it up as text as well
        assert "+BESIDE" in shown and "DEEP" not in shown
    else:
        assert "+DEEP" in shown and "BESIDE" not in shown
    shown = (await call("git_diff", workdir="repo/deep", path="../a.txt")).content
    assert "+BESIDE" in shown and "DEEP" not in shown


async def test_path_arguments_in_the_workspace_work(ws: Path) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    (repo / "b.txt").write_text("new\n", encoding="utf-8")
    call = _caller(ws, confined=True)

    for path in ("a.txt", "*.txt", str(repo / "a.txt")):
        assert "+two" in (await call("git_diff", workdir="repo", path=path)).content, path
    assert not (await call("git_commit", workdir="repo", files=["b.txt"])).is_error
    assert _git(repo, "show", "--name-only", "--format=") == "b.txt"


def _gitdir_file(folder: Path, other: Path) -> None:
    (folder / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n", encoding="utf-8")


def _gitdir_link(folder: Path, other: Path) -> None:
    os.symlink(other / ".git", folder / ".git", target_is_directory=True)


def _common_dir(folder: Path, other: Path) -> None:
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (folder / ".git" / "commondir").write_text(f"{(other / '.git').as_posix()}\n", encoding="utf-8")


def _borrowed_objects(folder: Path, other: Path) -> None:
    _git(folder, "init", "-q", "-b", "main")
    store = (other / ".git" / "objects").as_posix()
    borrowed = folder / ".git" / "objects" / "info" / "alternates"
    borrowed.write_text(f"{store}\n", encoding="utf-8", newline="\n")
    head = folder / ".git" / "refs" / "heads" / "main"
    head.write_text(_git(other, "rev-parse", "HEAD") + "\n", encoding="utf-8")


def _linked_objects(folder: Path, other: Path) -> None:
    _borrowed_objects(folder, other)
    shutil.rmtree(folder / ".git" / "objects")
    os.symlink(other / ".git" / "objects", folder / ".git" / "objects", target_is_directory=True)


@pytest.mark.parametrize(
    "plant", [_gitdir_file, _gitdir_link, _common_dir, _borrowed_objects, _linked_objects]
)
async def test_history_kept_outside_is_not_read(
    ws: Path, plant: Callable[[Path, Path], None]
) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    folder = ws / "folder"
    folder.mkdir()
    plant(folder, other)

    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert result.is_error
    assert "outside the workspace" in result.content
    assert "OTHER-HISTORY" not in result.content
    assert str(other) not in result.content
    # What was planted does reach that history when nothing stops it.
    assert (
        "OTHER-HISTORY" in (await _caller(ws, confined=False)("git_log", workdir="folder")).content
    )


async def test_a_list_of_ignored_names_from_outside_is_not_read(ws: Path) -> None:
    """Which files a status leaves out would show what the lines of that file are."""
    lines = ws.parent / "private-list"
    lines.write_text("guess\n", encoding="utf-8")
    repo = _repo(ws / "repo")
    (repo / "guess").touch()
    call = _caller(ws, confined=True)

    for key in ("core.excludesFile", "core.attributesFile"):
        _git(repo, "config", key, lines.as_posix())
    assert "guess" in (await call("git_status", workdir="repo")).content

    exclude = repo / ".git" / "info" / "exclude"
    exclude.unlink(missing_ok=True)
    exclude.parent.mkdir(exist_ok=True)
    os.symlink(lines, exclude)
    result = await call("git_status", workdir="repo")
    assert "the repository leads outside the workspace" in result.content


async def test_a_working_tree_configured_elsewhere_is_not_read(ws: Path) -> None:
    other = _repo(ws.parent / "other", text="OTHER-TEXT")
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.worktree", other.as_posix())

    result = await _caller(ws, confined=True)("git_diff", workdir="repo")
    assert not result.is_error, result.content
    assert "OTHER-TEXT" not in result.content


async def test_a_linked_worktree_works_with_its_repository_in_the_workspace(ws: Path) -> None:
    main = _repo(ws / "main", "PROJECT-HISTORY")
    _git(main, "worktree", "add", "-q", str(ws / "topic"), "-b", "topic")
    (ws / "topic" / "a.txt").write_text("two\n", encoding="utf-8")
    call = _caller(ws, confined=True)

    assert "PROJECT-HISTORY" in (await call("git_log", workdir="topic")).content
    assert "+two" in (await call("git_diff", workdir="topic")).content
    assert not (await call("git_commit", workdir="topic")).is_error
    assert _git(main, "log", "--format=%s", "topic") == "made by the tool\nPROJECT-HISTORY"


@pytest.mark.parametrize("left_behind", [False, True])
async def test_a_linked_worktree_of_a_repository_outside_is_refused(
    ws: Path, left_behind: bool
) -> None:
    """The file that makes it one is in the workspace, where anybody may have written it."""
    main = _repo(ws.parent / "main", "PROJECT-HISTORY", "PROJECT-TEXT")
    _git(main, "worktree", "add", "-q", str(ws / "topic"), "-b", "topic")
    if left_behind:
        # Deleted by hand, so the repository still lists it, and made again by somebody.
        pointer = (ws / "topic" / ".git").read_bytes()
        shutil.rmtree(ws / "topic")
        (ws / "topic").mkdir()
        (ws / "topic" / ".git").write_bytes(pointer)

    for tool in TOOLS:
        result = await _caller(ws, confined=True)(tool, workdir="topic")
        assert "kept outside the workspace (a linked worktree works when" in result.content
        assert "the folder that holds both can be the workspace" in result.content
        assert "workspace_strict = false" in result.content
        assert "PROJECT" not in result.content
    # The owner's own turn works there as before.
    assert (
        "PROJECT-HISTORY" in (await _caller(ws, confined=False)("git_log", workdir="topic")).content
    )


# ── What the repository's own settings run ──────────────────────────────────


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "ran"


@pytest.fixture
def program(marker: Path, tmp_path: Path) -> str:
    """A program that leaves a mark and, as a filter (no arguments), passes its input on."""
    script = tmp_path / "program.sh"
    script.write_text(
        f"#!/bin/sh\necho x >> '{marker}'\n[ $# -gt 0 ] || exec cat\n", encoding="utf-8"
    )
    script.chmod(0o755)
    return str(script)


def _with_attribute(repo: Path, line: str) -> None:
    (repo / ".gitattributes").write_text(line + "\n", encoding="utf-8")
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-qm", "attributes")


def _set_monitor(repo: Path, program: str) -> None:
    _git(repo, "config", "core.fsmonitor", program)


def _set_external_diff(repo: Path, program: str) -> None:
    _git(repo, "config", "diff.external", program)


def _set_diff_driver(repo: Path, program: str) -> None:
    _with_attribute(repo, "*.txt diff=mine")
    _git(repo, "config", "diff.mine.command", program)


def _set_text_conversion(repo: Path, program: str) -> None:
    _with_attribute(repo, "*.txt diff=mine")
    _git(repo, "config", "diff.mine.textconv", program)


def _set_filter(repo: Path, program: str) -> None:
    _with_attribute(repo, "*.txt filter=mine")
    _git(repo, "config", "filter.mine.clean", program)
    _git(repo, "config", "filter.mine.required", "true")


def _set_included_filter(repo: Path, program: str) -> None:
    _with_attribute(repo, "*.txt filter=mine")
    (repo / ".git" / "more").write_text(f'[filter "mine"]\n\tclean = {program}\n', encoding="utf-8")
    _git(repo, "config", "include.path", "more")


def _set_index_hook(repo: Path, program: str) -> None:
    """``git status`` runs it only when it writes the index, which needs an entry to refresh.

    ``a.txt``, which is changed, is one only if it was as young as the index was. This
    file is one always: its time has changed and its content has not.
    """
    (repo / "touched.txt").write_text("same\n", encoding="utf-8")
    _git(repo, "add", "touched.txt")
    _git(repo, "commit", "-qm", "touched")
    os.utime(repo / "touched.txt", (1_000_000_000, 1_000_000_000))
    shutil.copy(program, repo / ".git" / "hooks" / "post-index-change")
    # ``git status`` runs the hook only when it writes the index anew, and here it does so
    # when the index is no newer than a file it lists. Git compares whole seconds: when one
    # turned between ``git add`` and the commit's write, neither turn ran the hook.
    os.utime(repo / ".git" / "index", (1, 1))


def _set_signature_check(repo: Path, program: str) -> None:
    commit = _git(repo, "cat-file", "commit", "HEAD")
    head, _, message = commit.partition("\n\n")
    signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n aGk=\n -----END PGP SIGNATURE-----"
    signed = subprocess.run(
        ["git", "hash-object", "-t", "commit", "-w", "--stdin"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        input=f"{head}\n{signature}\n\n{message}\n",
    ).stdout.strip()
    _git(repo, "update-ref", "HEAD", signed)
    _git(repo, "config", "log.showSignature", "true")
    _git(repo, "config", "gpg.program", program)


def _set_missing_object(repo: Path, program: str) -> None:
    """A partial clone that has to fetch the file before it can compare it."""
    blob = _git(repo, "rev-parse", "HEAD:a.txt")
    missing = repo / ".git" / "objects" / blob[:2] / blob[2:]
    missing.chmod(0o644)  # Windows deletes nothing that is read-only
    missing.unlink()
    for key, value in {
        "core.repositoryformatversion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
        "remote.origin.url": "ssh://host.invalid/x",
        "core.sshCommand": program,
    }.items():
        _git(repo, "config", key, value)


def _set_submodule_filter(repo: Path, program: str) -> None:
    source = _repo(repo.parent / "source")
    _with_attribute(source, "*.txt filter=mine")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    _git(repo / "sub", "config", "filter.mine.clean", program)
    (repo / "sub" / "a.txt").write_text("two\n", encoding="utf-8")


#: setting -> (put it in place, the tools that ran the program before)
SETTINGS: dict[str, tuple[Callable[[Path, str], None], tuple[str, ...]]] = {
    "file system monitor": (_set_monitor, ("git_status", "git_diff", "git_commit")),
    "external diff": (_set_external_diff, ("git_diff",)),
    "diff driver": (_set_diff_driver, ("git_diff",)),
    "text conversion": (_set_text_conversion, ("git_diff",)),
    "filter": (_set_filter, ("git_status", "git_diff", "git_commit")),
    "included filter": (_set_included_filter, ("git_status", "git_diff", "git_commit")),
    "index hook": (_set_index_hook, ("git_status", "git_commit")),
    "signature check": (_set_signature_check, ("git_log",)),
    "fetch of a missing object": (_set_missing_object, ("git_diff",)),
    "submodule filter": (_set_submodule_filter, ("git_status", "git_diff", "git_commit")),
}


@posix_programs
@pytest.mark.parametrize(
    ("setting", "tool"), [(name, tool) for name, (_, tools) in SETTINGS.items() for tool in tools]
)
@pytest.mark.parametrize("confined", [True, False])
async def test_a_program_the_repository_names(
    ws: Path, marker: Path, program: str, setting: str, tool: str, confined: bool
) -> None:
    """A confined turn never runs it; the owner's own turn uses git as the owner does."""
    repo = _repo(ws / "repo")
    SETTINGS[setting][0](repo, program)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    marker.unlink(missing_ok=True)

    await _caller(ws, confined=confined)(tool, workdir="repo")
    assert marker.exists() is not confined


@posix_programs
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_missing_folder_is_not_fetched_to_list_the_files(
    ws: Path, marker: Path, program: str, tool: str
) -> None:
    """The index has one entry for all of it, and what is in there is looked up."""
    repo = _repo(ws / "repo")
    for folder in ("in", "out"):
        (repo / folder).mkdir()
        (repo / folder / "b.txt").write_text(f"{folder}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "folders")
    tree = _git(repo, "rev-parse", "HEAD:out")
    _git(repo, "sparse-checkout", "init", "--cone", "--sparse-index")
    _git(repo, "sparse-checkout", "set", "in")
    (repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    for key, value in {
        "core.repositoryformatversion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
        "remote.origin.url": f"ext::{program} x",
        "protocol.ext.allow": "always",
    }.items():
        _git(repo, "config", key, value)

    await _caller(ws, confined=True)(tool, workdir="repo")
    assert not marker.exists()
    with contextlib.suppress(subprocess.CalledProcessError):
        _git(repo, "ls-files", "--stage")
    assert marker.exists()


@posix_programs
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_folder_laid_out_like_a_repository_is_not_one(
    ws: Path, marker: Path, program: str, tool: str
) -> None:
    repo = _repo(ws / "repo")
    planted = repo / "fixtures"
    for name in ("objects", "refs"):
        (planted / name).mkdir(parents=True)
        (planted / name / ".keep").write_text("", encoding="utf-8")
    (planted / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (planted / "config").write_text(
        "[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = .\n"
        f"\tfsmonitor = {program}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fixtures")
    clone = ws / "clone"
    _git(ws, "clone", "-q", str(repo), str(clone))
    (clone / "a.txt").write_text("two\n", encoding="utf-8")

    result = await _caller(ws, confined=True)(tool, workdir="clone/fixtures")
    assert not marker.exists()
    if tool != "git_diff":  # which takes the file HEAD in this folder for its argument
        # The repository it answers for is the clone, whose files these are.
        assert not result.is_error, result.content


@posix_programs
@pytest.mark.parametrize("hook", ["pre-commit", "commit-msg"])
@pytest.mark.parametrize("place", ["hooks folder", "core.hooksPath"])
async def test_a_commit_that_a_hook_checks_is_refused(
    ws: Path, marker: Path, program: str, hook: str, place: str
) -> None:
    repo = _repo(ws / "repo")
    folder = repo / ".git" / "hooks"
    if place == "core.hooksPath":
        folder = repo / "tools"
        folder.mkdir()
        _git(repo, "config", "core.hooksPath", "tools")
    shutil.copy(program, folder / hook)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")

    refused = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert refused.is_error
    assert f"the {hook} hook" in refused.content
    assert not marker.exists()
    assert _git(repo, "log", "--format=%s") == "first"
    assert _git(repo, "diff", "--cached", "--name-only") == ""

    allowed = await _caller(ws, confined=False)("git_commit", workdir="repo")
    assert not allowed.is_error, allowed.content
    assert marker.exists()


@posix_programs
async def test_a_commit_is_signed_with_no_key_the_repository_names(ws: Path) -> None:
    repo = _repo(ws / "repo")
    _git(repo, "config", "--global", "commit.gpgSign", "true")
    _git(repo, "config", "user.signingKey", (ws.parent / "key").as_posix())
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    refused = await call("git_commit", workdir="repo")
    assert "settings of its own for signed commits" in refused.content
    _git(repo, "config", "--global", "commit.gpgSign", "false")
    assert not (await call("git_commit", workdir="repo")).is_error


@posix_programs
async def test_what_does_not_change_a_commit_does_not_refuse_it(
    ws: Path, marker: Path, program: str
) -> None:
    repo = _repo(ws / "repo")
    hook = repo / ".git" / "hooks" / "pre-commit"
    shutil.copy(program, hook)
    hook.chmod(0o644)  # git does not run it like this
    _git(repo, "config", "commit.gpgSign", "false")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")

    result = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert not result.is_error, result.content
    assert not marker.exists()


@posix_programs
async def test_a_filter_the_repository_requires_does_not_stop_a_status(
    ws: Path, program: str
) -> None:
    repo = _repo(ws / "repo")
    _set_filter(repo, program)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    for tool in READS:
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert not result.is_error, result.content


@posix_programs
@pytest.mark.parametrize("there", [True, False])
async def test_hooks_the_repository_says_are_outside(ws: Path, there: bool, program: str) -> None:
    """Refused either way: a commit that is made would say that there are none."""
    hooks = ws.parent / "hooks"
    if there:
        hooks.mkdir()
        shutil.copy(program, hooks / "pre-commit")
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.hooksPath", hooks.as_posix())
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    refused = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert "goes through the pre-commit hook" in refused.content

    # The owner's own setting is taken as it is.
    _git(repo, "config", "--unset", "core.hooksPath")
    _git(repo, "config", "--global", "core.hooksPath", hooks.as_posix())
    result = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert result.is_error is there


async def test_a_commit_refused_anyway_asks_nobody(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def ask(_tool: str, shown: str, **_: object) -> None:
        asked.append(shown)

    monkeypatch.setattr("agentos.tools.builtin.shell.command_permission", ask)
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    _git(repo, "config", "commit.gpgSign", "true")
    assert (await call("git_commit", workdir="repo")).is_error
    assert asked == []
    _git(repo, "config", "commit.gpgSign", "false")
    assert not (await call("git_commit", workdir="repo")).is_error
    assert len(asked) == 1


async def test_a_commit_names_a_hook_from_the_settings(ws: Path) -> None:
    """Newer gits take hooks from the configuration; older ones ignore the setting."""
    repo = _repo(ws / "repo")
    _git(repo, "config", "hook.check.command", "exit 1")
    _git(repo, "config", "--add", "hook.check.event", "pre-commit")
    _git(repo, "config", "--add", "hook.check.event", "post-commit")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")

    refused = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert "the pre-commit hook" in refused.content
    assert "a.txt" in (await _caller(ws, confined=True)("git_status", workdir="repo")).content


async def test_a_commit_never_leaves_out_a_filter_or_a_signature(ws: Path) -> None:
    """Without its filter a file would be stored as it is on disk, in plain text."""
    call = _caller(ws, confined=True)
    for name, key, value, said in (
        ("filtered", "filter.crypt.clean", "encrypt", "the filter 'crypt'"),
        ("signed", "commit.gpgSign", "true", "signed commits"),
    ):
        repo = _repo(ws / name)
        _git(repo, "config", key, value)
        (repo / "a.txt").write_text("two\n", encoding="utf-8")
        refused = await call("git_commit", workdir=name)
        assert refused.is_error
        assert said in refused.content
        assert _git(repo, "log", "--format=%s") == "first"


@posix_programs
async def test_a_filter_the_owner_configured_still_runs(ws: Path, tmp_path: Path) -> None:
    """Git LFS and the like are set up once, in the owner's own configuration."""
    repo = _repo(ws / "repo")
    _with_attribute(repo, "*.big filter=store")
    _git(repo, "config", "--global", "filter.store.clean", "sed s/plain/stored/")
    _git(repo, "config", "--global", "filter.store.required", "true")
    # The same line in the repository, as an install for one repository leaves it.
    _git(repo, "config", "filter.store.clean", "sed s/plain/stored/")
    (repo / "x.big").write_text("plain\n", encoding="utf-8")

    result = await _caller(ws, confined=True)("git_commit", workdir="repo", files=["x.big"])
    assert not result.is_error, result.content
    assert _git(repo, "cat-file", "-p", "HEAD:x.big") == "stored"


async def test_a_setting_that_cannot_be_named_stops_git(ws: Path) -> None:
    """``-c`` ends a name at the first "=", so this one could not be switched off."""
    repo = _repo(ws / "repo")
    _git(repo, "config", "filter.a=b.clean", "x")

    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert result.is_error
    assert "cannot be switched off" in result.content


@pytest.mark.parametrize(
    ("key", "given", "used"),
    [
        ("core.fsmonitor", "./monitor", "false"),
        ("core.fsmonitor", "true", "false"),
        ("core.multiPackIndex", "true", "false"),
        ("core.untrackedCache", "true", "false"),
        ("rerere.enabled", "true", "false"),
        ("protocol.allow", "always", "never"),
        ("protocol.ext.allow", "always", "never"),
        ("fetch.bundleURI", "../outside.bundle", os.devnull),
        ("http.cookieFile", "../outside", os.devnull),
        ("gpg.ssh.allowedSignersFile", "../outside", os.devnull),
        ("commit.template", "../outside", os.devnull),
        ("fsck.skipList", "../outside", os.devnull),
        ("lfs.storage", "../outside", "lfs"),
        ("remote.origin.uploadpack", "./program", ""),
        ("credential.https://example.com.helper", "./program", ""),
        ("filter.mine.process", "./program", ""),
        ("filter.mine.required", "true", "false"),
        ("commit.gpgSign", "true", "false"),
        ("status.showUntrackedFiles", "no", "no"),
    ],
)
async def test_what_git_uses_in_place_of_a_repository_setting(
    ws: Path, key: str, given: str, used: str
) -> None:
    repo = _repo(ws / "repo")
    _git(repo, "config", key, given)

    async def git(*args: str, cwd: Path, **_: object) -> bytes:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    found = await confined_git.find(repo, (ws,), ProtectedPlaces.of((ws,), workspace=ws))
    options = (await confined_git.confine(found, writes=False, git=git)).options
    assert _git(repo, *options, "config", "--get", key) == used
