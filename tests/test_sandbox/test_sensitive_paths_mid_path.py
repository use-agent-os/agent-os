"""A protected prefix inside a longer path is not that prefix.

The literal scan matched ``/dev`` wherever it appeared, so ``ls projects/dev``,
``ls ./dev`` and ``R=/repo; ls $R/dev`` all asked for approval as if they
touched the system's ``/dev``. A variable the command does not assign stays
conservative: unset, ``$R/dev`` is ``/dev``.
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
