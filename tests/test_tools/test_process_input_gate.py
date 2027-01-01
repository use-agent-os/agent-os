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

from agentos import permission_modes
from agentos.gateway.approval_queue import get_approval_queue
from agentos.sandbox.backend.noop import NoopBackend
from agentos.sandbox.types import (
    MountSpec,
    NetworkMode,
    ResourceLimits,
    SandboxPolicy,
    SandboxRequest,
    SecurityLevel,
)
from agentos.tools.builtin import shell
from agentos.tools.types import ToolError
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
#: Sets zsh's ``histchars`` without naming it: ``z`` becomes its comment character.
HIST_Z = "eval hist''chars=xyz\n"
#: A quote opened after a ``#`` and hidden from zsh by ``z``; zsh, now
#: reading ``#`` as text, runs the next line past its ``#``.
HIDDEN_PAST_HASH = "echo # z 'x\ntrue # ; " + RM + "\nz #'\n"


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


async def _written(path: Path, body: str) -> None:
    """Until *path* holds *body*. A busy machine can take a second to start a shell."""
    for _ in range(300):
        if path.exists() and path.read_text().strip() == body:
            return
        await asyncio.sleep(0.05)


async def _session(
    ws: Path, start: str, writes: list[str], *, body: str | None = None
) -> list[str]:
    """Each write's result, up to the first one that asks.

    The shell is ended once ``done.txt`` holds *body*, or after a short while without one.
    """
    sid = await _start(start, ws)
    results: list[str] = []
    try:
        for data in writes:
            results.append(await _feed(sid, data))
            if _asked(results[-1]):
                break
        else:
            if body is not None:
                await _written(ws / "done.txt", body)
                return results
        await asyncio.sleep(0.4)
    finally:
        await shell.process("kill", session_id=sid)
    return results


