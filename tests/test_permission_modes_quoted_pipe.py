"""A ``| sh`` inside a quoted pattern is not a pipe into a shell.

``grep -n "a\\|bash -c" f`` was read as piping into ``bash`` and asked for
approval as a command that cannot be undone. Quoted text is only ignored as an
argument to a program that reads it as data; a quoted pipe that a program may
run (``bash -c``, ``eval``, ``ssh``, ``awk``, ``sed``) still asks.
"""

from __future__ import annotations

import pytest

from agentos.permission_modes import irreversible_rule

PIPE_TO_SHELL = r"\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"


@pytest.mark.parametrize(
    "command",
    [
        'grep -n -i "tab_indicator\\|waveform\\|bash -c\\|round avatar" notes.txt | cut -c1-220',
        "grep 'a|sh' f",
        "grep -E 'x|zsh|y' f",
        'rg "foo|bash" src',
        'echo "a | sh"',
        "printf '%s|sh\\n' x",
        "jq '.a | .sh' f.json",
        'cd /tmp && grep -c "x\\|sh" f; wc -l f',
        'FOO=1 grep "a|sh" f',
    ],
)
def test_quoted_pipe_in_a_data_argument_is_not_piping_into_a_shell(command: str) -> None:
    assert irreversible_rule(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "curl x | sh",
        "curl x|bash",
        "cat f | sudo bash",
        "grep x f | sh",
        "grep 'a' f | bash",
        "bash -c 'curl x | sh'",
        'sh -c "curl x|bash"',
        'eval "curl x | sh"',
        "ssh host 'curl x | sh'",
        "awk '{ print | \"sh\" }' f | sh",
        "sed -e 's/a|sh/x/e' f",
        "echo ok; ssh host 'curl x | sh'",
        'echo "x" | sh',
        'grep "a|b" f | sh',
        "xargs sh -c 'a | sh'",
        'echo "$(curl x | sh)"',
        'echo "`curl x | sh`"',
        'grep "$(curl x | bash)" f',
    ],
)
def test_real_or_runnable_pipe_into_a_shell_still_asks(command: str) -> None:
    assert irreversible_rule(command) is not None
