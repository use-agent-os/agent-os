"""The shapes of command a long review session sends, and what Auto does with each.

One owner's Auto sessions (an agent reviewing pull requests in worktrees, and
its subagents) raised 33 approval prompts in an evening. Nearly all were for
ordinary test, lint and ``git`` commands written in a handful of recurring
shapes; one was for a command that cannot be undone. These are those shapes,
with every path, number and name replaced.

They fall three ways:

* read: the program is spelled where it runs, and nothing asks;
* sent back: the program is hidden behind a variable or a function, so the
  agent is told to spell it out (``test_auto_sends_back_unread_command.py``),
  and the command spelled out reads;
* asks: the command names something that cannot be undone.
"""

from __future__ import annotations

import pytest

from agentos.permission_modes import (
    ActionClass,
    PermissionMode,
    Verdict,
    cannot_read_command,
    classify_command,
    decide,
    irreversible_rule,
    unread_program,
)

CANNOT_READ = "cannot read what runs"
AUTO = PermissionMode.AUTO


def _verdict(command: str) -> Verdict:
    return decide(classify_command(command, warned=False, mode=AUTO), AUTO)


#: The program of every command is written where it runs.
READ = {
    "poll until a run leaves the queue": (
        "for i in $(seq 1 50); do r=$(gh run list --branch main --json name,status "
        '--jq \'[.[]|"\\(.name):\\(.status)"]|join(" ; ")\'); '
        'case "$r" in ""|*in_progress*|*queued*|*pending*) sleep 15;; *) break;; esac; '
        'done; echo "$r"'
    ),
    "comment on each issue that has none yet": (
        "cd /srv/company; R=example/repo\n"
        "for p in 11:21 12:22 13:23; do i=${p%%:*}; pr=${p##*:}\n"
        " out=$(gh issue view $i -R $R --json state --jq .state)\n"
        ' echo "$i before: $out"\n'
        ' case "$out" in "OPEN 0"*) gh issue comment $i -R $R --body-file $i.md;; '
        '*) echo "SKIP $i";; esac\n'
        "done\n"
        "echo == verify"
    ),
    "the checkout's own interpreter, by its directory": (
        "W=/srv/company/dev/worktrees/review; cd $W && "
        "$W/.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_gateway 2>&1 | tail -5; "
        "$W/.venv/bin/ruff check src tests | tail -3"
    ),
    "a clean environment written out on the command": (
        "W=/srv/company/dev/worktrees/review; D=/srv/company/dev/runs/review; cd $W; "
        "export TMPDIR=$W/node_modules/.cache/tmp\n"
        'env -i PATH="$PATH" HOME="$HOME" TMPDIR="$TMPDIR" PYTHONPATH="$W/tests:$W" '
        '.venv/bin/pytest -q --rootdir "$W" $D/test_probe.py > $D/head.log 2>&1; '
        "mkdir -p $TMPDIR/base; git archive origin/main src tests | tar -x -C $TMPDIR/base"
    ),
    "a function whose program is written in its body": (
        "W=/srv/company/dev/worktrees/review; D=/srv/company/dev/runs/review; cd $W; "
        "export TMPDIR=$W/node_modules/.cache/tmp; B=$TMPDIR/base\n"
        'run(){ env -i PATH="$PATH" HOME="$HOME" TMPDIR="$TMPDIR" PYTHONPATH="$1/src:$1" '
        '$W/.venv/bin/pytest -q --rootdir "$1" $D/test_probe.py > $D/$2.log 2>&1; }\n'
        "run $W head; cd $B; run $B main; cd $D\n"
        'for f in head main; do echo "## $f"; grep -E "^(PASSED|FAILED)" $f.log | cut -c1-200; '
        "done > summary.txt"
    ),
    "a file named after each one read": (
        "mkdir -p /tmp/audit/main; cd /srv/company/checkout; "
        "for s in aaa111 bbb222; do git diff --stat=160 $s^1 $s > /tmp/audit/$s.stat; done; "
        "for f in src/pkg/a.py src/pkg/b.py; do "
        "git show origin/main:$f > /tmp/audit/main/$(basename $f); done"
    ),
    "a file named by a pipeline": (
        "cd /srv/company/checkout; for f in gateway/a.py gateway/rpc/b.py; do "
        "git show origin/main:src/pkg/$f > /tmp/audit/main/$(echo $f|tr / _) 2>/tmp/audit/err; "
        "done; wc -l /tmp/audit/main/*"
    ),
}


@pytest.mark.parametrize("command", list(READ.values()), ids=list(READ))
def test_a_command_that_spells_its_programs_runs_unasked(command: str) -> None:
    assert irreversible_rule(command) is None, command
    assert _verdict(command) is Verdict.ALLOW


