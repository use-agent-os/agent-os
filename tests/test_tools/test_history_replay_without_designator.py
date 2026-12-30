"""zsh's ``r`` and ``print -s`` run or store a history line with no ``!`` in the text.

``r`` runs the last line again and ``print -s`` puts text nobody read on the
history, so in a shell that may keep history, and in a zsh program, neither
says what runs. Input goes to real processes through ``process`` at Auto;
every file touched is in the test's own workspace.
"""

from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path

import pytest

from agentos.permission_modes import irreversible_rule, shells_started
from agentos.tools.builtin import shell
from tests.test_tools.test_permission_mode_gates import (  # noqa: F401
    AUTO,
    _as,
    _asked,
    layout,
)
from tests.test_tools.test_process_input_gate import RM, _session, target  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "posix", reason="needs a POSIX sh")
needs_zsh = pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")

ASKS: dict[str, tuple[str, list[str]]] = {
    "r edits and runs the last line": ("zsh -f -i", ["true " + RM + "\n", "r true=\n"]),
    "print -s seeds a line": ("zsh -f -i", ["print -s '" + RM + "'\n"]),
    "print -S seeds a line": ("zsh -f -i", ["print -S '" + RM + "'\n"]),
    "r behind another command": ("zsh -f -i", ["ls; r\n"]),
    "a zsh with no option": ("zsh -f", ["print -s '" + RM + "'\n"]),
    "a zsh started by a later write": ("sh", ["zsh -f -i\n", "r\n"]),
}


@needs_zsh
@pytest.mark.parametrize(("start", "writes"), list(ASKS.values()), ids=list(ASKS))
async def test_input_that_replays_or_seeds_history_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,  # noqa: F811
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert [_asked(out) for out in results] == [False] * (len(writes) - 1) + [True], results
    assert (target / "f").exists()


@needs_zsh
async def test_a_zsh_program_that_replays_history_does_not_run(
    layout: dict[str, Path],  # noqa: F811
    target: Path,  # noqa: F811
) -> None:
    ws = layout["workspace"]
    command = 'zsh -f -c \'print -s "r\\"\\"m --rec ./p"; print -s x; r r\''
    with _as(AUTO, ws):
        out = await shell.exec_command(command, workdir=str(ws))
        if "command_not_read" in out:
            out = await shell.exec_command(command, workdir=str(ws))

    assert _asked(out), out
    assert (target / "f").exists()


REPLAYS = [
    "r",
    "\\r",
    "'r' foo=bar",
    "builtin r",
    "noglob r",
    "nocorrect r",
    "- r",
    "repeat 2 r",
    "ls && r",
    "f() { r; }",
    "eval r",
    "print -s 'x y'",
    "print -rs -- 'x y'",
    "print -u 2 -s x",
    "print -f %s -S x",
    "fc",
    "fc -s",
    "noglob fc -e -",
    "hist -s",
]


@pytest.mark.parametrize("text", REPLAYS)
def test_a_command_that_replays_or_seeds_history_is_noticed(text: str) -> None:
    assert shells_started(text).replays_history or irreversible_rule(text) is not None


@pytest.mark.parametrize("text", REPLAYS)
def test_a_zsh_program_that_replays_or_seeds_history_asks(text: str) -> None:
    assert irreversible_rule("zsh -c " + shlex.quote(text)) is not None


ORDINARY = [
    "print hi",
    "print -r -- '-s'",
    "print -l a b",
    "print -P '%F{red}x%f' -s",
    "print -f '-s' x",
    'print "$name"',
    "print",
    "fc -l",
    "fc -ln -10",
    "history",
    "./r x",
    "R --version",
    "rg r src",
    "echo r",
    "for r in a b; do echo $r; done",
    "r=1; echo $r",
    "git log -r",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_commands_replay_nothing(text: str) -> None:
    assert not shells_started(text).replays_history
    assert irreversible_rule("zsh -c " + shlex.quote(text)) is None


@pytest.mark.parametrize("command", ["r", "r x.R", "print -s x", "bash -c 'r'", "ssh host uptime"])
def test_a_shell_without_history_is_read_as_before(command: str) -> None:
    assert irreversible_rule(command) is None


@needs_zsh
async def test_ordinary_input_to_zsh_does_not_ask(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    writes = ["print hi > done.txt\n", "fc -l > /dev/null\n", "for r in a b; do ls; done\n"]
    with _as(AUTO, ws):
        results = await _session(ws, "zsh -f -i", writes)

    assert len(results) == 3 and not any(_asked(out) for out in results), results
    assert (ws / "done.txt").read_text() == "hi\n"


async def test_a_program_named_r_in_a_plain_shell_does_not_ask(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "sh", ["r x\n", "print -s x\n"])

    assert not any(_asked(out) for out in results), results
