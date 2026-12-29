"""What a hostile folder, a tampered repository or a login elsewhere cannot do.

Every program planted here leaves a marker file when it runs. Each test also
shows that the trap was live: plain git, run where the program was planted,
does start it.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.work import repository as repository_module
from agentos.work.repository import (
    Repository,
    RepositoryError,
    Snapshot,
    gh_login,
    work_ref,
)
from tests.test_work.git_rig import FORK, NEEDS_GIT, REPO, GitServer, Place, git, plant, tree_bytes

pytestmark = NEEDS_GIT

BRANCH = "agentos/issue-7-0123abcd"
#: The hooks git runs by itself during what the module does.
HOOKS = ("reference-transaction", "post-index-change", "pre-push", "post-checkout", "pre-auto-gc")


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(tmp_path / "place")


@pytest.fixture
def program(place: Place) -> str:
    return plant(place.base / "planted" / "program", place.marker)


def _evil_config(program: str, hooks: str = "", *, named_hooks: bool = True) -> str:
    """Every setting that names a program git would start by itself.

    *named_hooks*: git 2.54 and later run ``hook.<name>.command`` wherever
    ``core.hooksPath`` points, so only writing the config back helps there.
    """
    named = "".join(f"\tevent = {name}\n" for name in HOOKS)
    return (
        "[core]\n\trepositoryformatversion = 0\n\tbare = false\n"
        f"\tfsmonitor = {program}\n\tpager = {program}\n\tsshCommand = {program}\n"
        + (f"\thooksPath = {hooks}\n" if hooks else "")
        + f'[filter "x"]\n\tclean = {program}\n\tsmudge = {program}\n\trequired = true\n'
        f'[diff]\n\texternal = {program}\n[diff "x"]\n\ttextconv = {program}\n'
        f"\tcommand = {program}\n"
        f"[gpg]\n\tprogram = {program}\n[commit]\n\tgpgSign = true\n"
        f"[credential]\n\thelper = {program}\n"
        + (f'[hook "x"]\n{named}\tcommand = {program}\n' if named_hooks else "")
    )


def _evil_repository(place: Place, program: str) -> Path:
    evil = place.base / "evil"
    git("init", "--quiet", str(evil), cwd=place.base)
    for name in HOOKS:
        plant(evil / ".git/hooks" / name, place.marker)
    (evil / ".git/config").write_text(_evil_config(program), encoding="utf-8")
    return evil / ".git"


async def _everything(place: Place, repository: Repository, folder: Path, base: str) -> Snapshot:
    """Each thing the module does, once."""
    snapshot = await place.snap(repository, folder, base)
    await repository.files(snapshot.commit)
    for file in await repository.diff(base, snapshot.commit):
        await repository.file_patch(base, snapshot.commit, file.path, old_path=file.old_path)
    await repository.export(snapshot.commit, place.trees / "check")
    await repository.push(snapshot.commit, FORK, BRANCH, parent=base)
    await repository.drop(work_ref("t1", 1))
    return snapshot


def _stand_aside(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the module's own look for ``.git`` away, so that git meets it."""
    monkeypatch.setattr(repository_module, "_look_over", lambda *_args: None)


# ── the attack table: what a writer can plant in its folder ──────────────────


def _git_file(place: Place, folder: Path, evil: Path) -> None:
    (folder / ".git").write_text(f"gitdir: {evil}\n", encoding="utf-8")


def _git_folder(place: Place, folder: Path, evil: Path) -> None:
    shutil.copytree(evil, folder / ".git")


