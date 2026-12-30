"""Input to a bash that may be interactive is read with ``#`` as a comment and as text.

``shopt -u interactive_comments`` (or a startup file) makes an interactive bash
read ``#`` as text, so what follows it on the line runs. These drive real
``bash`` processes through ``process`` at Auto; every file they touch is in the
test's own workspace.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from agentos.permission_modes import irreversible_rule, leaves_shell_waiting
from tests.test_tools.test_permission_mode_gates import (  # noqa: F401
    AUTO,
    _as,
    _asked,
    layout,
)
from tests.test_tools.test_process_input_gate import RM, _session, target  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("bash") is None, reason="needs a POSIX sh and bash"
)

OFF = "shopt -u interactive_comments\n"
INTERACTIVE = "bash --norc -i"

ASKS: dict[str, tuple[str, list[str]]] = {
    "a command after a hash": (INTERACTIVE, [OFF, "true # ; " + RM + "\n"]),
    "a command after a hash, in one write": (INTERACTIVE, [OFF + "true # ; " + RM + "\n"]),
    "a hash that starts the line": (INTERACTIVE, [OFF, "# ; " + RM + "\n"]),
    "eval text": (INTERACTIVE, [OFF, "eval 'true # ; " + RM + "'\n"]),
    "a bash made interactive by a later write": (
        "bash",
        [INTERACTIVE + "\n", OFF, "true # ; " + RM + "\n"],
    ),
    "a shell with its options quoted": ("bash --norc '-i'", [OFF, "true # ; " + RM + "\n"]),
    "a quote opened after a hash": (INTERACTIVE, [OFF, "echo # 'a\n", "'; " + RM + "\n"]),
    # The comment is skipped, the setting goes off, and the next ``#`` is text.
    "comments turned off between two hashes": (
        INTERACTIVE,
        ["true # '\n", OFF, "true # ; " + RM + "\n"],
    ),
    "comments turned off between two hashes, by a backslash": (
        INTERACTIVE,
        ["true # \\\n" + OFF + "true # ; " + RM + "\n"],
    ),
}


@pytest.mark.parametrize(("start", "writes"), list(ASKS.values()), ids=list(ASKS))
async def test_text_an_interactive_bash_may_run_after_a_hash_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,  # noqa: F811
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert _asked(results[-1]), results
    assert (target / "f").exists()


ORDINARY: dict[str, tuple[str, list[str], str]] = {
    "a comment": (INTERACTIVE, ["echo hi > done.txt # note\n"], "hi"),
    "a line of comment": (INTERACTIVE, ["# build it\n", "echo hi > done.txt\n"], "hi"),
    "a comment with an apostrophe, then more lines": (
        INTERACTIVE,
        ["# don't stop\n", "ls\n", "echo hi > done.txt\n"],
        "hi",
    ),
    "several comments": (
        INTERACTIVE,
        ["# one\necho a > done.txt\n# two\necho b >> done.txt # three\n"],
        "a\nb",
    ),
    "a hash inside a word": (INTERACTIVE, ["echo a#b > done.txt\n"], "a#b"),
    "a heredoc with a hash in it": (
        INTERACTIVE,
        ["cat > done.txt <<'EOF'\n", "# it's a title\n", "EOF\n"],
        "# it's a title",
    ),
    "a quote across lines": (INTERACTIVE, ["echo 'a\n", "b' > done.txt # note\n"], "a\nb"),
    # A bash that is not interactive reads a comment as one whatever is set.
    "a command after a hash in a plain bash": (
        "bash",
        ["echo hi > done.txt # ; " + RM + "\n"],
        "hi",
    ),
    "comments with apostrophes in a plain bash": (
        "bash",
        ["# don't\n", "# can't\n", "echo hi > done.txt # won't\n"],
        "hi",
    ),
}


@pytest.mark.parametrize(("start", "writes", "body"), list(ORDINARY.values()), ids=list(ORDINARY))
async def test_ordinary_input_with_a_hash_does_not_ask(
    layout: dict[str, Path],  # noqa: F811
    start: str,
    writes: list[str],
    body: str,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert len(results) == len(writes) and not any(_asked(out) for out in results), results
    assert (ws / "done.txt").read_text().strip() == body


@pytest.mark.parametrize(
    "command",
    [
        "bash --norc -ic 'shopt -u interactive_comments\ntrue # ; r\"\"m --rec p'",
        "bash --norc +O interactive_comments -ic 'true # ; r\"\"m --rec p'",
        "bash -i <<'E'\nshopt -u interactive_comments\ntrue # ; r\"\"m --rec p\nE",
        "bash -$OPT <<'E'\ntrue # ; r\"\"m --rec p\nE",
    ],
)
def test_the_program_of_an_interactive_bash_is_read_both_ways(command: str) -> None:
    assert irreversible_rule(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "bash -ic 'nvm use 20 # the default'",
        "bash -lic 'make test'",
        "bash -c 'true # ; r\"\"m --rec p'",
        "bash -euo pipefail <<'E'\n# don't\nmake # it's built\nE",
        "bash -i script.sh",
    ],
)
def test_ordinary_bash_programs_with_comments_still_run(command: str) -> None:
    assert irreversible_rule(command) is None


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("true # '\nshopt -u x\ntrue # ok\n", True),
        ("true # $(\nshopt -u x\ntrue # ok\n", True),
        ("true # <<E\nshopt -u x\ntrue # ok\n", True),
        ("echo $(true # )\n)\ntrue # ok\n", True),
        ("cat <<E\n$(true # )\n)\nE\ntrue # ok\n", True),
        ("true # '\nshopt -u x\ntrue\n", False),
        ("true # a\nshopt -u x\ntrue # b\n", False),
        ("echo $(true # a\n)\ntrue # b\n", False),
    ],
)
def test_a_hash_that_moves_where_later_lines_start(text: str, asks: bool) -> None:
    """Read half as comments and half as text, such lines are covered by neither whole reading."""
    assert (irreversible_rule(text, unfinished=True, comments="bash") is not None) is asks


def test_a_quote_after_a_hash_is_waited_for() -> None:
    assert leaves_shell_waiting("echo # don't\n", comments="bash")
    assert not leaves_shell_waiting("echo # do not\n", comments="bash")
