"""What the gateway's repository keeps of a change, and what it deletes. Real git."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agentos.work import repository as repository_module
from agentos.work.repository import Repository, RepositoryError, work_ref
from tests.test_work.git_rig import NEEDS_GIT, Place, a_day_later, git

pytestmark = NEEDS_GIT

#: The files of the first version, against a base that has neither.
SHARED, OWN = "deep/shared.txt", "own.txt"


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(tmp_path / "place")


@pytest.fixture
def repository(place: Place) -> Repository:
    return place.repository()


def _loose(repository: Repository) -> set[Path]:
    return {path for path in (repository.git_dir / "objects").glob("??/*") if path.is_file()}


async def _prune(repository: Repository) -> None:
    a_day_later(repository)
    await repository.prune()


def _whole(repository: Repository) -> None:
    """Everything a ref leads to is there and is what its name says."""
    git("rev-list", "--verify-objects", "--all", cwd=repository.git_dir)


def _write(folder: Path, own: str) -> None:
    (folder / SHARED).write_text("in both\n")
    (folder / OWN).write_text(own)


@pytest.fixture
async def versions(place: Place, repository: Repository) -> tuple[str, str, str]:
    """The base, and two versions on it that share a file and have one of their own."""
    place.commit({"a.txt": "a\n", "deep/b.txt": "b\n"})
    base, folder = await place.start(repository)
    made = []
    for attempt in (1, 2):
        _write(folder, f"only in {attempt}\n")
        ref = work_ref("t1", attempt)
        made.append((await place.snap(repository, folder, base, ref=ref)).commit)
    return base, made[0], made[1]


async def test_git_is_asked_what_is_there_and_not_its_files(
    repository: Repository, versions: tuple[str, str, str]
) -> None:
    """The owner may pack the repository by hand."""
    base, one, two = versions
    git("gc", "--quiet", "--prune=now", cwd=repository.git_dir)
    assert _loose(repository) == set()
    assert list((repository.git_dir / "refs").glob("work/*/*")) == []
    assert await repository.holds(base, one, two)
    assert await repository.kept() == [work_ref("t1", 1), work_ref("t1", 2)]
    await repository.drop(work_ref("t1", 1))
    assert await repository.kept() == [work_ref("t1", 2)]
    assert not await repository.holds(two, "9" * 40)
    tree = git("rev-parse", f"{two}^{{tree}}", cwd=repository.git_dir).decode().strip()
    # The last one leads to a commit. It is a name, and those can be moved.
    for no_commit in (tree, "main", "", f"{two}\n", work_ref("t1", 2)):
        assert not await repository.holds(no_commit)


async def test_asking_about_no_repository_does_not_make_one(repository: Repository) -> None:
    assert not await repository.holds("9" * 40) and await repository.kept() == []
    await repository.prune()
    assert not repository.git_dir.exists()


async def test_what_only_a_dropped_version_had_is_deleted(
    place: Place, repository: Repository, versions: tuple[str, str, str]
) -> None:
    base, one, two = versions
    before = _loose(repository)
    await _prune(repository)
    assert _loose(repository) == before  # both have a ref
    await repository.drop(work_ref("t1", 1))
    assert await repository.holds(one)
    await _prune(repository)
    # The commit, its folder and the one file. What the other one has too stays.
    assert not await repository.holds(one) and len(before - _loose(repository)) == 3
    _whole(repository)
    await repository.export(two, place.trees / "again")
    assert (place.trees / "again" / SHARED).read_text() == "in both\n"
    assert len(await repository.diff(base, two)) == 2


async def test_a_commit_that_others_stand_on_outlives_its_ref(
    place: Place, repository: Repository, versions: tuple[str, str, str]
) -> None:
    """The parent of a version, and the base once upstream has gone on."""
    base, one, _two = versions
    folder = place.trees / "t1-3"
    await repository.export(one, folder)
    (folder / OWN).write_text("on top\n")
    three = await place.snap(repository, folder, one, ref=work_ref("t1", 3))
    place.commit({"a.txt": "upstream went on\n"})
    await repository.fetch("main")
    await repository.drop(work_ref("t1", 1))
    await _prune(repository)
    assert await repository.holds(base, one, three.commit)
    assert len(await repository.diff(base, one)) == 2


async def test_what_is_younger_than_a_day_stays(
    repository: Repository, versions: tuple[str, str, str]
) -> None:
    """Else a git that outlived its gateway would take what the next one makes: it knows
    the refs of the moment it began, and deletes whatever else it finds later."""
    _base, one, _two = versions
    await repository.drop(work_ref("t1", 1))
    await repository.prune()
    assert await repository.holds(one)
    await _prune(repository)
    assert not await repository.holds(one)


async def test_a_deletion_has_a_limit_of_its_own(
    repository: Repository, versions: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk takes longer than any other step on this machine."""
    repository._local_timeout_s = 0.0
    await _prune(repository)
    monkeypatch.setattr(repository_module, "PRUNE_TIMEOUT_S", 0.0)
    with pytest.raises(RepositoryError, match="timed_out"):
        await repository.prune()


@pytest.mark.parametrize("cut", range(8))
async def test_a_deletion_that_was_cut_off_harms_nothing(
    place: Place, repository: Repository, versions: tuple[str, str, str], cut: int
) -> None:
    """git deletes one file after another, so any part of the three may be gone."""
    base, one, two = versions
    content = {path: path.read_bytes() for path in _loose(repository)}
    await repository.drop(work_ref("t1", 1))
    await _prune(repository)
    deleted = sorted(content.keys() - _loose(repository))
    assert len(deleted) == 3
    for index, path in enumerate(deleted):
        if cut >> index & 1:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content[path])

    _whole(repository)
    assert await repository.holds(two) and len(await repository.diff(base, two)) == 2
    # The same files once more: git uses what is there and writes what is not.
    folder = place.trees / "t1-3"
    await repository.export(two, folder)
    _write(folder, "only in 1\n")
    again = await place.snap(repository, folder, base, ref=work_ref("t1", 3))
    assert again.commit == one
    _whole(repository)
    # And the next deletion does the rest.
    await repository.drop(work_ref("t1", 3))
    await _prune(repository)
    assert _loose(repository) == content.keys() - set(deleted)


async def test_nothing_is_deleted_while_a_commit_is_made(
    place: Place, repository: Repository, versions: tuple[str, str, str]
) -> None:
    """What it is made of has no ref until its last step."""
    base, *_ = versions
    folder = place.trees / "t1-1"
    _write(folder, "a third one\n")
    real, pruning = repository._refuse_unreadable, []

    async def _meanwhile(entries: object) -> None:
        pruning.append(asyncio.create_task(_prune(repository)))
        await asyncio.wait(pruning, timeout=0.5)
        await real(entries)  # type: ignore[arg-type]

    repository._refuse_unreadable = _meanwhile  # type: ignore[method-assign]
    done = await place.snap(repository, folder, base, ref=work_ref("t1", 3))
    await pruning[0]
    assert await repository.holds(done.commit)
    _whole(repository)
