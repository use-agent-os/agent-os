"""The guard of ``tests/conftest.py`` that keeps git on this machine."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.work.repository import Repository
from tests import conftest
from tests.repository_guard import on_this_machine


async def test_a_repository_that_nobody_injected_is_refused_and_noticed(
    tmp_path: Path, _no_remote_repository: list[str]
) -> None:
    ordinary = Repository(tmp_path / "repos", "acme/site")
    for ask in (
        ordinary.default_branch(),
        ordinary.fetch("main"),
        ordinary._remote_commit("https://github.com/helper-bot/site.git", "refs/heads/x"),
    ):
        with pytest.raises(RuntimeError, match="not on this machine"):
            await ask
    # What makes the test fail that did not expect it. This one did.
    assert _no_remote_repository == ["https://github.com"] * 3
    _no_remote_repository.clear()


async def test_a_test_that_took_the_refusal_for_an_ordinary_error_fails_at_its_end(
    tmp_path: Path,
) -> None:
    guard = conftest._no_remote_repository.__wrapped__()
    next(guard)
    with pytest.raises(RuntimeError):
        await Repository(tmp_path / "repos", "acme/site").default_branch()
    with pytest.raises(pytest.fail.Exception, match=r"asked \['https://github.com'\]"):
        next(guard)
    guard = conftest._no_remote_repository.__wrapped__()
    next(guard)
    with pytest.raises(StopIteration):
        next(guard)


@pytest.mark.parametrize(
    ("address", "here"),
    [
        ("file:///tmp/remotes", True),
        ("http://127.0.0.1:8080", True),
        ("ext::sh -c touch% /tmp/ran", True),
        ("https://github.com", False),
        ("http://127.0.0.1.example.com", False),
        ("https://127.0.0.1@github.com", False),
        ("ssh://git@github.com", False),
        ("http://localhost:8080", False),
        ("git@github.com:acme", False),
        ("", False),
    ],
)
def test_what_counts_as_this_machine(address: str, here: bool) -> None:
    assert on_this_machine(address) is here