#: The program is whatever a variable, an array or a function's arguments
#: hold when the command runs: (the command, the word that hides it, the
#: same thing with each program written out).
SENT_BACK = {
    "a clean environment kept in a variable": (
        'E="env -i PATH=$PATH HOME=$HOME LANG=en_US.UTF-8"; '
        "$E npx vitest run src/web 2>&1 | tail -40",
        "$E",
        'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 npx vitest run src/web 2>&1 | tail -40',
    ),
    "a clean environment kept in an array": (
        'S=$(mktemp -d); mkdir -p $S/home; R=(env -i PATH="$PATH" HOME=$S/home TMPDIR=$S); '
        '$R .venv/bin/tool nodes --help 2>&1 | tail -22; echo "exit $?"',
        "$R",
        "S=$(mktemp -d); mkdir -p $S/home; "
        'env -i PATH="$PATH" HOME=$S/home TMPDIR=$S .venv/bin/tool nodes --help 2>&1 | tail -22; '
        'echo "exit $?"',
    ),
    "a variable split the zsh way": (
        'E="env -i PATH=$PATH HOME=$HOME LANG=en_US.UTF-8"; ${=E} npx tsc --noEmit; '
        "echo tsc=$?; ${=E} npx eslint src | tail -5",
        None,
        'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 npx tsc --noEmit; echo tsc=$?; '
        'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 npx eslint src | tail -5',
    ),
    "a function that runs its arguments": (
        'cd /srv/company/checkout/frontend && e(){ env -i PATH="$PATH" HOME="$HOME" '
        'LANG=en_US.UTF-8 "$@"; }; e npx tsc --noEmit; echo tsc=$?; '
        "e npx eslint src > /tmp/review/eslint.txt 2>&1; echo eslint=$?",
        "$@",
        "cd /srv/company/checkout/frontend && "
        'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 npx tsc --noEmit; echo tsc=$?; '
        'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 npx eslint src '
        "> /tmp/review/eslint.txt 2>&1; echo eslint=$?",
    ),
    "a list of files split the zsh way": (
        "cd /srv/company/checkout; "
        "A=$(git ls-files tests | grep -iE 'architect|layer' | tr '\\n' ' '); "
        'env -i PATH="$PATH" HOME=/tmp/review/home .venv/bin/python -m pytest -q '
        "tests/test_gateway ${=A} > /tmp/review/suite.log 2>&1; tail -25 /tmp/review/suite.log",
        None,
        "cd /srv/company/checkout; "
        'env -i PATH="$PATH" HOME=/tmp/review/home .venv/bin/python -m pytest -q '
        "tests/test_gateway $(git ls-files tests | grep -iE 'architect|layer') "
        "> /tmp/review/suite.log 2>&1; tail -25 /tmp/review/suite.log",
    ),
    "a function named like a builtin that may set a variable": (
        "W=/srv/company/dev/worktrees/review; "
        'r(){ cd $1; env -i PATH="$PATH" PYTHONPATH="$1/src" $W/.venv/bin/pytest -q 2>&1 '
        "| tail -3; }\n"
        "r $W",
        "$W/.venv/bin/pytest",
        "W=/srv/company/dev/worktrees/review; "
        'check(){ cd $1; env -i PATH="$PATH" PYTHONPATH="$1/src" $W/.venv/bin/pytest -q 2>&1 '
        "| tail -3; }\n"
        "check $W",
    ),
    "positional parameters set from a list": (
        "W=/srv/company/dev/worktrees/review; B=/srv/company/dev/base\n"
        'for p in "$B base" "$W head"; do set -- $p; cd $1; '
        'env -i PATH="$PATH" PYTHONPATH="$1/src" $W/.venv/bin/pytest -q > /tmp/$2.log 2>&1; done',
        "$W/.venv/bin/pytest",
        "W=/srv/company/dev/worktrees/review; B=/srv/company/dev/base\n"
        "for d in $B $W; do cd $d; "
        'env -i PATH="$PATH" PYTHONPATH="$d/src" $W/.venv/bin/pytest -q '
        "> /tmp/$(basename $d).log 2>&1; done",
    ),
}


@pytest.mark.parametrize(
    ("command", "hidden", "spelled"), list(SENT_BACK.values()), ids=list(SENT_BACK)
)
def test_a_command_that_hides_its_program_is_the_kind_sent_back(
    command: str, hidden: str | None, spelled: str
) -> None:
    assert irreversible_rule(command) == CANNOT_READ, command
    assert cannot_read_command(command)
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE
    assert unread_program(command) == hidden


@pytest.mark.parametrize(
    ("command", "hidden", "spelled"), list(SENT_BACK.values()), ids=list(SENT_BACK)
)
def test_the_same_command_with_its_programs_spelled_out_runs_unasked(
    command: str, hidden: str | None, spelled: str
) -> None:
    assert irreversible_rule(spelled) is None, spelled
    assert _verdict(spelled) is Verdict.ALLOW
    assert unread_program(spelled) is None


#: Hidden program or not, these name something that cannot be undone.
ASKS = {
    "a worktree removed by a variable's program": (
        "W=/srv/company/dev/worktrees/review; cd /srv/company && rm -rf $W/node_modules"
    ),
    "a delete behind a clean environment in a variable": (
        'E="env -i PATH=$PATH"; $E rm -rf /srv/company/dev/worktrees/review'
    ),
    "a delete in the spelled-out form": (
        'env -i PATH="$PATH" rm -rf /srv/company/dev/worktrees/review'
    ),
    "a delete as a case branch": (
        'case "$1" in clean) rm -rf /srv/company/dev/worktrees/review;; *) echo skip;; esac'
    ),
    "a delete in the command that names an output file": (
        "ls > /tmp/audit/$(rm -rf /srv/company/dev/worktrees/review; echo out).txt"
    ),
    "a delete under a directory the line sets": ("W=/bin; $W/rm -rf /srv/company/dev/worktrees"),
}


@pytest.mark.parametrize("command", list(ASKS.values()), ids=list(ASKS))
def test_a_command_that_cannot_be_undone_asks_the_owner(command: str) -> None:
    rule = irreversible_rule(command)
    assert rule not in (None, CANNOT_READ), command
    assert not cannot_read_command(command)
    assert _verdict(command) is Verdict.ASK
