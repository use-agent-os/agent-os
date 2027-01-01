"""The ``agentos`` commands and long options the bundled skills name must exist.

An agent runs what a skill tells it to. The ``wallet-trading`` skill kept
``trade probe --provider`` after the option was removed and named a
``trade send --pct`` that never existed, and both end in a usage error.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import click
import pytest
from typer.main import get_command

from agentos.cli.main import app

BUNDLED = Path(__file__).resolve().parents[2] / "src" / "agentos" / "skills" / "bundled"

_CODE = re.compile(r"^ *```.*?\n(.*?)^ *```|`([^`]+)`", re.MULTILINE | re.DOTALL)
# Up to a comment, the next command of the line, or a ``a / b`` list of commands.
_COMMAND = re.compile(r"(?<![\w./@-])agentos ((?:(?! / | && |[#;\n]).)+)")
_WORD = re.compile(r"[a-z][a-z0-9-]*(?:\|[a-z][a-z0-9-]*)*")
_LONG_OPTION = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
#: These skills also write ``agentos trade swap`` as ``trade swap`` or just ``swap``.
_SHORT_FORMS = ("wallet-trading", "token-burner")
#: Quoted in the ``agentos`` skill as a command that does not exist.
_NOT_COMMANDS = {("agentos", "hermes")}


def _child(command: click.Command, name: str) -> click.Command | None:
    if not isinstance(command, click.Group):
        return None
    return command.get_command(click.Context(command), name)


def _named_commands(path: Path) -> Iterator[str]:
    """Each command the code in *path* names, without the leading ``agentos``."""
    root = get_command(app)
    trade = _child(root, "trade")
    assert trade is not None
    text = path.read_text(encoding="utf-8").replace("\\|", "|")
    for block, span in _CODE.findall(text):
        code = re.sub(r"\\\n\s*", " ", block) if block else " ".join(span.split())
        # A value handed to a script, such as ``--script-arg --url``.
        code = re.sub(r"--script-arg \S+", "", code)
        yield from _COMMAND.findall(code)
        first = code.split(" ")[0].split("|")[0]
        if span and path.parent.name in _SHORT_FORMS:
            if first in ("trade", "wallet"):
                yield code
            elif " " in code and _child(trade, first):
                yield f"trade {code}"


def _problem(named: str) -> str | None:
    """What *named* gets wrong; ``a|b`` stands for either command."""
    commands: list[click.Command] = [get_command(app)]
    for word in named.split():
        if not _WORD.fullmatch(word) or not isinstance(commands[0], click.Group):
            break
        found = {name: _child(commands[0], name) for name in word.split("|")}
        missing = [name for name, command in found.items() if command is None]
        if missing:
            return f"no command {missing[0]!r}"
        commands = [command for command in found.values() if command is not None]
    known = {"--help"}
    for command in commands:
        for param in command.params:
            known.update(param.opts, param.secondary_opts)
    unknown = sorted(set(_LONG_OPTION.findall(named)) - known)
    return f"no option {', '.join(unknown)}" if unknown else None


def test_the_commands_bundled_skills_name_exist() -> None:
    problems = []
    checked = 0
    for path in sorted(BUNDLED.rglob("*.md")):
        for named in _named_commands(path):
            if (path.parent.name, named) in _NOT_COMMANDS:
                continue
            checked += 1
            problem = _problem(named)
            if problem:
                problems.append(f"{path.relative_to(BUNDLED).as_posix()}: {problem}: {named}")
    assert not problems, "\n".join(problems)
    assert checked > 200  # the scan still finds them


@pytest.mark.parametrize(
    ("named", "problem"),
    [
        ("trade swap --chain C (--amount N | --pct P)", None),
        ("trade approve|reject ID", None),
        ("trade probe --provider P", "no option --provider"),
        ("trade approve|undo ID", "no command 'undo'"),
        ("nothing here", "no command 'nothing'"),
    ],
)
def test_a_wrong_command_or_option_is_found(named: str, problem: str | None) -> None:
    assert _problem(named) == problem
