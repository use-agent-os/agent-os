"""Input to a running shell is decided by what the shell will run, across writes.

A background shell runs a line once it ends, unless the command on it is still
open: a quote, a heredoc, ``$(``, a backslash continuation. Input that closes it
is decided together with all of it, read by the same reader as the Auto check,
and a shell that may expand history asks before input that would. These drive
real ``sh``/``bash`` processes through ``process`` write and submit at Auto;
every file they touch is in the test's own workspace.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

from agentos.tools.builtin import shell
from tests.test_tools.test_permission_mode_gates import (  # noqa: F401
    AUTO,
    _as,
    _asked,
    layout,
)

pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("bash") is None, reason="needs a POSIX sh and bash"
)

#: Deletes the workspace's ``p`` directory, spelled so that a line which only
#: quotes it does not name ``rm``.
RM = 'r""m --rec ./p'


@pytest.fixture
def target(layout: dict[str, Path]) -> Path:  # noqa: F811
    """The directory :data:`RM` deletes, with a file in it."""
    path = layout["workspace"] / "p"
    path.mkdir()
    (path / "f").write_text("x\n")
    return path


async def _start(command: str, ws: Path) -> str:
    out = await shell.background_process(command, workdir=str(ws))
    assert not _asked(out), out
    return out.split("session_id=", 1)[1].split()[0]


async def _feed(sid: str, data: str) -> str:
    """``submit`` for input that ends a line, ``write`` for the rest."""
    if data.endswith("\n"):
        return await shell.process("submit", session_id=sid, data=data[:-1])
    return await shell.process("write", session_id=sid, data=data)


async def _session(ws: Path, start: str, writes: list[str]) -> list[str]:
    """Each write's result, up to the first one that asks."""
    sid = await _start(start, ws)
    results: list[str] = []
    try:
        for data in writes:
            results.append(await _feed(sid, data))
            if _asked(results[-1]):
                break
        await asyncio.sleep(0.4)
    finally:
        await shell.process("kill", session_id=sid)
    return results


ASKS = {
    "an open single quote closed by the next line": ("sh", ["echo 'a\n", "'; " + RM + " #'\n"]),
    "an open double quote closed by the next line": ("sh", ['echo "a\n', '"; ' + RM + ' #"\n']),
    "an open quote closed by the next line, under bash": (
        "bash",
        ["echo 'a\n", "'; " + RM + " #'\n"],
    ),
    "an open quote after other words": ("sh", ["echo a 'b\n", "c'; " + RM + " #\n"]),
    "an open quote on a line that starts a heredoc": (
        "sh",
        ["cat <<E; echo '\n", "E\n", "'; " + RM + " #'\n"],
    ),
    "an open quote before a carriage return": ("sh", ["echo 'x\r\n", "'; " + RM + "\n"]),
    "a backslash at the end of a comment after true": ("sh", ["true #\\\n", RM + "\n"]),
    "a backslash at the end of a comment after echo": ("sh", ["echo #\\\n", RM + "\n"]),
    "a quick substitution in an interactive bash": (
        "bash -i",
        ["true " + RM + "\n", "^true ^\n"],
    ),
    "a word designator in an interactive bash": ("bash -i", ["true " + RM + "\n", "!-1:1-$\n"]),
    "a quick substitution after history is switched on": (
        "bash",
        ["set -o history -H\n", "true " + RM + "\n", "^true ^\n"],
    ),
    "a word designator after history is switched on": (
        "bash",
        ["set -o history -H\n", "true " + RM + "\n", "!-1:1-$\n"],
    ),
    "an open quote written without its newline": ("sh", ["echo 'a", "\n'; " + RM + " #'\n"]),
}


@pytest.mark.parametrize(("start", "writes"), list(ASKS.values()), ids=list(ASKS))
async def test_input_the_shell_joins_with_what_came_before_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert _asked(results[-1]), results
    assert (target / "f").exists()


async def test_an_approval_for_a_closed_quote_shows_all_of_it(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "sh", ["echo 'a\n", "'; " + RM + " #'"])

    assert json.loads(results[-1])["command"] == "echo 'a\n'; " + RM + " #'"


async def test_a_backslash_continuation_still_joins_the_next_line(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "sh", ["echo a \\\n", "; " + RM + "\n"])

    assert _asked(results[-1]) and (target / "f").exists()


# ── Ordinary use is unchanged ────────────────────────────────────────────────

OWNER = {
    "commands one per line": (
        "sh",
        ["ls\n", "git status\n", "echo listed > done.txt\n"],
        "listed",
    ),
    "a function typed in parts": (
        "sh",
        ["greet() {\n", "  echo hi > done.txt\n", "}\n", "greet\n"],
        "hi",
    ),
    "a heredoc with a harmless body": (
        "sh",
        ["cat > done.txt <<'EOF'\n", "hello\n", "EOF\n"],
        "hello",
    ),
    "a quote closed on the next line": ("sh", ["echo 'a\n", "b' > done.txt\n"], "a\nb"),
    "a line written in parts": ("sh", ["echo par", "ts > done.txt\n"], "parts"),
    "a bang in a shell without history": ("sh", ["echo a!b > done.txt\n"], "a!b"),
    "an interactive bash given lines without history": (
        "bash -i",
        ["[ ! -d nothing ] && echo done! > done.txt\n"],
        "done!",
    ),
}


@pytest.mark.parametrize(("start", "writes", "body"), list(OWNER.values()), ids=list(OWNER))
async def test_ordinary_input_to_a_shell_does_not_ask(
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


async def test_input_the_shell_has_run_is_not_decided_again(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        sid = await _start("sh", ws)
        try:
            for data in ("echo 'a\n", "b'\n", "ls\n"):
                assert not _asked(await _feed(sid, data))
            assert shell._bg_sessions[sid].pending == ""
        finally:
            await shell.process("kill", session_id=sid)


# ── Foreground commands do not read the gateway's input ─────────────────────


@pytest.fixture
def gateway_stdin() -> object:
    """File descriptor 0 is a pipe holding a line, for the duration of the test."""
    read_end, write_end = os.pipe()
    os.write(write_end, b"gateway-input\n")
    os.close(write_end)
    saved = os.dup(0)
    os.dup2(read_end, 0)
    os.close(read_end)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        os.close(saved)


@pytest.mark.usefixtures("gateway_stdin")
async def test_a_foreground_command_starts_with_its_input_closed(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        out = await shell.exec_command("cat", workdir=str(ws), timeout=10)

    assert "gateway-input" not in out
    assert out.startswith("exit_code=0"), out
