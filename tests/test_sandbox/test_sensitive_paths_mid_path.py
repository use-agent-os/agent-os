"""A protected prefix inside a longer path is not that prefix.

The literal scan matched ``/dev`` wherever it appeared, so ``ls projects/dev``,
``ls ./dev`` and ``R=/repo; ls $R/dev`` all asked for approval as if they
touched the system's ``/dev``. A variable the command does not assign stays
conservative: unset, ``$R/dev`` is ``/dev``.

``$PWD`` is never unset in a shell that just started: it is the directory the
command runs in, so ``$PWD/dev`` is ``/dev`` only when that directory is the
root, or the command may have moved there.
"""

from __future__ import annotations

import pytest

from agentos.sandbox.sensitive_paths import sensitive_path_in_text


@pytest.mark.parametrize(
    "command",
    [
        "ls projects/dev",
        "ls ./dev/worktrees",
        "ls my-repo/dev/x",
        "R=/srv/repo; ls $R/dev",
        "R=/srv/repo; git -C $R worktree list; ls $R/dev 2>&1 | head",
        "R=/srv/repo; ls ${R}/dev/worktrees",
        'R=/srv/repo; ls "$R"/dev',
        "export R=/srv/repo && ls $R/etc/x",
        "cat >> notes.md <<'EOF'\nbranch `docs/dev23-x`, empty `agent-os/dev/worktrees/`\nEOF",
    ],
)
def test_protected_prefix_inside_a_longer_path_is_not_reported(command: str) -> None:
    assert sensitive_path_in_text(command, cwd="/srv") is None


@pytest.mark.parametrize(
    ("command", "marker"),
    [
        ("ls /dev/disk2", "/dev"),
        ("cat --file=/etc/passwd", "/etc"),
        ("ls ../dev", "/dev"),
        # Not assigned in the command: unset, it expands to nothing.
        ("ls $UNSET_AGENTOS_TEST_VAR/dev/disk2", "/dev"),
        ("ls ${UNSET_AGENTOS_TEST_VAR}/dev/disk2", "/dev"),
        # Used before it is assigned.
        ("ls $R/dev/disk2; R=/srv/repo", "/dev"),
        # Assigned a value that reaches the protected path anyway.
        ("R=; ls $R/dev/disk2", "/dev"),
        ("R=/; ls $R/dev/disk2", "/dev"),
    ],
)
def test_real_protected_paths_are_still_reported(command: str, marker: str) -> None:
    assert sensitive_path_in_text(command, cwd="/") == marker


@pytest.mark.parametrize(
    "command",
    [
        "ls $PWD/dev/worktrees",
        'ls "${PWD}/dev"',
        "W=$PWD/dev/worktrees/x; ls dev/worktrees",
        "cd /srv/repo/company; W=$PWD/dev/worktrees/x; git -C $W status --short",
        "cd sub/dir && ls $PWD/dev",
        "cd ./sub; ls $PWD/etc/x",
    ],
)
def test_a_path_under_the_working_directory_is_not_reported(command: str) -> None:
    assert sensitive_path_in_text(command, cwd="/srv/repo") is None


@pytest.mark.parametrize(
    "command",
    [
        # The command may have moved to the root, or anywhere.
        "cd /; ls $PWD/dev/disk2",
        "cd //; ls $PWD/dev/disk2",
        "cd /./; ls $PWD/dev/disk2",
        "cd ..; ls $PWD/dev/disk2",
        "cd /srv/repo/../..; ls $PWD/dev/disk2",
        "cd -; ls $PWD/dev/disk2",
        "cd; ls $PWD/dev/disk2",
        "cd $D; ls $PWD/dev/disk2",
        "cd ~; ls $PWD/dev/disk2",
        'cd "/"; ls $PWD/dev/disk2',
        "cd -P /srv/link; ls $PWD/dev/disk2",
        "(cd / && ls $PWD/dev/disk2)",
        "builtin cd /; ls $PWD/dev/disk2",
        "\\cd /; ls $PWD/dev/disk2",
        "c''d /; ls $PWD/dev/disk2",
        "c\\d /; ls $PWD/dev/disk2",
        'eval "c""d /"; ls $PWD/dev/disk2',
        "alias go='c''d /'; go; ls $PWD/dev/disk2",
        "pushd /; ls $PWD/dev/disk2",
        "popd; ls $PWD/dev/disk2",
        "chdir /; ls $PWD/dev/disk2",
        # The variable itself may hold something else.
        "PWD=/; ls $PWD/dev/disk2",
        "PWD=; ls $PWD/dev/disk2",
        "unset PWD; ls $PWD/dev/disk2",
        "read PWD < f; ls $PWD/dev/disk2",
        "ls ${PWD%/*}/dev/disk2",
    ],
)
def test_a_working_directory_that_may_be_the_root_is_still_reported(command: str) -> None:
    assert sensitive_path_in_text(command, cwd="/srv/repo") == "/dev"


@pytest.mark.parametrize("cwd", ["/", "//", None, "relative/dir"])
def test_an_unknown_or_root_working_directory_is_still_reported(cwd: str | None) -> None:
    assert sensitive_path_in_text("ls $PWD/dev/disk2", cwd=cwd) == "/dev"
