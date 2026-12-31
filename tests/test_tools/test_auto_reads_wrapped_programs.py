"""Auto reads the program behind flock, watch, xargs and the like, and words that may be one.

A deletion ran unasked behind a wrapper the reader did not know, as the
program ``xargs`` runs, or where a word filled in at run time could be a
``find`` action or a shell's ``-c``. Nothing here that deletes is executed: the
shell tool stops before a command it asks about.
"""

from __future__ import annotations

import os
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

#: ``unlink x`` or ``rm x``, behind each wrapper and its options.
WRAPPED: tuple[str, ...] = (
    "flock /tmp/l r''m x",
    "flock -xw 5 /tmp/l unlink x",
    "flock --timeout 5 /tmp/l unlink x",
    "flock /tmp/l -c 'r\"\"m x'",
    "flock 9 --command 'r\"\"m x'",
    "strace -f -e trace=file -o out r''m x",
    "strace -fo out unlink x",
    "watch 'r\"\"m x'",
    "watch -n 5 r''m x",
    "watch -xn 5 unlink x",
    "setarch x86_64 -R unlink x",
    "setarch -R unlink x",
    "setarch $(uname -m) -R unlink x",
    "linux32 unlink x",
    "prlimit --nofile=10 unlink x",
    "unshare -rm unlink x",
    "unshare --map-user 0 unlink x",
    "systemd-run --user -p A=b --unit x unlink x",
    "sudo -n true; timeout -vk 5 10 unlink x",
    # xargs' program is read like any other, with what it reads as arguments.
    "find . | xargs unlink",
    "find . -print0 | xargs -0n 1 unlink",
    "find . | xargs --max-a 1 srm",
    "find . | xargs env unlink",
    # A later word may be the text of a ``-c`` the first operand holds.
    'sh "$X" \'r""m x\'',
    "bash $X -c 'r\"\"m x'",
    'bash "$@" \'r""m x\'',
    "bash $X <<'E'\nr\"\"m x\nE",
    # A variable among the arguments does not hide the program.
    "watch \"r''m -f $F\"",
    'watch "ls $D; unlink $F"',
    'flock /tmp/l -c "cd $D && unlink $F"',
)

UNREADABLE: tuple[str, ...] = (
    "ls | xargs -I {} {} x",
    "ls | xargs -I% ./%",
    "ls | xargs -0iX X",
    'watch "$CMD"',
    'flock /tmp/l -c "$CMD"',
    "flock /tmp/l $CMD",
    "make x | setarch x86_64",
    "find . $X",
    'find . "$(cat opts)"',
    'find "$A" $B',
    'find "$A" "$B" $X',
    'find "$A" "$B" -type f "$X"',
    "find . -type f $X",
    "find . -type f $(cat opts)",
    'find "$@"',
    'find "${A[@]}" -name x',
    "find . -name x -$X",
    "find . -exec ls {} + $X",
    "find . -fprintf out %p $X",
    "fd foo src $X",
    # What ``watch`` and ``flock -c`` hand to sh: a variable that may be the program.
    "watch $CMD",
    'watch "$CMD x"',
    'watch "$DIR/run.sh"',
    "watch \"'$CMD' x\"",
    'watch "date; $CMD"',
    'watch "a$CMD x"',
    'watch "env $CMD"',
    'watch "sh -c $CMD"',
    "watch \"sh -c '$CMD'\"",
    'watch "find . $X"',
    'watch "ls $(cat f)"',
    'watch "ls \\\\$CMD"',
    'flock /tmp/l -c "cd x && $CMD"',
    'fd "$@"',
    "fd -$OPT rm",
    "fd --$X rm",
    'bash $X -c "$Y"',
)


@pytest.mark.parametrize("command", WRAPPED)
def test_a_deleting_program_behind_a_wrapper_asks(command: str) -> None:
    rule = irreversible_rule(command)
    assert rule is not None and rule != CANNOT_READ


@pytest.mark.parametrize("command", UNREADABLE)
def test_a_word_that_may_be_the_program_or_an_action_cannot_be_read(command: str) -> None:
    assert irreversible_rule(command) == CANNOT_READ