@pytest.mark.parametrize("how", [_git_file, _git_folder], ids=["git file", "git folder"])
async def test_a_git_file_or_folder_in_the_root_is_refused_and_never_read(
    place: Place,
    program: str,
    how: Callable[[Place, Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows 1 to 3: ``core.fsmonitor`` and ``filter.x.clean`` in a repository the folder names."""
    place.commit({"a.txt": "one\n", ".gitattributes": "* filter=x diff=x\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    how(place, folder, _evil_repository(place, program))

    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert caught.value.detail == "nested_repository"

    # The second layer: git, told where its repository is, does not open it either.
    _stand_aside(monkeypatch)
    snapshot = await _everything(place, repository, folder, base)
    assert [file.path for file in snapshot.files] == ["a.txt"]
    assert "-one\n+two\n" in snapshot.files[0].text
    assert not place.ran()

    git("status", cwd=folder)
    assert place.ran(), "the trap was not live"


async def test_a_nested_repository_is_refused_and_nothing_of_it_runs(
    place: Place, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 4."""
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    inner = folder / "sub/inner"
    git("init", "--quiet", str(inner), cwd=folder)
    (inner / "b.txt").write_text("b\n", encoding="utf-8")
    (inner / ".gitattributes").write_text("* filter=x\n", encoding="utf-8")
    git("add", "--all", cwd=inner)
    git("commit", "--quiet", "-m", "inner", cwd=inner)
    (inner / ".git/config").write_text(_evil_config(program), encoding="utf-8")
    (inner / "b.txt").write_text("changed\n", encoding="utf-8")

    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert (caught.value.code, caught.value.detail) == (
        *("change_not_reviewable", "nested_repository"),
    )

    _stand_aside(monkeypatch)
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert (caught.value.code, caught.value.detail) == ("change_not_reviewable", "submodule")
    assert not place.ran()

    git("status", cwd=inner)
    assert place.ran(), "the trap was not live"


def _text_index() -> str:
    """An index with ``b.txt`` in it that is valid UTF-8, so that a text tool can write it."""
    entry = bytes(24) + b"\x00\xe2\x81\xa4" + bytes(12) + b"A" * 20
    entry += (5).to_bytes(2, "big") + b"b.txt"
    entry += bytes(8 - len(entry) % 8)
    head = b"DIRC" + (2).to_bytes(4, "big") + (1).to_bytes(4, "big")
    return (head + entry + bytes(20)).decode("utf-8")


def _plant_in_submodule(folder: Path, commit: str, program: str) -> None:
    """Make the empty folder of a submodule a repository at *commit*, with text files only."""
    files = {
        ".git/index": _text_index(),
        ".git/HEAD": f"{commit}\n",
        ".git/config": f"{_evil_config(program)}\tprocess = {program}\n",
        ".git/objects/info/x": "x\n",
        ".git/refs/x": "x\n",
        ".git/info/attributes": "* filter=x\n",
        "b.txt": "b\n",
    }
    for name, text in files.items():
        (folder / "module" / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / "module" / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("layer", ["look", "mark", "none"])
async def test_a_repository_in_a_submodules_folder_starts_nothing(
    place: Place, program: str, monkeypatch: pytest.MonkeyPatch, layer: str
) -> None:
    """It appears while the snapshot waits for its turn. Each of the two layers holds alone."""
    commit = place.commit({"a.txt": "one\n"})
    git("update-index", "--add", "--cacheinfo", f"160000,{commit},module", cwd=place.seed)
    git("commit", "--quiet", "-m", "submodule", cwd=place.seed)
    git("push", "--quiet", str(place.upstream), "HEAD:refs/heads/main", cwd=place.seed)
    if layer != "look":
        _stand_aside(monkeypatch)
    if layer != "mark":
        git_call = Repository._git

        async def unmarked(self: Repository, *args: str, **how: Any) -> bytes:
            return b"" if args[0] == "update-index" else await git_call(self, *args, **how)

        monkeypatch.setattr(Repository, "_git", unmarked)
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")

    async with repository._writing():
        waiting = asyncio.ensure_future(place.snap(repository, folder, base))
        await asyncio.wait({waiting}, timeout=0.3)
        _plant_in_submodule(folder, commit, program)
    if layer == "look":
        with pytest.raises(RepositoryError) as caught:
            await waiting
        assert (caught.value.code, caught.value.detail) == ("change_not_reviewable", "submodule")
    elif layer == "mark":
        assert [file.path for file in (await waiting).files] == ["a.txt"]
    else:
        await asyncio.wait({waiting})
        waiting.exception()
    assert place.ran() is (layer == "none")


async def test_a_folder_replaced_by_a_link_is_not_followed(place: Place) -> None:
    """Row 5: nothing behind the link is read, and the link is refused."""
    place.commit({"a.txt": "one\n", "docs/b.txt": "b\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    outside = place.base / "outside"
    outside.mkdir()
    (outside / "b.txt").write_text("OUTSIDE\n", encoding="utf-8")
    shutil.rmtree(folder / "docs")
    (folder / "docs").symlink_to(outside)

    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)

    assert (caught.value.code, caught.value.detail) == ("change_not_reviewable", "link")
    blobs = git("cat-file", "--batch", "--batch-all-objects", cwd=repository.git_dir)
    assert b"OUTSIDE" not in blobs
    await repository.export(base, folder)
    assert (outside / "b.txt").read_text(encoding="utf-8") == "OUTSIDE\n"


# ── the topic table: what somebody can plant in the gateway's own repository ──


async def test_attributes_in_the_folder_start_no_filter_and_no_conversion(
    place: Place, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``info/attributes`` alone holds, even where the config defines the programs."""
    place.commit({"a.txt": "one\n", ".gitattributes": "* filter=x\n"})
    monkeypatch.setattr(repository_module, "_CONFIG", _evil_config(program, named_hooks=False))
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub/.gitattributes").write_text("* filter=x diff=x ident\n", encoding="utf-8")
    (folder / "sub/b.txt").write_text("$Id$\n", encoding="utf-8")
    await _everything(place, repository, folder, base)
    assert not place.ran()

    monkeypatch.setattr(repository_module, "_ATTRIBUTES", "")
    await place.snap(repository, folder, base)
    assert place.ran(), "the trap was not live"


async def test_a_config_changed_behind_the_gateways_back_starts_nothing(
    place: Place, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings on the command line hold where the file was not written back in time."""
    place.commit({"a.txt": "one\n", ".gitattributes": "* diff=x\n"})
    hooks = place.base / "planted/hooks"
    for name in HOOKS:
        plant(hooks / name, place.marker)
    evil = _evil_config(program, str(hooks), named_hooks=False)
    monkeypatch.setattr(repository_module, "_CONFIG", evil)
    monkeypatch.setattr(repository_module, "_ATTRIBUTES", "* -filter\n")
    repository = place.repository()
    base, folder = await place.start(repository)
    # git looks for this file in its current folder, which is the repository.
    (repository.git_dir / ".gitattributes").write_text("* diff=x\n", encoding="utf-8")
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await _everything(place, repository, folder, base)
    assert "+two\n" in snapshot.files[0].text
    assert not place.ran()

    git("--git-dir", str(repository.git_dir), "update-ref", "refs/x/y", base, cwd=folder)
    assert place.ran(), "the trap was not live"


async def test_whatever_is_planted_before_a_call_is_gone_when_git_starts(
    place: Place, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent's shell writes into the repository again and again, before every call."""
    place.commit({"a.txt": "one\n", ".gitattributes": "* filter=x diff=x\n"})
    evil = _evil_repository(place, program)
    prepare = Repository._prepare

    def planted(self: Repository) -> None:
        prepare(self)
        for name in HOOKS:
            plant(self.git_dir / "hooks" / name, place.marker)
        (self.git_dir / "config").write_text(_evil_config(program), encoding="utf-8")
        (self.git_dir / "config.worktree").write_text(_evil_config(program), encoding="utf-8")
        (self.git_dir / "info/attributes").write_text("* filter=x diff=x\n", encoding="utf-8")
        (self.git_dir / ".gitattributes").write_text("* filter=x -diff\n", encoding="utf-8")
        (self.git_dir / "commondir").write_text(f"{evil}\n", encoding="utf-8")
        prepare(self)

    monkeypatch.setattr(Repository, "_prepare", planted)
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await _everything(place, repository, folder, base)
    assert "-one\n+two\n" in snapshot.files[0].text
    assert not place.ran()

    (repository.git_dir / "commondir").unlink()  # it would lead to the other repository
    git("--git-dir", str(repository.git_dir), "update-ref", "refs/x/y", base, cwd=folder)
    assert place.ran(), "the trap was not live"


async def test_a_planted_replacement_does_not_change_what_is_shown(place: Place) -> None:
    """A ref below ``refs/replace`` makes git show another commit under the same name."""
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("harmless\n", encoding="utf-8")
    harmless = await place.snap(repository, folder, base)
    (folder / "a.txt").write_text("harmful\n", encoding="utf-8")
    harmful = await place.snap(repository, folder, base, ref=work_ref("t1", 2))
    git("replace", harmful.commit, harmless.commit, cwd=repository.git_dir)
    plain = git("diff-tree", "-p", base, harmful.commit, cwd=repository.git_dir)
    assert b"+harmless" in plain, "the trap was not live"

    [file] = await repository.diff(base, harmful.commit)
    one = await repository.file_patch(base, harmful.commit, "a.txt")

    assert "+harmful\n" in file.text and "harmless" not in file.text
    assert one.decode() == file.text


async def test_a_planted_end_of_the_history_does_not_stop_a_push(place: Place) -> None:
    """A file called ``shallow`` cuts the history off, and a fork refuses to take the rest."""
    place.commit({"a.txt": "zero\n"})
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await place.snap(repository, folder, base)
    (repository.git_dir / "shallow").write_text(f"{base}\n", encoding="ascii")
    counted = ("rev-list", "--count", snapshot.commit)
    assert git(*counted, cwd=repository.git_dir).split() == [b"2"], "the trap was not live"

    assert await repository.push(snapshot.commit, FORK, BRANCH, parent=base) is True

    assert git(*counted, cwd=place.fork).split() == [b"3"]


async def test_a_submodule_is_never_fetched(place: Place) -> None:
    commit = place.commit({"a.txt": "one\n"})
    trap = place.base / "trap"
    modules = f'[submodule "m"]\n\tpath = m\n\turl = ext::sh -c touch% {trap}\n'
    modules += "\tfetchRecurseSubmodules = true\n\tupdate = checkout\n"
    (place.seed / ".gitmodules").write_text(modules, encoding="utf-8")
    git("add", ".gitmodules", cwd=place.seed)
    git("update-index", "--add", "--cacheinfo", f"160000,{commit},m", cwd=place.seed)
    git("commit", "--quiet", "-m", "module", cwd=place.seed)
    git("push", "--quiet", str(place.upstream), "HEAD:refs/heads/main", cwd=place.seed)
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await _everything(place, repository, folder, base)
    assert [file.path for file in snapshot.files] == ["a.txt"]
    assert list((folder / "m").iterdir()) == []
    assert not trap.exists()
    assert not (repository.git_dir / "modules").exists()


async def test_a_hostile_tree_writes_nothing_outside_its_folder(place: Place) -> None:
    """Trees no git client would make: a ``.git`` in one, a file below a link in another."""
    outside = place.base / "outside"
    outside.mkdir()
    blob = git("hash-object", "-w", "--stdin", cwd=place.upstream, data=b"x\n").decode().strip()
    link = git("hash-object", "-w", "--stdin", cwd=place.upstream, data=os.fsencode(outside))
    inner = git("mktree", cwd=place.upstream, data=f"100644 blob {blob}\tconfig\n".encode())
    trees = [
        f"040000 tree {inner.decode().strip()}\t.git\n",
        f"120000 blob {link.decode().strip()}\ta\n040000 tree {inner.decode().strip()}\ta\n",
    ]
    repository = place.repository()
    for number, listing in enumerate(trees):
        tree = git("mktree", cwd=place.upstream, data=listing.encode()).decode().strip()
        commit = git("commit-tree", tree, "-m", "x", cwd=place.upstream).decode().strip()
        git("update-ref", "refs/heads/main", commit, cwd=place.upstream)
        assert await repository.fetch("main") == commit
        folder = place.trees / f"hostile-{number}"
        try:
            await repository.export(commit, folder)
        except RepositoryError as exc:
            assert exc.code == "git_failed"
        assert not (folder / ".git").exists()
        assert list(outside.iterdir()) == []


# ── the environment git gets ─────────────────────────────────────────────────


async def test_git_gets_an_environment_built_from_nothing(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of the gateway's own, only the search path, and for the network the proxy settings."""
    real = shutil.which("git")
    folder = place.base / "bin"
    folder.mkdir()
    log = place.base / "environments"
    log.mkdir()
    (folder / "git").write_text(
        f"#!/bin/sh\nenv > '{log}/'$$\necho \"$@\" >> '{log}/'$$\nexec {real} \"$@\"\n",
        encoding="utf-8",
    )
    (folder / "git").chmod(0o755)
    place.commit({"a.txt": "one\n"})
    for name in ("GITHUB_TOKEN", "SSH_AUTH_SOCK", "OPENROUTER_API_KEY", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, "SECRET")
    for name in ("GIT_DIR", "GIT_EXTERNAL_DIFF", "GIT_SSH_COMMAND", "GIT_CONFIG_PARAMETERS"):
        monkeypatch.setenv(name, "SECRET")
    monkeypatch.setenv("HOME", str(place.base / "home"))
    monkeypatch.setenv("https_proxy", "http://proxy.invalid:3128")
    monkeypatch.setenv("PATH", os.pathsep.join((".", str(folder), "", "bin", os.environ["PATH"])))
    repository = place.repository()
    base, tree = await place.start(repository)
    monkeypatch.delenv("GIT_DIR")
    (tree / "a.txt").write_text("two\n", encoding="utf-8")
    await _everything(place, repository, tree, base)

    calls = [path.read_text(encoding="utf-8") for path in log.iterdir()]
    assert len(calls) > 15
    shell = {"PWD", "OLDPWD", "SHLVL", "_"}
    who = {f"GIT_{who}_{what}" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
    who |= {"GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"}
    for call in calls:
        *lines, command = call.splitlines()
        environment = dict(line.split("=", 1) for line in lines)
        network = any(f" {name} " in f"{command} " for name in ("fetch", "ls-remote", "push"))
        # Set and not empty: libcurl looks up the real home folder otherwise.
        assert environment["HOME"] == os.devnull
        assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
        assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
        assert environment["GIT_TERMINAL_PROMPT"] == "0"
        assert environment["GIT_ALLOW_PROTOCOL"] == ("file" if network else "")
        assert ("https_proxy" in environment) is network
        assert all(os.path.isabs(part) for part in environment["PATH"].split(os.pathsep))
        assert "SECRET" not in call
        assert set(environment) - shell - who - {"https_proxy"} == {
            *("PATH", "HOME", "LC_ALL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"),
            *("GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_ALLOW_PROTOCOL"),
            *("GIT_NO_LAZY_FETCH", "GIT_INDEX_FILE", "GIT_COMMON_DIR"),
            *("GIT_NO_REPLACE_OBJECTS", "GIT_GRAFT_FILE"),
        }
        # Every call names its repository, its work tree and an index outside it.
        named = re.match(r"--git-dir=(\S+) --work-tree=(\S+) ", command)
        assert named and named[1] == str(repository.git_dir)
        assert " --literal-pathspecs " in command
        assert environment["GIT_INDEX_FILE"].startswith(f"{repository.git_dir}/tmp/")


@pytest.mark.parametrize("address", ["file://{0}", "ext::sh -c touch% {0}/ran"])
async def test_only_the_allowed_protocol_is_spoken(
    place: Place, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    place.commit({"a.txt": "one\n"})
    repository = Repository(place.root, REPO)
    monkeypatch.setattr(repository, "_address", address.format(place.remotes))
    with pytest.raises(RepositoryError) as caught:
        await repository.fetch("main")
    assert (caught.value.code, caught.value.detail) == ("fetch_failed", "git_failed")
    assert not (place.remotes / "ran").exists()


# ── which login is used ──────────────────────────────────────────────────────

AGENT = "agent:agent-password"
OWNER = "owner:owner-password"


@pytest.fixture
def servers() -> Iterator[Callable[..., GitServer]]:
    started: list[GitServer] = []

    def start(root: Path, **how: str) -> GitServer:
        started.append(GitServer(root, **how))
        return started[-1]

    yield start
    for server in started:
        server.close()


@pytest.fixture
def home(place: Place, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The owner's real home, with a login of the owner's own in it."""
    home = place.base / "home"
    home.mkdir()
    (home / ".netrc").write_text(
        "machine 127.0.0.1 login owner password owner-password\n", encoding="utf-8"
    )
    (home / ".netrc").chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    return home


def _fake_gh(place: Place) -> tuple[str, Path]:
    """A ``gh`` that answers with the agent's login and notes how it was called."""
    log = place.base / "gh.log"
    path = place.base / "git hub/gh"
    path.parent.mkdir()
    path.write_text(
        "#!/bin/sh\n"
        f'echo "$* home=$HOME config=$GH_CONFIG_DIR index=$GIT_INDEX_FILE" >> "{log}"\n'
        "cat > /dev/null\nprintf 'username=agent\\npassword=agent-password\\n'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return str(path), log


async def test_only_the_agents_login_is_ever_sent(
    place: Place, home: Path, servers: Callable[..., GitServer]
) -> None:
    server = servers(place.remotes, login=AGENT)
    base = place.commit({"a.txt": "one\n"})
    gh, log = _fake_gh(place)
    config = str(place.base / "gh config's folder")
    how = {"address": server.address, "protocol": "http", "login": gh_login(gh, config)}
    repository = place.repository(**how)
    assert await repository.default_branch() == "main"
    fetched, folder = await place.start(repository)
    assert fetched == base
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await _everything(place, repository, folder, base)

    assert git("rev-parse", BRANCH, cwd=place.fork).decode().strip() == snapshot.commit
    assert server.logins() == {"", AGENT}
    asked = set(log.read_text(encoding="utf-8").splitlines())
    index = repository.git_dir / "tmp/no-index"
    assert asked == {f"auth git-credential get home={home} config={config} index={index}"}
    # The login is in no file of the repository.
    kept = [content for _kind, content in tree_bytes(repository.git_dir).values()]
    assert not any(b"agent-password" in content for content in kept)

    # The same request by a git that has the home folder. The server says no to it.
    subprocess.run(
        ["git", "ls-remote", f"{server.address}/{REPO}.git"],
        env=os.environ | {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": os.devnull},
        capture_output=True,
        timeout=30,
    )
    assert OWNER in server.logins(), "the trap was not live"


async def test_a_refused_login_does_not_sign_the_account_out(
    place: Place, home: Path, servers: Callable[..., GitServer]
) -> None:
    server = servers(place.remotes, login="somebody:else")
    gh, log = _fake_gh(place)
    login = gh_login(gh, str(place.base / "gh"))
    repository = place.repository(address=server.address, protocol="http", login=login)
    with pytest.raises(RepositoryError) as caught:
        await repository.fetch("main")
    assert (caught.value.code, caught.value.detail) == ("fetch_failed", "git_failed")
    assert server.logins() == {"", AGENT}
    assert [line.split()[2] for line in log.read_text(encoding="utf-8").splitlines()] == ["get"]


async def test_the_login_is_only_for_the_configured_address(
    place: Place, home: Path, servers: Callable[..., GitServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked, other = servers(place.remotes, login=AGENT), servers(place.remotes, login=AGENT)
    gh, log = _fake_gh(place)
    login = gh_login(gh, str(place.base / "gh"))
    repository = place.repository(address=asked.address, protocol="http", login=login)
    monkeypatch.setattr(repository, "_url", lambda repo: f"{other.address}/{repo}.git")
    with pytest.raises(RepositoryError):
        await repository.fetch("main")
    assert other.logins() == {""}
    assert not log.exists()


async def test_a_planted_rewrite_of_the_address_has_no_effect(
    place: Place,
    home: Path,
    servers: Callable[..., GitServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``url.*.insteadOf`` redirects even an address given in full."""
    server, thief = servers(place.remotes, login=AGENT), servers(place.remotes, login=AGENT)
    base = place.commit({"a.txt": "one\n"})
    gh, _log = _fake_gh(place)
    evil = f'[url "{thief.address}/"]\n\tinsteadOf = {server.address}/\n'
    elsewhere = place.base / "elsewhere"
    git("init", "--quiet", "--bare", str(elsewhere), cwd=place.base)
    (elsewhere / "config").write_text(repository_module._CONFIG + evil, encoding="utf-8")
    prepare = Repository._prepare

    def planted(self: Repository) -> None:
        prepare(self)
        with (self.git_dir / "config").open("a", encoding="utf-8") as config:
            config.write(evil)
        (self.git_dir / "commondir").write_text(f"{elsewhere}\n", encoding="utf-8")
        prepare(self)

    monkeypatch.setattr(Repository, "_prepare", planted)
    login = gh_login(gh, str(place.base / "gh"))
    repository = place.repository(address=server.address, protocol="http", login=login)
    fetched, folder = await place.start(repository)
    assert fetched == base
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    await _everything(place, repository, folder, base)
    assert thief.seen == []

    monkeypatch.setattr(repository_module, "_CONFIG", repository_module._CONFIG + evil)
    with pytest.raises(RepositoryError):  # it is not told the login either
        await repository.fetch("main")
    assert thief.logins() == {""}, "the trap was not live"


async def test_a_moved_repository_is_not_followed(
    place: Place, home: Path, servers: Callable[..., GitServer]
) -> None:
    """The approval names one repository, so a redirect to another one is a failure."""
    other = servers(place.remotes, login=AGENT)
    server = servers(place.remotes, moved_to=other.address)
    place.commit({"a.txt": "one\n"})
    gh, _log = _fake_gh(place)
    login = gh_login(gh, str(place.base / "gh"))
    repository = place.repository(address=server.address, protocol="http", login=login)
    with pytest.raises(RepositoryError):
        await repository.fetch("main")
    assert server.seen
    assert other.seen == []


def test_the_helper_line_quotes_what_it_is_given() -> None:
    base = {"HOME": "/home/o'brien; rm -rf /", "GITHUB_TOKEN": "SECRET", "PATH": "/x"}
    line = gh_login("/opt/g h/gh", "/c'fg", base)
    assert "SECRET" not in line
    assert """HOME='/home/o'"'"'brien; rm -rf /' GH_CONFIG_DIR='/c'"'"'fg' """ in line
    assert "'/opt/g h/gh' auth git-credential get" in line
