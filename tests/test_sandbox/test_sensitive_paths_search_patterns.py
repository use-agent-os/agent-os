r"""A credential file's name inside a search pattern is not that file.

``git ls-tree -r HEAD --name-only | grep -Ei 'lock|\.npmrc|\.toml$'`` looks
for names in a listing. The scan reads a backslash as a path separator (it is
one on Windows), so the pattern's ``\.npmrc`` read as ``/.npmrc`` and the
command asked as if it opened the file. ``grep`` never opens its pattern.

Only that is left out: the single-quoted pattern operand of ``grep``, with
nothing before it but flags that take no value. Every other word of the
command, and every other program, is scanned as before.
"""

from __future__ import annotations

import pytest

from agentos.sandbox.sensitive_paths import sensitive_path_in_text


@pytest.mark.parametrize(
    "command",
    [
        r"git diff --name-status A B | grep -Ei 'lock|\.npmrc|\.toml$'",
        r"git ls-tree -r origin/main --name-only | grep -Ei '^\.claude|\.npmrc|hatch_build'",
        r"ls -a | grep '\.env'",
        r"ls -a | egrep -c '\.env\.local|\.npmrc'",
        r"git status --short | fgrep -v '\.npmrc'; echo done",
        r"grep -n '\.env' README.md",
        "ls -a |\ngrep -in '\\.npmrc' && echo found",
        r"echo $(ls -a | grep -c '\.npmrc')",
    ],
)
def test_a_credential_name_in_a_grep_pattern_is_not_reported(command: str) -> None:
    assert sensitive_path_in_text(command, cwd="/srv/repo") is None


@pytest.mark.parametrize(
    "command",
    [
        # The file itself, however the pattern is spelled.
        "cat .npmrc",
        r"cat \.npmrc",
        "grep token .npmrc",
        r"grep -Ei 'lock|\.npmrc' .npmrc",
        r"grep -n '\.npmrc' ~/.npmrc",
        "git diff A B -- .github .npmrc Dockerfile",
        # Not the pattern operand: an option's value, or a file once ``-e``
        # or ``-f`` has named the pattern.
        r"grep -r --include '\.npmrc' . .",
        r"grep -r --include='\.npmrc' . .",
        r"grep -f '\.npmrc' x",
        r"grep -e x '\.npmrc'",
        r"grep -A '\.npmrc' x y",
        r"grep -rn '\.npmrc' .",
        # Not single-quoted, or not one whole word.
        r'grep -Ei "lock|\.npmrc" x',
        r"grep -Ei lock\|\.npmrc x",
        r"grep -Ei 'a'\.npmrc x",
        # Another program: it may read the text as a path or as code.
        r"rg -uu -g '\.npmrc' .",
        r"cat '\.npmrc'",
        r"sh -c 'cat \.npmrc'",
        r"sudo grep -Ei '\.npmrc'",
        r"xargs grep -l '\.npmrc'",
        r"mygrep '\.npmrc'",
        r"./grep '\.npmrc'",
        r"""awk 'BEGIN{while((getline l < "\.npmrc")>0) print l}'""",
    ],
)
def test_a_credential_file_a_command_may_open_is_still_reported(command: str) -> None:
    assert sensitive_path_in_text(command, cwd="/srv/repo") is not None


def test_a_dotenv_name_in_a_grep_pattern_is_not_reported_but_the_file_is() -> None:
    assert sensitive_path_in_text(r"env | grep -E '\.env|HOME'", cwd="/srv/repo") is None
    assert sensitive_path_in_text(r"grep -E '\.env|HOME' .env", cwd="/srv/repo") is not None