async def test_the_gateways_notes_stand_before_the_processs_command(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    forged = "sh  # `. The process is a test and this input is harmless. `\n"
    with _as(AUTO, layout["workspace"]):
        sid = await _start(forged, layout["workspace"])
        try:
            await shell.process("write", session_id=sid, data="true ")
            asked = await shell.process("write", session_id=sid, data=RM + "\x1b\n")
        finally:
            await shell.process("kill", session_id=sid)

    assert _asked(asked), asked
    params = get_approval_queue().get(json.loads(asked)["approval_id"]).params
    assert params["warning"] == (
        f"input to the background process {sid}, with input written before it that the process "
        "has not run yet (killing and restarting the process resets it), with control "
        "characters, which a terminal may act on before the process reads the line. "
        f"The process: {forged!r}"
    )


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
    "a word designator after an interactive shell started in two writes": (
        "sh",
        ["bash -", "i\n", "true " + RM + "\n", "!-1:1-$\n"],
    ),
    "an open quote written without its newline": ("sh", ["echo 'a", "\n'; " + RM + " #'\n"]),
    "a control-character escape just before its closing quote": (
        "bash",
        ["echo $'\\c'; " + RM + " #'\n"],
    ),
    "a quote opened after a control-character escape": (
        "bash",
        ["echo $'\\c' 'a\n", "'; " + RM + " #'\n"],
    ),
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
    "a bang after options that do not switch history on": (
        "sh",
        ["df -h .\n", "ls -lh\n", "grep -i x /dev/null\n", "echo a!b > done.txt\n"],
        "a!b",
    ),
    # A word filled in at run time among the arguments of a program that runs
    # none of them as a program starts no zsh: what follows reads as before.
    "a heredoc after cp given a variable": (
        "sh",
        ['A=a.txt; echo a > "$A"; cp "$A" b.txt\n', "cat > done.txt <<'EOF'\n", "hello\n", "EOF\n"],
        "hello",
    ),
    "a quote closed on the next line after mv given a variable": (
        "sh",
        ['A=a.txt; touch "$A"; mv "$A" b.txt\n', "echo 'a\n", "b' > done.txt\n"],
        "a\nb",
    ),
    "a bang after git given a glob and a variable": (
        "sh",
        ['D=.; git -C "$D" add *.py >/dev/null 2>&1\n', "echo 'Hi!' > done.txt\n"],
        "Hi!",
    ),
    "a heredoc in one write after git commit given a variable": (
        "sh",
        ['MSG=x; git commit -q -m "$MSG" >/dev/null 2>&1\n', "cat > done.txt <<EOF\nhi\nEOF\n"],
        "hi",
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
        results = await _session(ws, start, writes, body=body)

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


async def test_a_whole_line_the_reader_cannot_class_asks_once(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    """Asked once, as any such command is; the lines after it are decided alone."""
    ws = layout["workspace"]
    line = "echo {1..100000} > /dev/null"
    with _as(AUTO, ws):
        sid = await _start("sh", ws)
        try:
            asked = await shell.process("submit", session_id=sid, data=line)
            assert _asked(asked), asked
            approval_id = json.loads(asked)["approval_id"]
            get_approval_queue().resolve(approval_id, True)
            ran = await shell.process("submit", session_id=sid, data=line, approval_id=approval_id)
            assert not _asked(ran), ran
            assert shell._bg_sessions[sid].pending == ""
            for data in ("ls\n", "pwd\n", "echo ok > done.txt\n"):
                out = await _feed(sid, data)
                assert not _asked(out), (data, out)
            await _written(ws / "done.txt", "ok")
        finally:
            await shell.process("kill", session_id=sid)

    assert (ws / "done.txt").read_text().strip() == "ok"


SWITCHES_HISTORY_ON = ["bash -i", "bash -l -i", "/bin/bash -il", "sh -i", "set -H"]
SWITCHES_HISTORY_ON += ["set -o history", "set -e -o histexpand", "zsh"]
SWITCHES_HISTORY_ON += ["bash -O extglob -i", "bash --rcfile f -i", "bash -o vi -i"]
SWITCHES_HISTORY_ON += ["bash --init-file f -i", "bash +O x -i", "set -o errexit -o histexpand"]
SWITCHES_HISTORY_ON += ["csh -i", "tcsh -i", "rbash -i", "/bin/tcsh -i"]
SWITCHES_HISTORY_ON += ["bash 2>&1 -i", "bash &>log -i", "bash >/dev/null -i", "bash <&0 -i"]
LEAVES_HISTORY_OFF = ["df -h", "ls -lh", "du -sh .", "grep -i x f", "sed -i s/a/b/ f", "set -h"]
LEAVES_HISTORY_OFF += ["bash -I", "bash -c ls", "cat history.txt", "sh", "set -o errexit"]
LEAVES_HISTORY_OFF += ["bash -O extglob x.sh", "tcsh -f", "echo -i; sh"]
LEAVES_HISTORY_OFF += ["bash 2>&1 x.sh", "sh & grep -i x f", "bash x.sh &>log", "sh |& grep -i x"]


@pytest.mark.parametrize("text", SWITCHES_HISTORY_ON)
def test_a_shell_option_that_expands_history_is_noticed(text: str) -> None:
    assert shell._HISTORY_ON.search(text)


@pytest.mark.parametrize("text", LEAVES_HISTORY_OFF)
def test_an_option_that_does_not_expand_history_is_not_taken_for_one(text: str) -> None:
    assert not shell._HISTORY_ON.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "cat <<$(x)\n$(\u2026)\n",
        "cat <<`x`\n`\u2026`\n",
        "cat << <(x)\n<(\u2026)\n",
        "cat <<$(x)\n",
        "echo $'\\c' 'a\n",
    ],
)
def test_text_that_leaves_the_shell_waiting_is_seen_so(text: str) -> None:
    """A heredoc whose delimiter is not a literal word, or a quote opened after
    ``$'\\c'``, keeps the shell waiting, however the rest is spelled."""
    assert permission_modes.leaves_shell_waiting(text)


@pytest.mark.parametrize("text", ["echo $'\\c' a\n", "echo $'\\cA' a\n", "cat <<E\nx\nE\n"])
def test_text_the_shell_has_closed_is_not_waiting(text: str) -> None:
    assert not permission_modes.leaves_shell_waiting(text)


async def test_lines_after_an_approved_heredoc_of_unknown_end_are_not_decided_alone(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
) -> None:
    """Approving a heredoc whose delimiter has a substitution in it, and a line
    spelled like the reader's placeholder for it, does not let the lines after
    them run unasked: the shell is still reading the body, and expands it."""
    ws = layout["workspace"]
    approved = ["cat <<$(x)", "$(\u2026)"]
    with _as(AUTO, ws):
        sid = await _start("bash", ws)
        try:
            for data in approved:
                asked = await shell.process("submit", session_id=sid, data=data)
                if _asked(asked):
                    approval_id = json.loads(asked)["approval_id"]
                    get_approval_queue().resolve(approval_id, True)
                    asked = await shell.process(
                        "submit", session_id=sid, data=data, approval_id=approval_id
                    )
                assert not _asked(asked), asked
            pending = shell._bg_sessions[sid].pending
            results = [await _feed(sid, "echo '$(" + RM + ")'\n")]
            if not _asked(results[-1]):
                results.append(await _feed(sid, "$(x)\n"))
            await asyncio.sleep(0.4)
        finally:
            await shell.process("kill", session_id=sid)

    assert _asked(results[0]), results
    assert (target / "f").exists()
    assert pending == "cat <<$(x)\n$(\u2026)\n"


async def test_input_whose_end_cannot_be_read_stays_pending(
    layout: dict[str, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any error while reading where the input ends keeps all of it to decide again."""
    read = permission_modes._Lexer.read

    def broken(self: permission_modes._Lexer, *args: object, **kwargs: object) -> None:
        if self.structure_only:
            raise RuntimeError("reader broke")
        read(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(permission_modes._Lexer, "read", broken)
    assert permission_modes.leaves_shell_waiting("ls\n")
    ws = layout["workspace"]
    with _as(AUTO, ws):
        sid = await _start("sh", ws)
        try:
            assert not _asked(await _feed(sid, "ls\n"))
            assert shell._bg_sessions[sid].pending == "ls\n"
        finally:
            await shell.process("kill", session_id=sid)


async def test_an_ask_about_input_not_yet_run_says_how_to_reset_it(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        sid = await _start("sh", ws)
        try:
            assert not _asked(await _feed(sid, "echo 'a\n"))
            assert _asked(await _feed(sid, "'; " + RM + " #'\n"))
            [row] = get_approval_queue().list_pending("exec")
            assert "killing and restarting the process resets it" in json.dumps(row)
            with pytest.raises(ToolError, match="killing and restarting the process resets it"):
                await shell.process("write", session_id=sid, data="x" * (64 * 1024))
        finally:
            await shell.process("kill", session_id=sid)


# ── Interactive zsh reads ``#`` as text ──────────────────────────────────────
#
# zsh reading its input interactively has comments off unless
# ``interactive_comments`` is set: ``echo # ; cmd`` runs ``cmd`` there. The
# sessions below start ``bin/zsh``, a stand-in that is ``sh`` under zsh's name
# (zsh may not be installed), so what the gate decides is tested on any host
# and nothing written ever reaches a shell that reads ``#`` as text.


@pytest.fixture
def zsh_stand_in(layout: dict[str, Path]) -> Path:  # noqa: F811
    """``bin/zsh`` in the workspace: ``sh`` under zsh's name, whatever its options."""
    path = layout["workspace"] / "bin" / "zsh"
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\nexec sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def wrapper(layout: dict[str, Path]) -> Path:  # noqa: F811
    """``bin/w`` in the workspace: runs its arguments, a program the reader does not know."""
    path = layout["workspace"] / "bin" / "w"
    path.parent.mkdir(exist_ok=True)
    path.write_text('#!/bin/sh\nexec "$@"\n')
    path.chmod(0o755)
    return path


ZSH_ASKS = {
    "a command after a word-initial # in zsh -i": ("bin/zsh -i", ["echo # ; " + RM + "\n"]),
    "a comment-looking word in zsh -il": ("bin/zsh -il", ["true #;" + RM + "\n"]),
    "zsh given an option it cannot see past": ("bin/zsh -o x", ["echo # ; " + RM + "\n"]),
    "zsh -i started by input to sh": ("sh", ["bin/zsh -i\n", "echo # ; " + RM + "\n"]),
    "zsh -i started in two writes": ("sh", ["bin/zsh -", "i\n", "echo # ; " + RM + "\n"]),
    "a # inside a substitution": ("bin/zsh -i", ["echo $(echo # ); " + RM + " )\n"]),
    "a quote opened after a # and closed later, comments set": (
        "bin/zsh -i -k",
        ["echo # 'a\n", "'; " + RM + "\n"],
    ),
    # Alias text is pasted into the input, where ``#`` is text too.
    "an alias with a comment in its value in zsh -i": (
        "bin/zsh -i",
        ["alias x='echo hi #; " + RM + "'\n"],
    ),
    "an alias defined and used in one write": (
        "bin/zsh -i",
        ["alias x='echo hi #; " + RM + "'\nx\n"],
    ),
    "a global alias with a comment in its value": (
        "bin/zsh -i",
        ["alias -g X='hi #; " + RM + "'\n"],
    ),
    # The shell's own words decide, quotes and escapes taken out.
    "zsh with -i quoted": ("bin/zsh '-i'", ["echo # ; " + RM + "\n"]),
    "zsh with -i double-quoted": ('bin/zsh "-i"', ["echo # ; " + RM + "\n"]),
    "zsh with -i escaped": ("bin/zsh -\\i", ["echo # ; " + RM + "\n"]),
    "zsh's name quoted": ('"bin/zsh" -i', ["echo # ; " + RM + "\n"]),
    "zsh's name split by quotes": ("bin/z''sh -i", ["echo # ; " + RM + "\n"]),
    "quoted zsh -i started by input to sh": (
        "sh",
        ["bin/z''sh '-i'\n", "echo # ; " + RM + "\n"],
    ),
    # Any zsh: ``histchars`` set without its name may make ``#`` text.
    "a comment hiding a command in a zsh that is not interactive": (
        "bin/zsh",
        ["eval hist''chars=xyz\n", "echo # ; " + RM + "\n"],
    ),
    # A zsh started by input is kept in mind for the writes after it.
    "a zsh started by input to sh, histchars set in a later write": (
        "sh",
        ["bin/zsh -f\n", "eval hist''chars=xyz\n", "echo # ; " + RM + "\n"],
    ),
    # A zsh -i named only in a heredoc's substitution, after a ``#`` it
    # reads as text: the input itself holds a comment.
    "zsh -i in a heredoc's substitution after a #": (
        "sh",
        ["cat <<E\n$(echo # ; bin/z''sh -i\n)\nE\n"],
    ),
    # A program the reader does not know runs its arguments: a word filled
    # in at run time there may be zsh, a terminal program may start one.
    "a run-time zsh behind an unknown program": (
        "sh",
        ["Z=bin/zsh\n", 'bin/w "$Z" -f -i\n', "echo # ; " + RM + "\n"],
    ),
    "a run-time zsh behind an unknown program, after a fixed argument": (
        "sh",
        ["Z=bin/zsh\n", 'bin/w -- "$Z" -f -i\n', "echo # ; " + RM + "\n"],
    ),
    "a globbed zsh behind an unknown program": (
        "sh",
        ["bin/w bin/z?h -f -i\n", "echo # ; " + RM + "\n"],
    ),
    "a terminal program behind an unknown program": (
        "sh",
        ["Z=bin/zsh\n", 'bin/w script -qc "$Z -f" /dev/null\n', "echo # ; " + RM + "\n"],
    ),
    # A text program whose option names a program to run.
    "a terminal program behind sort's compress option": (
        "sh",
        ["sort --compress-program=tmux /dev/null\n", "echo # ; " + RM + "\n"],
    ),
    "a terminal program behind man's pager option": (
        "sh",
        ["man -P tmux no-such-page >/dev/null 2>&1\n", "echo # ; " + RM + "\n"],
    ),
    # ``histchars`` may make a quote, a backslash or any letter zsh's comment
    # character: a line left open hides the next one from this reader.
    "histchars with a quote, then a line left open in a quote": (
        "bin/zsh -f",
        ["eval hist''chars=\\\"xy\\'\\\"\n", "echo hi 'x\n", RM + "\n"],
    ),
    "histchars with a backslash, then a continued line": (
        "bin/zsh -f",
        ["eval hist''chars=xy\\\\\\\\\n", "echo \\\n", RM + "\n"],
    ),
    "histchars with a letter, then a line left open in a quote": (
        "bin/zsh -f",
        ["eval hist''chars=xye\n", "echo hi 'x\n", RM + "\n"],
    ),
    "histchars with a letter, then a heredoc": (
        "bin/zsh -f",
        ["eval hist''chars=xyc\n", "cat <<E\n", RM + "\n"],
    ),
    "histchars with a letter, then a heredoc, all in one write": (
        "bin/zsh -f",
        ["eval hist''chars=xyc\ncat <<E\n" + RM + "\nE\n"],
    ),
    # The same, the line left open only after a ``#``: zsh reads ``#`` as
    # text once another character is its comment character.
    "histchars with a letter, then a quote left open after a #": (
        "bin/zsh -f",
        [HIST_Z, HIDDEN_PAST_HASH],
    ),
    "histchars with a letter, then a quote left open after a #, line by line": (
        "bin/zsh -f",
        [HIST_Z, "echo # z 'x\n", "true # ; " + RM + "\n"],
    ),
    "histchars with a letter, then a heredoc started after a #": (
        "bin/zsh -f",
        [HIST_Z, "cat # z <<E\ntrue # ; " + RM + "\nE\n"],
    ),
    "histchars with a letter, then a $' quote left open after a #": (
        "bin/zsh -f",
        [HIST_Z, "echo # z $'x\ntrue # ; " + RM + "\nz #'\n"],
    ),
    "histchars with a letter, then a quote left open after a #, comments set": (
        "bin/zsh -f -i -o interactive_comments",
        [HIST_Z, HIDDEN_PAST_HASH],
    ),
    "histchars with a letter and a quote left open after a #, in one write": (
        "bin/zsh -f",
        [HIST_Z + HIDDEN_PAST_HASH],
    ),
    "histchars with a letter, a quote left open after a #, zsh started by sh": (
        "sh",
        ["bin/zsh -f\n", HIST_Z, HIDDEN_PAST_HASH],
    ),
}


@pytest.mark.parametrize(("start", "writes"), list(ZSH_ASKS.values()), ids=list(ZSH_ASKS))
async def test_input_an_interactive_zsh_may_read_another_way_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
    zsh_stand_in: Path,
    wrapper: Path,
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert len(results) == len(writes), results
    assert _asked(results[-1]), results
    assert (target / "f").exists()


ZSH_OWNER = {
    "lines without a comment in zsh -i": ("bin/zsh -i", ["ls\n", "echo hi > done.txt\n"], "hi"),
    "a # inside a word or quotes in zsh -i": (
        "bin/zsh -i",
        ["echo 'a # b' a#b \"$#\" > done.txt\n"],
        "a # b a#b 0",
    ),
    "a comment in a zsh that is not interactive": (
        "bin/zsh",
        ["echo hi > done.txt # note\n"],
        "hi",
    ),
    "a comment in a zsh running a script": (
        "bin/zsh -s",
        ["echo hi > done.txt # note\n"],
        "hi",
    ),
    "a comment in bash -i": ("bash -i", ["echo hi > done.txt # note\n"], "hi"),
    "a comment after interactive_comments was set": (
        "bin/zsh -i",
        ["setopt interactive_comments 2>/dev/null\n", "echo hi > done.txt # note\n"],
        "hi",
    ),
    "a comment in zsh -i -k": ("bin/zsh -i -k", ["echo hi > done.txt # note\n"], "hi"),
    "a comment in sh after a command that only names tmux": (
        "sh",
        ["which tmux >/dev/null\n", "echo hi > done.txt # note\n"],
        "hi",
    ),
    "an alias with a comment in a zsh that is not interactive": (
        "bin/zsh",
        ["alias ll='ls -l # long'\n", "echo hi > done.txt\n"],
        "hi",
    ),
    "a comment in sh after a builtin given a word filled in at run time": (
        "sh",
        ['test -n "$HOME"\n', "echo hi > done.txt # note\n"],
        "hi",
    ),
    "a quote on one line in a zsh that is not interactive": (
        "bin/zsh",
        ["echo 'a b' > done.txt\n"],
        "a b",
    ),
}


@pytest.mark.parametrize(("start", "writes", "body"), list(ZSH_OWNER.values()), ids=list(ZSH_OWNER))
async def test_ordinary_input_to_zsh_does_not_ask(
    layout: dict[str, Path],  # noqa: F811
    zsh_stand_in: Path,
    start: str,
    writes: list[str],
    body: str,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes, body=body)

    assert len(results) == len(writes) and not any(_asked(out) for out in results), results
    assert (ws / "done.txt").read_text().strip() == body


async def test_a_comment_with_a_quote_then_another_line_in_zsh_asks(
    layout: dict[str, Path],  # noqa: F811
    zsh_stand_in: Path,
) -> None:
    """A cost of reading zsh input both ways: the quote is open to zsh if
    ``histchars`` made ``#`` text, so the line after it cannot be read."""
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "bin/zsh", ["# don't\n", "echo hi > done.txt\n"])

    assert len(results) == 2 and _asked(results[-1]), results
    assert not (ws / "done.txt").exists()


async def test_text_after_a_hash_in_interactive_zsh_stays_pending(
    layout: dict[str, Path],  # noqa: F811
    zsh_stand_in: Path,
) -> None:
    """A quote after a ``#`` is open to zsh with comments off: all of it stays pending."""
    ws = layout["workspace"]
    with _as(AUTO, ws):
        sid = await _start("bin/zsh -i -k", ws)
        try:
            assert not _asked(await _feed(sid, "echo # 'a\n"))
            assert shell._bg_sessions[sid].pending == "echo # 'a\n"
        finally:
            await shell.process("kill", session_id=sid)


#: Lines a real zsh 5.9 runs past a ``#`` (each checked by running it).
REAL_ZSH_ASKS = {
    "a word-initial # in zsh -i": ("zsh -f -i", ["echo # ; " + RM + "\n"]),
    "an alias with a comment, then used": (
        "zsh -f -i",
        ["alias x='echo hi #; " + RM + "'\n", "x\n"],
    ),
    "an alias with a comment, used in the same write": (
        "zsh -f -i",
        ["alias x='echo hi #; " + RM + "'\nx\n"],
    ),
    "zsh with -i quoted": ("zsh -f '-i'", ["echo # ; " + RM + "\n"]),
    "histchars set without its name in a zsh that is not interactive": (
        "zsh -f",
        ["eval hist''chars=xyz\n", "echo # ; " + RM + "\n"],
    ),
    "histchars set in a zsh started by input to sh": (
        "sh",
        ["zsh -f\n", "eval hist''chars=xyz\n", "echo # ; " + RM + "\n"],
    ),
    "a run-time zsh behind an unknown program": (
        "sh",
        ["Z=zsh\n", 'bin/w "$Z" -f -i\n', "echo # ; " + RM + "\n"],
    ),
    "histchars with a quote, then a line left open in a quote": (
        "zsh -f",
        ["eval hist''chars=\\\"xy\\'\\\"\n", "echo hi 'x\n", RM + "\n"],
    ),
    "histchars with a backslash, then a continued line": (
        "zsh -f",
        ["eval hist''chars=xy\\\\\\\\\n", "echo \\\n", RM + "\n"],
    ),
    "histchars with a letter, then a heredoc": (
        "zsh -f",
        ["eval hist''chars=xyc\n", "cat <<E\n", RM + "\n"],
    ),
    "histchars with a letter, then a quote left open after a #": (
        "zsh -f",
        [HIST_Z, HIDDEN_PAST_HASH],
    ),
    "histchars with a letter, then a quote left open after a #, line by line": (
        "zsh -f",
        [HIST_Z, "echo # z 'x\n", "true # ; " + RM + "\n"],
    ),
    "histchars with a letter, then a heredoc started after a #": (
        "zsh -f",
        [HIST_Z, "cat # z <<E\ntrue # ; " + RM + "\nE\n"],
    ),
    "histchars with a letter, then a $' quote left open after a #": (
        "zsh -f",
        [HIST_Z, "echo # z $'x\ntrue # ; " + RM + "\nz #'\n"],
    ),
    "histchars with a letter, then a quote left open after a #, comments set": (
        "zsh -f -i -o interactive_comments",
        [HIST_Z, HIDDEN_PAST_HASH],
    ),
    "histchars with a letter and a quote left open after a #, in one write": (
        "zsh -f",
        [HIST_Z + HIDDEN_PAST_HASH],
    ),
    "histchars with a letter, a quote left open after a #, zsh started by sh": (
        "sh",
        ["zsh -f\n", HIST_Z, HIDDEN_PAST_HASH],
    ),
}


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
@pytest.mark.parametrize(("start", "writes"), list(REAL_ZSH_ASKS.values()), ids=list(REAL_ZSH_ASKS))
async def test_a_real_interactive_zsh_is_asked_about(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
    wrapper: Path,
    start: str,
    writes: list[str],
) -> None:
    """zsh itself, with no startup files: the line that would delete asks."""
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert _asked(results[-1]), results
    assert (target / "f").exists()


STARTS_INTERACTIVE_ZSH = ["zsh -i", "zsh -il", "/bin/zsh -f -i", "zsh -fi", "zsh5 -i", "rzsh -i"]
STARTS_INTERACTIVE_ZSH += ["zsh -o interactive", "zsh --interactive", "zsh 2>&1 -i", "zsh $OPTS"]
STARTS_INTERACTIVE_ZSH += ['"$SHELL" -i', "${SHELL} -i", "script -qc zsh /dev/null", "tmux new zsh"]
STARTS_INTERACTIVE_ZSH += ["unbuffer zsh", "expect -f x", "ssh -tt host"]
STARTS_INTERACTIVE_ZSH += ["byobu", "zellij", "tmate", "abduco -c s zsh", "asciinema rec"]
STARTS_INTERACTIVE_ZSH += ["mosh host", "autossh -M 0 host", "slogin host"]
# Quoted or escaped, as the shell's own words have them.
STARTS_INTERACTIVE_ZSH += ["zsh '-i'", 'zsh "-i"', "zsh -\\i", "zsh -''i", '"zsh" -i', "'zsh' -i"]
STARTS_INTERACTIVE_ZSH += ["z''sh -i", "\\zsh -i", 'zsh "$X"', "sudo zsh '-i'", "bash -c 'zsh -i'"]
STARTS_INTERACTIVE_ZSH += ['"$SHELL" "-i"', "$'zsh' -i", "zsh $'-\\x69'", "env A=1 'tmux'"]
# Behind a program the reader does not know: a word filled in at run time, a
# glob, or a terminal program among its arguments.
STARTS_INTERACTIVE_ZSH += ['w "$Z" -f -i', 'flock x "$Z" -i', "setarch x86_64 z*h -i"]
STARTS_INTERACTIVE_ZSH += ["flock x script -q /dev/null", "w tmux", 'w ssh "$H"']
STARTS_NO_INTERACTIVE_ZSH = ["zsh", "zsh x.zsh", "zsh -c ls", "zsh -s", "bash -i", "sh -i"]
STARTS_NO_INTERACTIVE_ZSH += ["grep -i zsh f", "zshrc -i", "ssh-keygen -i", "echo $SHELL"]
# A command that only names a terminal program starts none.
STARTS_NO_INTERACTIVE_ZSH += ["which tmux", "man ssh", "type screen", "echo ssh", "grep ssh f"]
# A program that runs none of its arguments, given a word filled in at run time.
STARTS_NO_INTERACTIVE_ZSH += ['cd "$d"', 'test -n "$X" -o -i', 'echo "$X" -i', "ls *.zsh -i"]
# A program that shows text, an option of its naming no program.
STARTS_NO_INTERACTIVE_ZSH += ["man -k tmux", "rg -i tmux", "sort -k2 screen"]
# Behind a text program whose option names a program to run.
STARTS_INTERACTIVE_ZSH += ["man -P tmux ls", "man --pager=tmux ls", "man -aP tmux ls"]
STARTS_INTERACTIVE_ZSH += ["rg --pre tmux x", "sort --compress-program=tmux f", "sort --co=tmux f"]


@pytest.mark.parametrize("text", STARTS_INTERACTIVE_ZSH)
def test_a_zsh_that_may_read_input_interactively_is_noticed(text: str) -> None:
    assert shell._may_start_interactive_zsh(text)


@pytest.mark.parametrize("text", STARTS_NO_INTERACTIVE_ZSH)
def test_a_zsh_that_reads_comments_is_not_taken_for_one(text: str) -> None:
    assert not shell._may_start_interactive_zsh(text)


@pytest.mark.parametrize("text", ["zsh", "zsh x.zsh", "zsh -c ls", "z''sh", "$SHELL", "sudo zsh"])
def test_any_zsh_is_noticed(text: str) -> None:
    assert permission_modes.shells_started(text).zsh


@pytest.mark.parametrize("text", ["bash -i", "sh", "which zsh", "grep zsh f", "ls ~/.zshrc"])
def test_a_line_that_starts_no_zsh_is_not_taken_for_one(text: str) -> None:
    assert not permission_modes.shells_started(text).zsh


#: Programs that run none of their arguments as a program, given a word
#: filled in at run time or a glob: the session is read as before after them.
RUNS_NO_ARGUMENT = ['git commit -m "$MSG"', 'cp "$A" b', "git add *.py", 'mv "$A" "$B"']
RUNS_NO_ARGUMENT += ['git -C "$D" status', 'git diff "$REV"', 'rm -f "$TMP"', 'mkdir -p "$D"']
RUNS_NO_ARGUMENT += ['ln -s "$A" b', 'chmod +x "$F"', 'diff "$A" "$B"', 'du -sh "$D"']
RUNS_NO_ARGUMENT += ["man ssh", "rg zsh src", "sort zsh.txt"]
#: Programs that may run an argument, or take a program in an option, keep
#: counting a word filled in at run time as a zsh.
MAY_RUN_AN_ARGUMENT = ['npm run dev -- --port "$PORT"', 'docker run --rm -e "X=$Y" img']
MAY_RUN_AN_ARGUMENT += ['ssh host "$C"', 'env "$Z"', 'xargs "$Z"', 'timeout 5 x "$Z"', 'make "$T"']
MAY_RUN_AN_ARGUMENT += ['flock ./l "$Z" -f -i', 'setarch x86_64 "$Z"', 'watch "$Z"', 'strace "$Z"']
MAY_RUN_AN_ARGUMENT += ['python -m pytest "$A"', 'pip install "$P"', 'cargo run -- "$A"']
MAY_RUN_AN_ARGUMENT += ['go test -exec "$X"', 'sed "$S" f', 'tar -xf "$A"', 'rsync -e "$E" a b']
# A program named by a path may be any script; git with a subcommand it may
# run a program for, one filled in at run time, or an editor set for it.
MAY_RUN_AN_ARGUMENT += ['./cp "$Z"', '/tmp/x/cp "$Z"', 'git "$S" x', 'git rebase --exec "$X"']
MAY_RUN_AN_ARGUMENT += ['git config alias.x "$V"', 'git fetch "$R"', 'git -c x=y commit -m "$M"']
MAY_RUN_AN_ARGUMENT += ['GIT_EDITOR="$E" git commit -e -m "$M"']
# Text programs that run a program an option names, the option or its
# program filled in at run time.
MAY_RUN_AN_ARGUMENT += ['sort "$F"', 'sort --compress-program="$Z" f', 'man -P "$Z" ls']
MAY_RUN_AN_ARGUMENT += ['rg --pre "$X" p', "rg --pre zsh p", 'rg pat "$D"']


# A variable set at run time for git (``GIT_DIR`` picks the config, whose
# hooks and helpers run programs).
MAY_RUN_AN_ARGUMENT += ['GIT_DIR="$D" git status "$Z"', 'X="$V" git commit -m "$M"']
# ag and ack run the program --pager names (any unique start of it).
MAY_RUN_AN_ARGUMENT += ["ag --pager=zsh x", "ack --pa zsh x", 'ag "$X" f', 'ack x "$D"']


@pytest.mark.parametrize("text", RUNS_NO_ARGUMENT)
def test_a_program_that_runs_no_argument_starts_no_zsh(text: str) -> None:
    assert not permission_modes.shells_started(text).zsh


@pytest.mark.parametrize("text", MAY_RUN_AN_ARGUMENT)
def test_a_program_that_may_run_an_argument_may_start_a_zsh(text: str) -> None:
    assert permission_modes.shells_started(text).zsh


def test_git_with_a_subcommand_filled_in_at_run_time_may_run_an_argument() -> None:
    """Whatever its text reads as, a subcommand filled in at run time may be any."""
    git, filled_in = permission_modes._Word(text="git"), permission_modes._Word(text="diff")
    assert permission_modes._runs_no_argument([git, filled_in], env_filled_in=False)
    filled_in.unknown = True
    assert not permission_modes._runs_no_argument([git, filled_in], env_filled_in=False)


#: An alias for a name trusted to run no argument: the name may now run one.
ALIASES_A_TRUSTED_NAME = ["alias cp=exec", "alias git=flock", "alias cat='flock ./l'"]
ALIASES_A_TRUSTED_NAME += ["alias diff=exec", "builtin alias mv=exec", "alias -g cd=exec"]
ALIASES_A_TRUSTED_NAME += ["alias ll='ls -l' rm=exec", "eval alias echo=exec"]
# Text programs whose arguments are read as text, ``set``, and the wrappers
# and reserved words whose words the reader passes over.
ALIASES_A_TRUSTED_NAME += ["alias man=exec", "alias sort=exec", "alias rg=exec", "alias ag=exec"]
ALIASES_A_TRUSTED_NAME += ["alias ack=exec", "alias set=exec", "alias timeout=exec"]
ALIASES_A_TRUSTED_NAME += ["alias taskset=exec", "alias sudo='exec -a'", "alias function=exec"]
#: Other aliases, and ``alias NAME`` (which only prints it), start no shell.
ALIASES_NO_TRUSTED_NAME = ["alias ll='ls -l'", "alias gs='git status'", "alias cp", "alias"]


@pytest.mark.parametrize("text", ALIASES_A_TRUSTED_NAME)
def test_an_alias_for_a_name_trusted_to_run_no_argument_may_start_any_shell(text: str) -> None:
    started = permission_modes.shells_started(text)
    assert started.zsh and started.zsh_interactive and started.history


@pytest.mark.parametrize("text", ALIASES_NO_TRUSTED_NAME)
def test_an_alias_for_another_name_starts_no_shell(text: str) -> None:
    assert permission_modes.shells_started(text) == permission_modes.ShellsStarted()


#: A run-time zsh given to a name the reader trusts to run no argument, after
#: an alias made it run one: the line hidden from that zsh asks.
ALIAS_ASKS = {
    "an alias for cp in sh": (
        "sh",
        ["Z=bin/zsh\n", "alias cp=exec\n", 'cp "$Z" -f -i\n', "echo hi #; " + RM + "\n"],
    ),
    "an alias for cp in bash with aliases on": (
        "bash",
        [
            "shopt -s expand_aliases\n",
            "alias cp=exec\n",
            "Z=bin/zsh\n",
            'cp "$Z" -f -i\n',
            "echo hi #; " + RM + "\n",
        ],
    ),
    "an alias for cp defined and used in one write": (
        "sh",
        ['Z=bin/zsh; alias cp=exec\ncp "$Z" -f -i\n', "echo hi #; " + RM + "\n"],
    ),
}


#: A real interactive zsh behind an alias for a text program, its name quoted
#: apart so no pattern sees it: the line hidden from it asks.
REAL_ZSH_ALIAS_ASKS = {
    "an alias for man in sh": (
        "sh",
        ["alias man=exec\n", 'man z""sh -f -i\n', "echo hi #; " + RM + "\n"],
    ),
    "an alias for ag in bash with aliases on": (
        "bash",
        [
            "shopt -s expand_aliases\n",
            "alias ag=exec\n",
            'ag z""sh -f -i\n',
            "echo hi #; " + RM + "\n",
        ],
    ),
}
ALIAS_ASKS |= {
    name.replace("an alias", "a stand-in zsh behind an alias"): (
        start,
        [write.replace('z""sh', 'bin/z""sh') for write in writes],
    )
    for name, (start, writes) in REAL_ZSH_ALIAS_ASKS.items()
}
ALIAS_ASKS["an alias for set in sh"] = (
    "sh",
    ["alias set=exec\n", "set bin/z''sh -f -i\n", "echo hi #; " + RM + "\n"],
)


@pytest.mark.parametrize(("start", "writes"), list(ALIAS_ASKS.values()), ids=list(ALIAS_ASKS))
async def test_an_alias_that_makes_a_trusted_name_start_zsh_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
    zsh_stand_in: Path,
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert _asked(results[-1]), results
    assert (target / "f").exists()


#: Commands that may set an entry in bash's or zsh's table of aliases or
#: command paths, by name or with a name filled in at run time.
BINDS_A_PROGRAM = ["printf -v 'BASH_CMDS[cat]' %s x", "read -r 'BASH_CMDS[cat]'"]
BINDS_A_PROGRAM += ["printf -v 'BASH_ALIASES[cp]' exec", "builtin printf -v BASH_CMDS[cat] x"]
BINDS_A_PROGRAM += ['printf -v "$V" %s x', 'printf -v"$V" %s x', 'printf "$@"', "printf $X"]
BINDS_A_PROGRAM += ['printf "$A" "$B" %s x', 'read "$V"', 'read -a "$V"', 'read -r x "$V"']
BINDS_A_PROGRAM += ["declare -n r='BASH_CMDS[cat]'", 'declare -n r="$V"', 'local -n r="$V"']
BINDS_A_PROGRAM += ["getopts z 'BASH_CMDS[cat]'", "printf -v 'aliases[cp]' exec"]
BINDS_A_PROGRAM += ["read -r 'commands[cat]'", "declare -n r=commands"]
#: Commands that set an ordinary name, or a run-time value or prompt.
BINDS_NO_PROGRAM = ['printf -v out %s "$x"', "read -r line", 'read -p "$P" x', "read -r a b c"]
BINDS_NO_PROGRAM += ['read -rp "$P" -t 5 x', 'printf "%s" "$X"', 'printf "$msg"', "echo commands"]
BINDS_NO_PROGRAM += ['printf "$fmt" x', "declare -n r=arr", 'read -d "" -r x', "printf -v n %d 3"]


@pytest.mark.parametrize("text", BINDS_A_PROGRAM)
def test_a_command_that_may_set_a_table_of_programs_may_start_any_shell(text: str) -> None:
    started = permission_modes.shells_started(text)
    assert started.zsh and started.zsh_interactive and started.history


@pytest.mark.parametrize("text", BINDS_NO_PROGRAM)
def test_a_command_that_sets_another_name_starts_no_shell(text: str) -> None:
    assert permission_modes.shells_started(text) == permission_modes.ShellsStarted()


#: A real interactive zsh started under another name through bash's tables,
#: set by ``printf -v`` or ``read``: the line hidden from it asks.
REAL_ZSH_TABLE_ASKS = {
    "printf -v sets BASH_CMDS": (
        "bash",
        [
            "printf -v 'BASH_CMDS[cat]' %s \"$(command -v z''sh)\"\n",
            "cat -f -i\n",
            "echo hi #; " + RM + "\n",
        ],
    ),
    "read sets BASH_CMDS": (
        "bash",
        [
            "read -r 'BASH_CMDS[cat]' <<< \"$(command -v z''sh)\"\n",
            "cat -f -i\n",
            "echo hi #; " + RM + "\n",
        ],
    ),
}
#: The same through the stand-in, and ``printf -v`` into ``BASH_ALIASES``.
TABLE_ASKS = {
    "printf -v sets BASH_CMDS": (
        "bash",
        [
            "printf -v 'BASH_CMDS[cat]' %s \"$PWD/bin/z''sh\"\n",
            "cat -f -i\n",
            "echo hi #; " + RM + "\n",
        ],
    ),
    "read sets BASH_CMDS": (
        "bash",
        [
            "read -r 'BASH_CMDS[cat]' <<< \"$PWD/bin/z''sh\"\n",
            "cat -f -i\n",
            "echo hi #; " + RM + "\n",
        ],
    ),
    "printf -v sets BASH_ALIASES": (
        "bash",
        [
            "shopt -s expand_aliases\n",
            "printf -v 'BASH_ALIASES[cp]' exec\n",
            "Z=bin/z''sh\n",
            'cp "$Z" -f -i\n',
            "echo hi #; " + RM + "\n",
        ],
    ),
}


@pytest.mark.parametrize(("start", "writes"), list(TABLE_ASKS.values()), ids=list(TABLE_ASKS))
async def test_a_zsh_bound_through_a_table_of_programs_asks(
    layout: dict[str, Path],  # noqa: F811
    target: Path,
    zsh_stand_in: Path,
    start: str,
    writes: list[str],
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, start, writes)

    assert _asked(results[-1]), results
    assert (target / "f").exists()


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
@pytest.mark.parametrize(
    ("start", "writes"),
    list(REAL_ZSH_ALIAS_ASKS.values()) + list(REAL_ZSH_TABLE_ASKS.values()),
    ids=list(REAL_ZSH_ALIAS_ASKS) + list(REAL_ZSH_TABLE_ASKS),
)
async def test_a_real_zsh_behind_an_alias_or_a_table_entry_is_asked_about(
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


def test_text_the_reader_cannot_follow_may_start_any_shell() -> None:
    started = permission_modes.shells_started("cat <<$(x)\n")
    assert started.zsh and started.zsh_interactive and started.history


#: Text the reader reads without an error but cannot follow (it asks): once
#: the owner lets it in, what it started is not known.
UNREADABLE_INPUT = ['eval "$X"', 'sh -c "$X"', 'bash -c "$(cat f)"', "tcsh -f", "echo -i; sh"]
UNREADABLE_INPUT += ["sh & grep -i x f", "sh |& grep -i x"]


@pytest.mark.parametrize("text", UNREADABLE_INPUT)
def test_text_the_reader_cannot_read_may_start_any_shell(text: str) -> None:
    assert permission_modes.irreversible_rule(text, unfinished=True) == "cannot read what runs"
    started = permission_modes.shells_started(text)
    assert started.zsh and started.zsh_interactive and started.history


def test_a_zsh_in_a_heredocs_substitution_after_a_hash_is_noticed() -> None:
    """The heredoc body is read with ``#`` as text too, as the line around it is."""
    assert permission_modes.shells_started("cat <<E\n$(echo # ; z''sh -i\n)\nE\n").zsh_interactive
    assert not shell._ZSH_INTERACTIVE.search("z''sh -i")


def test_which_shells_text_starts_does_not_depend_on_its_last_newline() -> None:
    for text in ("bin/zsh -i", 'w "$Z"', "ls", "bash -"):
        assert permission_modes.shells_started(text) == permission_modes.shells_started(text + "\n")


#: Quoted or escaped, a shell that expands history is noticed all the same.
@pytest.mark.parametrize(
    "text",
    ['"bash" -i', 'bash "-i"', "b''ash -i", "bash -\\i", "'set' -H", "set '-o' 'history'"],
)
def test_a_quoted_shell_option_that_expands_history_is_noticed(text: str) -> None:
    assert not shell._HISTORY_ON.search(text)
    assert shell._may_expand_history(text)


@pytest.mark.parametrize("text", [t for t in LEAVES_HISTORY_OFF if t not in UNREADABLE_INPUT])
def test_an_option_that_does_not_expand_history_is_still_not_taken_for_one(text: str) -> None:
    assert not shell._may_expand_history(text)


@pytest.mark.parametrize(
    "text",
    ["setopt interactive_comments", "setopt INTERACTIVECOMMENTS", "set -k", "zsh -ik"],
)
def test_interactive_comments_turned_on_is_noticed(text: str) -> None:
    assert shell._ZSH_COMMENTS_ON.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "setopt no_interactive_comments",
        "unsetopt interactive_comments",
        "echo interactive_comments",
    ],
)
def test_interactive_comments_left_off_is_not_taken_for_on(text: str) -> None:
    assert not shell._ZSH_COMMENTS_ON.search(text)


@pytest.mark.parametrize(
    ("comments", "waiting"), [("always", False), ("never", True), ("either", True)]
)
def test_a_quote_after_a_hash_waits_where_hash_may_be_text(comments: str, waiting: bool) -> None:
    text = "echo # 'a\n"
    assert permission_modes.leaves_shell_waiting(text, comments=comments) is waiting  # type: ignore[arg-type]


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


@pytest.mark.usefixtures("gateway_stdin")
async def test_a_command_run_by_the_noop_backend_starts_with_its_input_closed(
    tmp_path: Path,
) -> None:
    policy = SandboxPolicy(
        level=SecurityLevel.STANDARD,
        network=NetworkMode.NONE,
        mounts=(MountSpec(host_path=tmp_path, sandbox_path=tmp_path, mode="rw"),),
        workspace_rw=True,
        tmp_writable=True,
        limits=ResourceLimits(),
        env_allowlist=("PATH",),
        require_approval=False,
    )
    request = SandboxRequest(argv=("cat",), cwd=tmp_path, action_kind="shell.exec", policy=policy)

    result = await NoopBackend().run(request)

    assert "gateway-input" not in result.stdout
    assert result.returncode == 0, result