ORDINARY: tuple[str, ...] = (
    "flock /tmp/lk make",
    "flock -n 9 || exit 1",
    "flock -n /tmp/l -c 'make test'",
    'flock "$LOCK" ./deploy.sh "$ENV"',
    "strace -f -e trace=open -o out.txt ls",
    "strace -p 123",
    "strace -c python3 x.py",
    "watch -n 2 kubectl get pods",
    "watch 'ps aux | grep node'",
    "watch -x ls",
    'watch "ls $DIR"',
    "watch ls $DIR",
    "watch -n1 \"ls -la $DIR | grep '$P'\"",
    'watch "ls $HOME/x ~/y"',
    'watch -n 5 "kubectl get pods -n $NS"',
    'flock /tmp/l -c "cd $D && make"',
    "setarch $(uname -m) -R ./a.out",
    "prlimit --pid 123",
    "prlimit --nofile=1024 node server.js",
    "unshare --help",
    "unshare -r id",
    "systemd-run --user --unit x make",
    "find . -name '*.py' | xargs wc -l",
    "git ls-files | xargs -n1 grep -l foo",
    "ls | xargs -I {} echo {}",
    "ls | xargs -I {} cp {} out/",
    "ls | xargs -I {} sh -c 'echo {}'",
    "ls | xargs -0 -P4 -n 1 gzip",
    "xargs -a list.txt touch",
    "find \"$DIR\" -name '*.py'",
    'find $DIR -type f -name "$PAT"',
    'find "$A" "$B"',
    'find "$A" "$B" -name \'*.py\'',
    'find . "$X"',
    'fd foo "$A" "$B"',
    'find "$A/src" "$A/tests" -name \'*.py\'',
    'find -L "$DIR" -maxdepth "$N" -mtime -"$D"',
    'find . -newer "$REF" -size +"$S" -printf "$FMT"',
    "find . -name *.py",
    "find src/* -type f",
    r'find . \( -name "$A" -o -name "$B" \) -print',
    'find . -name "$A" -exec grep "$P" {} + -print',
    'fd "$PAT"',
    'fd "$PAT" "$DIR"',
    'fd -e "$EXT" . "$DIR"',
    "fd -e$EXT foo",
    "fd --extension=$EXT foo",
    'fd --type f --max-depth "$N" foo src',
    'fd -tf "$PAT" src -x wc -l "$Z"',
    'bash "$SCRIPT" --name x',
    'bash "$SCRIPT" "$ARG"',
    "bash \"$DIR/run.sh\" 'rm the old one; then go'",
    'sh "$@"',
    'bash x.sh -c "$Y"',
    # Overwrites its file as ``>`` does, which Auto does not ask about.
    "ls > out.txt",
    "find . -type f -fprint out.txt",
    "find . -type f -fprintf out.txt '%p' -print",
    "find . -fls out.txt",
)


@pytest.mark.parametrize("command", ORDINARY)
def test_ordinary_wrapped_commands_still_run(command: str) -> None:
    assert irreversible_rule(command) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")
@pytest.mark.parametrize(
    "command",
    [
        "printf 'build/out.o' | xargs unlink",
        "X=-delete; find build -type f $X",
        "X=-delete; find build $X",
        'X=-c; sh "$X" \'r""m --rec build\'',
        "flock l r''m --rec build",
    ],
)
async def test_a_hidden_deletion_asks_through_the_shell_tool(
    layout: dict[str, Path],  # noqa: F811
    command: str,
) -> None:
    ws = layout["workspace"]
    (ws / "build").mkdir(exist_ok=True)
    (ws / "build" / "out.o").write_text("x")
    with _as(AUTO, ws):
        out = await shell.exec_command(command, workdir=str(ws))
        if "command_not_read" in out:
            out = await shell.exec_command(command, workdir=str(ws))

    assert _asked(out), out
    assert (ws / "build" / "out.o").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")
async def test_ordinary_xargs_and_find_run_through_the_shell_tool(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    command = 'D=.; P=\'*.zzz\'; touch a.zzz; find "$D" -name "$P" | xargs echo found'
    with _as(AUTO, ws):
        out = await shell.exec_command(command, workdir=str(ws))

    assert "found ./a.zzz" in out, out


@pytest.mark.parametrize("option", ["-fprint", "-fprint0", "-fls", "-fprintf"])
def test_a_file_find_writes_is_a_write_target_as_a_redirect_is(option: str) -> None:
    """Workspace lockdown and the write deny list hold it to the same places."""
    assert shell._shell_write_targets("find . > /etc/x") == ["/etc/x"]
    assert shell._shell_write_targets(f"find . {option} /etc/x") == ["/etc/x"]
    assert shell._shell_write_targets(f"find . {option} /dev/null") == []
    assert shell._shell_write_targets(f"grep -e {option} notes") == []
