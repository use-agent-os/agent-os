"""Auto asks where a shell runs a subscript's text, or a text program runs a helper.

``read 'a[$(cmd)]'`` runs ``cmd``: the shell expands a subscript when it
evaluates the name or expression it is in, quoted or not. And ``sort``,
``man``, ``rg``, ``ag`` and ``ack`` only show text but run the program an option
names. The shell tool stops before a command it asks about.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agentos.permission_modes import irreversible_rule
from agentos.tools.builtin import shell
from tests.test_tools.test_permission_mode_gates import (  # noqa: F401
    AUTO,
    _as,
    _asked,
    layout,
)

CANNOT_READ = "cannot read what runs"
#: Text that makes the file ``ran``, where a subscript is evaluated.
RAN = "a[$(touch ran)]"

#: Run by bash 3.2 and by newer ones; the test below checks each one does.
EVALUATED: tuple[str, ...] = (
    f"read '{RAN}' <<< x",
    f"read -r -p '? ' '{RAN}' <<< x",
    f"[[ '{RAN}' -eq 1 ]]",
    f"[[ 1 -eq 1 && 0 -lt '{RAN}' ]]",
    f"(( '{RAN}' ))",
    f"(( 1 + '{RAN}' ))",
    f"(( 1 > '{RAN}' ))",
    f"echo $(( (1 + 2) * '{RAN}' ))",
    f"let '{RAN}'",
    f"a=(1); unset '{RAN}'",
    f"for ((i='{RAN}'; i<1; i++)); do :; done",
    "a=(['$(touch ran)']=1)",
    "a=(x ['$(touch ran)']=1)",
    f"declare '{RAN}=1'",
)
#: Run by some shells only: newer or older bash, ksh or zsh.
EVALUATED_ELSEWHERE: tuple[str, ...] = (
    "echo $(( a[\\$(touch ran)] ))",  # not by the bash of Ubuntu's CI image
    f"printf -v '{RAN}' x",
    f"printf '-v{RAN}' x",
    'read "a[\\$(touch ran)$X]" <<< x',
    f"test -v '{RAN}'",
    f"[ -v '{RAN}' ]",
    f"[[ -v '{RAN}' ]]",
    f"[[ -n x && -v '{RAN}' ]]",
    "test -v 'a[`touch ran`]'",
    "a['$(touch ran)']=1",
    f"[ '{RAN}' -eq 1 ]",
    f"print -v '{RAN}' x",
)


@pytest.mark.parametrize("command", EVALUATED + EVALUATED_ELSEWHERE)
def test_a_subscript_the_shell_evaluates_cannot_be_read(command: str) -> None:
    assert irreversible_rule(command) == CANNOT_READ


@pytest.mark.skipif(os.name != "posix" or shutil.which("bash") is None, reason="needs a POSIX bash")
@pytest.mark.parametrize("command", EVALUATED)
def test_bash_does_run_such_a_subscript(tmp_path: Path, command: str) -> None:
    """The forms above are real: each makes the file its subscript names."""
    subprocess.run(["bash", "-c", command], cwd=tmp_path, capture_output=True, check=False)
    assert (tmp_path / "ran").exists()


def test_a_subscript_already_in_a_variable_is_not_noticed() -> None:
    """The documented limit: ``read "$n"`` runs unasked, whatever ``n`` holds."""
    assert irreversible_rule('n=\'a[$\'; n="$n(touch ran)]"; read "$n" <<< x') is None


ORDINARY_SHELL: tuple[str, ...] = (
    "read -r line",
    "read -rp 'Name? ' name",
    'read -r -p "$prompt" answer',
    "while IFS= read -r line; do echo $line; done < f",
    "read 'a[1]' <<< x",
    'read "$V"',
    'read -r "$V" <<< x',
    'read "a[$i]" <<< x',
    'printf -v "$name" %s x',
    'test -v "$name"',
    "[[ -v map[$key] ]]",
    'read "answer?Continue with $x? "',
    "printf -v out '%s' \"$x\"",
    "printf -v 'a[1]' x",
    "printf '%s\\n' \"$x\"",
    "test -v HOME",
    "[[ -v HOME && -n $x ]]",
    '[ "$x" = -v ]',
    "[[ $x -eq 1 ]]",
    '[ "$n" -gt "$(wc -l < f)" ]',
    "[[ $(date +%H) -lt 12 ]]",
    "echo $((x + 1))",
    "(( i++ ))",
    "(( n = $(nproc) * 2 ))",
    "for ((i=0; i<3; i++)); do echo $i; done",
    "let i+=1",
    'unset "$name"',
    'unset "a[$i]"',
    "a=(one two); echo ${a[@]}",
    "declare -a a=(1 2)",
    # The text of a substitution where nothing evaluates it.
    "grep -n '$(' src/x.sh",
    "echo 'a[$(date)]'",
    "sed -n 's/a\\[$(x)\\]/b/p' f",
    "echo $((1 + 2)); grep '`x`' notes.md",
    "n=$((n+1)) && git commit -m 'use `foo` here'",
    "[[ $s == *'$('* ]]",
)


@pytest.mark.parametrize("command", ORDINARY_SHELL)
def test_ordinary_names_and_arithmetic_still_run(command: str) -> None:
    assert irreversible_rule(command) is None


HELPER_DELETES: tuple[str, ...] = (
    "sort --compress-program='r\"\"m' f",
    "sort --comp 'unlink' f",
    "man -P 'r\"\"m x;' ls",
    "man -kP unlink ls",
    "man --pager='r\"\"m' ls",
    "rg --pre 'r\"\"m' x",
    "rg --hostname-bin=unlink x",
    "ag --pager 'r\"\"m' x",
    "ack --pager=unlink x",
)
HELPER_UNREADABLE: tuple[str, ...] = (
    'sort --compress-program "$P" f',
    'man -P "$P" ls',
    "man -P sh ls",
    "man -P 'sh -c' ls",
    "man -H ls",
    "rg --pre=$P x",
    "rg --pre bash x",
)


@pytest.mark.parametrize("command", HELPER_DELETES)
def test_a_helper_that_deletes_asks(command: str) -> None:
    assert irreversible_rule(command) is not None


@pytest.mark.parametrize("command", HELPER_UNREADABLE)
def test_a_helper_filled_in_at_run_time_cannot_be_read(command: str) -> None:
    assert irreversible_rule(command) == CANNOT_READ


@pytest.mark.parametrize(
    "command",
    [
        "sort -u f",
        "sort --check f",
        "sort -k2 -t, f | uniq -c",
        "sort --compress-program=gzip big",
        "man ls",
        "man 3 printf",
        "man -k copy",
        "man -P cat ls",
        "man --pager='less -R' ls",
        "man -w ls",
        "rg pat src",
        "rg --pretty pat",
        "rg --pre-glob '*.pdf' --pre pdftotext pat",
        "rg -- --pre src",
        "rg 'unlink' --pre-glob x",
        "ag pat --pager 'less -R'",
        'rg "$PAT" src',
    ],
)
def test_ordinary_text_programs_still_run(command: str) -> None:
    assert irreversible_rule(command) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")
@pytest.mark.parametrize(
    "command",
    [
        "bash -c \"read 'a[\\$(touch ran)]' <<< x\"",
        "echo $(( 'a[$(touch ran)]' ))",
        "man -P 'touch ran;' ls >/dev/null; man -P 'r\"\"m --rec build;' ls",
    ],
)
async def test_nothing_of_it_runs_through_the_shell_tool(
    layout: dict[str, Path],  # noqa: F811
    command: str,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        out = await shell.exec_command(command, workdir=str(ws))
        if "command_not_read" in out:
            out = await shell.exec_command(command, workdir=str(ws))

    assert _asked(out), out
    assert not (ws / "ran").exists() and (ws / "build").is_dir()


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")
async def test_ordinary_arithmetic_and_sort_run_through_the_shell_tool(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    command = (
        "i=2; printf 'b\\na\\n' | sort | head -n $((i - 1)); [ $((i * 2)) -eq 4 ] && echo four"
    )
    with _as(AUTO, ws):
        out = await shell.exec_command(command, workdir=str(ws))

    assert "a\nfour" in out, out
