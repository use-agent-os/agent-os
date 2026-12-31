"""The three permission modes and the one table that decides a tool call.

``permissions.mode`` is the only permission choice an owner makes:

- ``ask``: every file change and every command asks first (the tools that
  go through this table; other tools keep their own gates);
- ``auto``: ordinary work runs, risky work asks;
- ``bypass``: nothing asks, except moving money.

Every gated tool call is put in one :class:`ActionClass` and looked up with
:func:`decide`. The fourth column of the table, ``mode=None``, is for a turn
the owner did not start (a group chat, another sender, an API request): it
keeps the conservative behaviour those turns always had.

Inside the runtime the mode travels as the elevation token it replaced
(``ToolContext.elevated``, authority ceilings, stored cron policies):
``on`` is Ask, ``bypass`` is Auto, ``full`` is Bypass, and no token is "not
the owner". :func:`mode_for_elevation` and :func:`elevation_for_mode` are the
only place that mapping lives. The public vocabulary (config, CLI, slash
commands, UI) is :data:`PUBLIC_MODES` and nothing else.

This module imports nothing from the rest of AgentOS, so config models, the
CLI and the tools layer can all use it.
"""

from __future__ import annotations

import bisect
import functools
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal, NoReturn


class PermissionMode(StrEnum):
    ASK = "ask"
    AUTO = "auto"
    BYPASS = "bypass"


class ActionClass(StrEnum):
    """What a tool call does, as far as permission goes."""

    READ = "read"
    EDIT_PROJECT = "edit_project"
    EDIT_OUTSIDE = "edit_outside"
    COMMAND = "command"
    IRREVERSIBLE = "irreversible"
    SECRET = "secret"
    #: AgentOS's own vault, operator proof and config: refused in every mode.
    PROTECTED = "protected"
    MONEY = "money"


class Verdict(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


PUBLIC_MODES: tuple[str, ...] = tuple(mode.value for mode in PermissionMode)
DEFAULT_MODE = PermissionMode.AUTO

_A, _Q, _D = Verdict.ALLOW, Verdict.ASK, Verdict.DENY

#: mode -> action -> verdict. ``None`` is a turn the owner did not start.
_TABLE: dict[PermissionMode | None, dict[ActionClass, Verdict]] = {
    PermissionMode.ASK: {
        ActionClass.READ: _A,
        ActionClass.EDIT_PROJECT: _Q,
        ActionClass.EDIT_OUTSIDE: _Q,
        ActionClass.COMMAND: _Q,
        ActionClass.IRREVERSIBLE: _Q,
        ActionClass.SECRET: _Q,
        ActionClass.PROTECTED: _D,
        ActionClass.MONEY: _Q,
    },
    PermissionMode.AUTO: {
        ActionClass.READ: _A,
        ActionClass.EDIT_PROJECT: _A,
        ActionClass.EDIT_OUTSIDE: _A,
        ActionClass.COMMAND: _A,
        ActionClass.IRREVERSIBLE: _Q,
        ActionClass.SECRET: _Q,
        ActionClass.PROTECTED: _D,
        ActionClass.MONEY: _Q,
    },
    PermissionMode.BYPASS: {
        ActionClass.READ: _A,
        ActionClass.EDIT_PROJECT: _A,
        ActionClass.EDIT_OUTSIDE: _A,
        ActionClass.COMMAND: _A,
        ActionClass.IRREVERSIBLE: _A,
        ActionClass.SECRET: _A,
        ActionClass.PROTECTED: _D,
        ActionClass.MONEY: _Q,
    },
    None: {
        ActionClass.READ: _A,
        ActionClass.EDIT_PROJECT: _A,
        ActionClass.EDIT_OUTSIDE: _Q,
        ActionClass.COMMAND: _A,
        ActionClass.IRREVERSIBLE: _Q,
        ActionClass.SECRET: _D,
        ActionClass.PROTECTED: _D,
        ActionClass.MONEY: _Q,
    },
}


def decide(action: ActionClass, mode: PermissionMode | None) -> Verdict:
    """Whether *action* runs, asks or is refused under *mode*.

    ``mode=None`` is a turn the owner did not start. An ``ASK`` verdict still
    goes through the approval queue, which refuses when nobody can answer.
    """
    return _TABLE[mode][action]


# --- vocabulary -----------------------------------------------------------

_PUBLIC_ALIASES: dict[str, PermissionMode] = {
    "ask": PermissionMode.ASK,
    "manual": PermissionMode.ASK,
    "on": PermissionMode.ASK,
    "auto": PermissionMode.AUTO,
    "bypass": PermissionMode.BYPASS,
    "full": PermissionMode.BYPASS,
}

#: ``permissions.default_mode`` as configs wrote it before ``permissions.mode``.
_LEGACY_CONFIG: dict[str, PermissionMode] = {
    "off": PermissionMode.ASK,
    "restricted": PermissionMode.ASK,
    "on": PermissionMode.ASK,
    "bypass": PermissionMode.AUTO,
    "full": PermissionMode.BYPASS,
}

_ELEVATION_FOR_MODE: dict[PermissionMode, str] = {
    PermissionMode.ASK: "on",
    PermissionMode.AUTO: "bypass",
    PermissionMode.BYPASS: "full",
}
_MODE_FOR_ELEVATION: dict[str, PermissionMode] = {
    token: mode for mode, token in _ELEVATION_FOR_MODE.items()
}


def parse_mode(value: Any) -> PermissionMode:
    """A mode as an owner writes it (config ``permissions.mode``, CLI, slash command).

    Accepts the three public names and the spellings people already type:
    ``on``/``manual`` are Ask and ``full`` is Bypass. ``off`` and
    ``restricted`` are refused: they never named a mode, they named the
    sandboxed posture (no host shell), and each surface that still takes them
    says what they do there (``agentos agent --permissions``, ``/permissions``).
    """
    text = str(value if value is not None else "").strip().lower()
    mode = _PUBLIC_ALIASES.get(text)
    if mode is None:
        raise ValueError("permissions must be one of: " + ", ".join(PUBLIC_MODES))
    return mode


def mode_from_legacy_config(value: Any) -> PermissionMode | None:
    """A pre-``permissions.mode`` ``default_mode`` value as a mode; ``None`` if unknown.

    The old ``bypass`` kept the sensitive-path block, so it is Auto, not Bypass.
    """
    return _LEGACY_CONFIG.get(str(value if value is not None else "").strip().lower())


def elevation_for_mode(mode: PermissionMode | str) -> str:
    """The internal elevation token *mode* travels as (``on``/``bypass``/``full``)."""
    return _ELEVATION_FOR_MODE[PermissionMode(mode)]


def mode_for_elevation(elevated: Any) -> PermissionMode | None:
    """The mode an elevation token stands for; ``None`` for no token (not the owner)."""
    return _MODE_FOR_ELEVATION.get(str(elevated or ""))


def public_mode_name(elevated: Any) -> str | None:
    """:func:`mode_for_elevation` as a public name, for status output and APIs."""
    mode = mode_for_elevation(elevated)
    return mode.value if mode is not None else None


def elevation_from_public(value: Any) -> str:
    """Parse a public mode name straight to its elevation token."""
    return elevation_for_mode(parse_mode(value))


def configured_mode(permissions: Any) -> PermissionMode:
    """The owner's default mode from a ``[permissions]`` section (or anything like it).

    ``mode`` wins. Without it, a ``default_mode`` an older config carries is
    translated (:func:`mode_from_legacy_config`). Anything else is the default.
    """
    raw = getattr(permissions, "mode", None)
    if raw:
        try:
            return parse_mode(raw)
        except ValueError:
            return DEFAULT_MODE
    legacy = mode_from_legacy_config(getattr(permissions, "default_mode", None))
    return legacy if legacy is not None else DEFAULT_MODE


# --- classifying shell commands --------------------------------------------

#: Commands the owner cannot take back with an undo or a reinstall. Auto asks
#: for these, and for what a warnlist the owner wrote names (see
#: :func:`classify_command`). For the owner this list stands in for the
#: built-in warnlist: it covers the same ground (``rm``, a force push, SQL
#: that drops data, a recursive ``chmod``) without that list's false alarms
#: (``docker run --rm``, a commit message with "drop" in it).
#:
#: Not here on purpose: a plain ``git push`` (a new commit on a remote is
#: reverted with another), and ``> file`` (the file tools overwrite a file in
#: Auto without asking, so asking for the shell spelling would only move the
#: write to the other tool).
_SQL_CLIENTS = (
    r"psql|pgcli|mysql|mycli|mariadb|sqlite3?|sqlcmd|sqlplus|usql|duckdb|mongosh|mongo"
    r"|clickhouse(?:-client)?|cockroach|snowsql|bq|turso|dbshell"
)

_SQL_CLIENT = re.compile(r"(?i)\b(?:" + _SQL_CLIENTS + r")\b")
_SQL_REMOVES_DATA = re.compile(
    r"(?i)\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|INDEX|VIEW|COLUMN|USER|ROLE|TABLESPACE)\b"
    r"|TRUNCATE\s+\S|DELETE\s+FROM\b)"
)

#: A command longer than this is asked about without being read. The patterns
#: below are searched on the gateway's event loop, twice when the reading
#: differs from the text; each is searched in time linear in the line
#: (:class:`_Rule`), so a line of this length built against them takes tens of
#: milliseconds. Well above anything typed, or a heredoc that writes a source file.
MAX_CLASSIFIED_COMMAND_CHARS = 16_000


def _sql_removes_data(command: str) -> bool:
    """SQL that removes data, on a line that runs a database client.

    Before or after it: ``echo 'TRUNCATE t' | mysql db``. Without the client
    this is text: a commit message, a ``grep`` for the words. Two searches a
    line, not one pattern with two lookaheads: that one was tried again from
    every character of the command.
    """
    checked_line = -1
    for match in _SQL_REMOVES_DATA.finditer(command):
        start = command.rfind("\n", 0, match.start()) + 1
        if start == checked_line:
            continue
        checked_line = start
        end = command.find("\n", match.start())
        if _SQL_CLIENT.search(command, start, len(command) if end < 0 else end):
            return True
    return False


class _Rule:
    """One entry of :data:`_IRREVERSIBLE_PATTERNS`, searched in time linear in the text.

    :attr:`pattern` is the rule as a regular expression, and :meth:`search`
    answers what ``re.search(pattern, text)`` would. A pattern ``A.*B`` is
    given as its parts ``A`` and ``B`` (*chains*), because ``re`` tries it from
    every ``A`` and each try runs to the end of the line: on one line of
    thousands of ``A`` that costs the square of the line's length. ``.*``
    never crosses a newline, so ``A.*B`` matches when ``B`` starts at or after
    the end of an ``A`` and on the same line; the first ``A`` to end on a line
    is the only one worth trying (:func:`_search_chain`). A rule may be several
    such chains, any of which matching is a match.
    """

    __slots__ = ("_chains", "_whole", "pattern")

    def __init__(self, pattern: str, chains: tuple[tuple[str, ...], ...] = ()) -> None:
        self.pattern = pattern
        self._whole = None if chains else re.compile(pattern)
        self._chains = tuple(tuple(re.compile(part) for part in chain) for chain in chains)

    def search(self, text: str) -> bool:
        if self._whole is not None:
            return self._whole.search(text) is not None
        return any(_search_chain(text, chain) for chain in self._chains)


#: Programs that read a quoted argument as data, never as a command to run:
#: a ``|`` inside it is a regex or literal text, not a pipe.
_DATA_ARGUMENT_PROGRAMS: frozenset[str] = frozenset(
    {"grep", "egrep", "fgrep", "zgrep", "rg", "ag", "ack", "echo", "printf", "jq"}
)
_ASSIGNMENT_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*")


def _data_quote_spans(text: str) -> list[tuple[int, int]]:
    """Quoted stretches of *text* that a program in :data:`_DATA_ARGUMENT_PROGRAMS` reads.

    Quotes are tracked as :func:`_simple_command_spans` tracks them; a quote
    left open (a heredoc body with an apostrophe) counts for nothing, so its
    text is still searched.
    """
    spans: list[tuple[int, int]] = []
    program: str | None = None
    word_start: int | None = None
    quote = ""
    quote_start = 0
    escaped = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            if word_start is None:
                word_start = index
            continue
        if quote:
            if ch == quote:
                quote = ""
                body = text[quote_start:index]
                # ``"$(curl x | sh)"`` runs inside double quotes.
                runs = ch == '"' and ("$(" in body or "`" in body)
                if program in _DATA_ARGUMENT_PROGRAMS and not runs:
                    spans.append((quote_start, index))
            continue
        if ch in "'\"":
            quote, quote_start = ch, index
            if word_start is None:
                word_start = index
            continue
        if ch in ";&|\n()" or ch.isspace():
            if word_start is not None and program is None:
                word = text[word_start:index]
                if not _ASSIGNMENT_WORD.fullmatch(word):
                    program = word.rsplit("/", 1)[-1]
            word_start = None
            if ch in ";&|\n()":
                program = None
            continue
        if word_start is None:
            word_start = index
    return spans


class _PipeToShellRule(_Rule):
    """A pipe into a shell, not counting a ``|`` quoted in a data argument (``grep "a|sh"``)."""

    __slots__ = ()

    def search(self, text: str) -> bool:
        if self._whole is None:
            return super().search(text)
        spans: list[tuple[int, int]] | None = None
        for match in self._whole.finditer(text):
            if spans is None:
                spans = _data_quote_spans(text)
            position = match.start()
            if not any(start < position < end for start, end in spans):
                return True
        return False


def _line_end(text: str, position: int) -> int:
    """Where the line *position* is on ends: its newline, or the end of *text*."""
    newline = text.find("\n", position)
    return len(text) if newline < 0 else newline


def _search_chain(text: str, parts: tuple[re.Pattern[str], ...]) -> bool:
    """Whether ``parts[0].*parts[1].*…`` matches somewhere in *text* (:class:`_Rule`).

    Claim: for each line on which a head match ends, only the first one is
    tried, and each later part is searched from the end of the one before,
    in the same line. A part's search is reused while its match still lies
    ahead of where the next search would start, so each part scans the text
    about once.
    """
    head, tails = parts[0], parts[1:]
    found: list[tuple[int, re.Match[str] | None]] = [(-1, None)] * len(tails)
    tried_line = -1
    for match in head.finditer(text):
        position = match.end()
        line_end = _line_end(text, position)
        if line_end == tried_line:
            continue
        tried_line = line_end
        for index, tail in enumerate(tails):
            since, ahead = found[index]
            if not (0 <= since <= position and (ahead is None or ahead.start() >= position)):
                ahead = tail.search(text, position)
                found[index] = (position, ahead)
            if ahead is None or ahead.start() > line_end:
                break
            position = ahead.end()
            line_end = _line_end(text, position)
        else:
            return True
    return False


class _RmFlagRule(_Rule):
    """``rm`` with a recursive or force flag anywhere after it.

    The pattern is tried from every ``rm`` with a lazy loop over the words
    after it. Read as written, it matches when an ``rm`` is followed by a
    blank and, at any later point, a blank and then the flag: so the first
    such ``rm`` and one search for the flag after it give the same answer.
    """

    _RM = re.compile(r"\brm\b(?=\s)")
    _FLAG = re.compile(r"\s(?:-[A-Za-z]*[rRf][A-Za-z]*|--recursive|--force)\b")

    def search(self, text: str) -> bool:
        first = self._RM.search(text)
        return first is not None and self._FLAG.search(text, first.end()) is not None


class _RmCommandRule(_Rule):
    """``rm``, ``unlink`` or ``srm`` as a command of its own (the pattern below).

    ``re`` tries the pattern from every separator, and the run of ``VAR=x``
    and wrapper words after one may hold more separators (``a=(b`` is one
    word), so a line of them costs the square of its length. Read as
    written, from where a separator and the blanks after it end, the pattern
    matches a run of words, each ``env``/``time``/``nohup``/``nice``/
    ``command``/``exec`` or ``NAME=…``, and then ``rm`` (or ``…/rm``) with a
    word after it. Whether that holds from the start of each word is worked
    out once, from the last word back; from inside a word it depends only on
    the rest of that word and on the word after it.
    """

    _WORD = re.compile(r"\S+")
    _START = re.compile(r"[;&|(]|\bthen\b|\bdo\b")
    _BLANKS = re.compile(r"\s*")
    _ASSIGNS = re.compile(r"\w+=")
    _WRAPS = frozenset({"env", "time", "nohup", "nice", "command", "exec"})
    _NAMES = ("rm", "unlink", "srm")

    def search(self, text: str) -> bool:
        words = [(word.start(), word.end()) for word in self._WORD.finditer(text)]
        ends = [end for _, end in words]
        # runs[i]: the pattern matches from the start of word i.
        runs = [False] * (len(words) + 1)
        for index in range(len(words) - 1, -1, -1):
            runs[index] = self._runs_from(text, words[index][0], index, ends, runs)
        positions = [0] + [found.end() for found in self._START.finditer(text)]
        for position in positions:
            blanks = self._BLANKS.match(text, position)
            assert blanks is not None
            if blanks.end() < len(text):
                # The word that holds this position: the first to end after it.
                index = bisect.bisect_right(ends, blanks.end())
                if self._runs_from(text, blanks.end(), index, ends, runs):
                    return True
        return False

    def _runs_from(self, text: str, at: int, index: int, ends: list[int], runs: list[bool]) -> bool:
        """Whether the pattern matches from *at*, inside word *index* (:meth:`search`)."""
        if index + 1 >= len(ends):
            return False  # the last word: nothing can follow ``rm``
        end = ends[index]
        for name in self._NAMES:
            if text.endswith(name, at, end) and (
                end - at == len(name) or text[end - len(name) - 1] == "/"
            ):
                return True
        if end - at <= 7 and text[at:end] in self._WRAPS:
            return runs[index + 1]
        assign = self._ASSIGNS.match(text, at, end)
        return assign is not None and runs[index + 1]


def _chain(*parts: str) -> _Rule:
    """The rule ``parts[0].*parts[1].*…``, searched part by part (:class:`_Rule`)."""
    return _Rule(".*".join(parts), (parts,))


def _command_segments(text: str) -> list[str]:
    """*text* cut where one command ends and the next begins.

    Claim: a cut is made only at a ``;``, newline, ``|`` or ``&`` that is a
    control operator to the shell: not quoted or escaped (a ``\\``-newline
    joins lines), not inside ``(…)``, ``$(…)`` or backticks (whose words may
    end up in the command around them), and not part of a redirection
    (``2>&1``, ``&>f``, ``>|f``). A ``)`` with no ``(`` before it ends a
    ``case`` pattern and is a cut too. What the scan cannot follow (a quote
    left open, an unmatched ``(``) only makes a segment longer: it never cuts
    where the shell would not.
    """
    segments: list[str] = []
    start = 0
    quote = ""
    escaped = False
    depth = 0
    backticks = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "`":
            backticks = not backticks
        elif backticks:
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif depth:
            continue
        elif (
            ch in ";\n)"
            or (ch == "|" and text[index - 1 : index] != ">")
            or (
                ch == "&"
                and text[index - 1 : index] not in ("<", ">")
                and text[index + 1 : index + 2] != ">"
            )
        ):
            segments.append(text[start:index])
            start = index + 1
    segments.append(text[start:])
    return segments


class _OneCommandRule(_Rule):
    """A chain whose parts must all fall in one command (:func:`_command_segments`).

    For flags that change what one program does (``git push … --force``):
    the same flag on a later command of the line (``git push && git branch
    -d x``) is that command's, not this one's.
    """

    __slots__ = ("chain_pattern",)

    def __init__(self, *parts: str) -> None:
        super().__init__("[^;&|\\n]*".join(parts), (parts,))
        #: The chain as one expression, matched in each segment on its own.
        self.chain_pattern = ".*".join(parts)

    def search(self, text: str) -> bool:
        # A command is a piece of *text* cut at characters that are no part of a
        # word, so a first part (``git push``) found in one is found in *text*.
        # Most lines have none: they need no look at each of their commands.
        if not any(chain[0].search(text) for chain in self._chains):
            return False
        return any(super(_OneCommandRule, self).search(part) for part in _command_segments(text))


_GIT_DELETE = r"\s(?:-[A-Za-z]*d|--delete\b)"
_GIT_FORCE = r"\s(?:-[A-Za-z]*f|--force\b)"

_IRREVERSIBLE_PATTERNS: tuple[_Rule, ...] = (
    # rm with a recursive or force flag, short (-rf, -fR) or long.
    _RmFlagRule(r"\brm\b(?:\s+\S+)*?\s+(?:-[A-Za-z]*[rRf][A-Za-z]*|--recursive|--force)\b"),
    _OneCommandRule(r"\bgit\s+push\b", r"(?:--force\b|--force-with-lease\b|\s-f\b|\s\+\S+)"),
    # ``--mirror`` forces every ref and deletes the remote ones not here.
    _OneCommandRule(r"\bgit\s+push\b", r"\s--mirror\b"),
    _OneCommandRule(r"\bgit\s+reset\b", r"--hard\b"),
    _OneCommandRule(r"\bgit\s+clean\b", r"\s(?:-[A-Za-z]*f|--force\b)"),
    _OneCommandRule(r"\bgit\s+branch\b", r"\s-D\b"),
    # ``-D`` written out: a delete and a force, in either order or as one ``-df``.
    _OneCommandRule(r"\bgit\s+branch\b", _GIT_DELETE, _GIT_FORCE),
    _OneCommandRule(r"\bgit\s+branch\b", _GIT_FORCE, _GIT_DELETE),
    _OneCommandRule(r"\bgit\s+branch\b", r"\s-(?:[A-Za-z]*d[A-Za-z]*f|[A-Za-z]*f[A-Za-z]*d)"),
    # Deleting a branch by its ref, a worktree with its changes, and what the
    # reflog keeps (the stash too).
    _OneCommandRule(r"\bgit\s+update-ref\b", r"\s-d\b"),
    _OneCommandRule(r"\bgit\s+worktree\s+remove\b", _GIT_FORCE),
    _OneCommandRule(r"\bgit\s+reflog\s+expire\b", r"\s--expire(?:-unreachable)?=(?:now|all)\b"),
    _Rule(r"\bsudo\b"),
    _chain(r"\bfind\b", r"\s-delete\b"),
    _Rule(r"\bshred\b"),
    # Throwing away uncommitted work, or a remote branch.
    _OneCommandRule(r"\bgit\s+(?:checkout|restore)\b", r"(?:\s--\s|\s\.(?:\s|$))"),
    _Rule(r"\bgit\s+restore\b"),
    _Rule(r"\bgit\s+stash\s+(?:clear|drop)\b"),
    _OneCommandRule(r"\bgit\s+push\b", r"(?:--delete\b|\s-d\b|\s:\S+)"),
    # Deleting through another program.
    _chain(r"(?:\bxargs\b|\s-exec(?:dir)?\b)", r"\brm\b"),
    _chain(r"\b(?:chmod|chown|chgrp)\b", r"\s-[A-Za-z]*R"),
    _Rule(r"\bcrontab\s+-r\b"),
    # Running whatever a download or a pipe hands over.
    _PipeToShellRule(r"\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"),
    # ``curl x | python3``: an interpreter reading its program from the pipe.
    # Nothing after it, or ``-`` (stdin as the program, arguments or not);
    # ``cat data | python3 report.py`` names its own script and is not this.
    _Rule(r"\|\s*(?:sudo\s+)?(?:python3?|node|perl|ruby|php)(?:\s+-(?:\s|$)|\s*(?:$|[;&|]))"),
    # ``curl -o x.sh URL; sh x.sh``: a download, then an interpreter that may
    # be running it: handed a script file, or reading its program from
    # stdin. An interpreter whose program is written in the command itself
    # (``python3 -c '…'``, ``python3 -I -c '…'``, ``bash -lc '…'``, ``node
    # -e``, ``perl -ne``, ``ruby -e``, a heredoc) is running that text, not the
    # download. Flags before ``-c`` may be any that take no value: not ``-m``
    # (a module, the rest its arguments), ``-W``/``-X`` or ``-o``/``-O``, which
    # take the next word, so ``python3 -X -c a.py`` runs ``a.py``:
    # ``curl -o a.json URL; python3 -c 'json.load(open("a.json"))'`` reads
    # the file as data. Each interpreter is followed by one fixed-shape
    # lookahead, so the search costs what it did before.
    _chain(
        r"\b(?:curl|wget)\b",
        r"(?:&&|;)\s*(?:sudo\s+)?"
        r"(?:(?:(?:ba|z|da|k)?sh|python3?)\b(?!(?:\s+-[A-NP-VYZa-lnp-z]+)*\s+-[A-NP-VYZa-lnp-z]*c\s)"
        r"|node\b(?!\s+(?:-[ep]|--eval|--print)[\s=])"
        r"|perl\b(?!\s+-[A-Za-z]*[eE]\s)"
        r"|ruby\b(?!\s+-[A-Za-z]*e\s))"
        r"(?!\s*(?:-\s*)?<<)",
    ),
    # Deleting a file at all: ``rm x`` as a command of its own (not ``git
    # rm``, ``docker run --rm``, ``npm run rm-cache``).
    _RmCommandRule(
        r"(?:^|[;&|(]|\bthen\b|\bdo\b)\s*"
        r"(?:(?:env|time|nohup|nice|command|exec)\s+|\w+=\S*\s+)*"
        r"(?:\S*/)?(?:rm|unlink|srm)\s+\S"
    ),
    # Disks and filesystems.
    _chain(r"\bdd\b", r"\bof="),
    _Rule(r"\bmkfs(?:\.\w+)?\b"),
    _Rule(r"\bwipefs\b"),
    _Rule(r"\bdiskutil\s+(?:erase\w*|reformat|partitionDisk|secureErase|apfs\s+delete\w*)\b"),
    # Infrastructure, containers and clusters.
    # ``terraform plan -destroy`` only plans; ``apply -destroy`` destroys.
    _Rule(
        r"\b(?:terraform|tofu)\s+(?:-chdir=\S+\s+)?(?:destroy\b|apply\b.*\s-destroy\b)",
        (
            (r"\b(?:terraform|tofu)\s+(?:-chdir=\S+\s+)?destroy\b",),
            (r"\b(?:terraform|tofu)\s+(?:-chdir=\S+\s+)?apply\b", r"\s-destroy\b"),
        ),
    ),
    _Rule(r"\bpulumi\s+(?:destroy|stack\s+rm)\b"),
    _Rule(r"\bcdk\s+destroy\b"),
    # ``delete`` as kubectl's verb, after any flags (``-n prod delete``); not
    # a resource that is merely named ``delete-me``. A flag is ``-`` and then
    # name characters, written so that each flag can be read only one way.
    _Rule(r"\bkubectl\s+(?:-[\w-]+(?:=\S+|\s+[^-\s]\S*)?\s+)*delete(?:\s|$)"),
    _Rule(r"\bhelm\s+(?:uninstall|delete)\b"),
    _chain(r"\bdocker\b", r"\bprune\b"),
    _Rule(r"\bdocker\s+volume\s+rm\b"),
    _chain(r"\bdocker(?:\s+compose|-compose)\b", r"\bdown\b", r"(?:\s-v\b|--volumes\b)"),
    _chain(
        r"\b(?:aws|gcloud|az|doctl|flyctl|fly|heroku|vercel|supabase)\b",
        r"\s(?:delete(?:-[a-z-]+)?|destroy|rm|rb|remove(?:-[a-z-]+)?|terminate(?:-[a-z-]+)?|purge)"
        r"(?:\s|$)",
    ),
    _Rule(r"\bheroku\s+\S*:(?:destroy|delete|remove)\b"),
    _Rule(r"\bgh\s+(?:repo|release)\s+delete\b"),
    # A copy that deletes what the source does not have.
    _chain(r"\brsync\b", r"\s--(?:del\b|delete|remove-source-files)"),
    # Publishing: a released version cannot be taken back.
    _Rule(r"\b(?:npm|pnpm|yarn|bun|cargo|uv|poetry|flit|hatch)\s+publish\b"),
    _Rule(r"\btwine\s+upload\b"),
    _Rule(r"\bgem\s+push\b"),
    # Sending funds from a command line.
    _Rule(r"\bcast\s+(?:send|publish)\b"),
    _Rule(r"\b(?:solana|spl-token)\s+transfer\b"),
    _chain(r"\bbitcoin-cli\b", r"\bsend\w*"),
)


#: Where a command's own throwaway files live, as a command spells them
#: (``/tmp`` is ``/private/tmp`` on macOS). ``rm`` of an entry directly in one
#: (never the directory itself) is cleanup, not a deletion worth asking about.
#: Only these two: they belong to root and are sticky, so no command can swap
#: them for a link. The user's own temp directory (``$TMPDIR``, macOS's
#: ``/var/folders/…/T``) can be moved aside and replaced by one, and the shell
#: expands ``$TMPDIR`` with the command's environment, not the gateway's.
_SCRATCH_ROOTS: frozenset[str] = frozenset({"/tmp", "/private/tmp"})
#: In an ``rm`` the scratch exemption reads, anything the shell would expand
#: or redirect: a variable, a substitution, a group, history.
_SCRATCH_RM_UNSAFE_CHARS = frozenset("$`(){}<>!\n\r")
_RM_PROGRAMS: frozenset[str] = frozenset({"rm", "/bin/rm", "/usr/bin/rm", "grm"})
_RM_SHORT_FLAGS = frozenset("rRfvdiI")
_RM_LONG_FLAGS: frozenset[str] = frozenset({"--recursive", "--force", "--verbose", "--dir"})
_GLOB_CHARS = frozenset("*?[")
_BRACKET_EXPRESSION_RE = re.compile(r"\[[^]]*\]")


def _rm_operand_is_scratch(operand: str) -> bool:
    """Whether deleting *operand* can only remove one entry of a scratch root.

    The operand's directory must be, as written, ``/tmp`` or ``/private/tmp``:
    ``/tmp/out.json``, ``/tmp/build-123``, ``/tmp/aos_*.json``; not
    ``/tmp/sub/x``, ``/tmp/l/../x`` or ``/tmp/./x``. It is compared as text,
    never resolved: the command may create the link or directory it goes
    through before ``rm`` runs (``ln -s ~ /tmp/l; rm -rf /tmp/l/../x``), and
    the kernel follows a link before ``..``. ``rm`` removes such an entry where
    it stands (a symlink is unlinked, ``-r`` does not follow links inside).
    No trailing ``/`` (``rm -rf /tmp/link/`` follows the link), no
    ``.``/``..``, and a glob only after literal text (not ``/tmp/*``).
    """
    if not operand.startswith("/") or operand.endswith("/"):
        return False
    head, _, last = operand.rpartition("/")
    if head not in _SCRATCH_ROOTS or not last or last in (".", ".."):
        return False
    if any(ch in _GLOB_CHARS for ch in last):
        literal = _BRACKET_EXPRESSION_RE.sub("", last)
        if not literal.strip("*?."):
            return False
    return True


def _is_scratch_rm(segment: str) -> bool:
    """Whether *segment* (one simple command) is an ``rm`` of scratch entries only.

    Every operand must be a literal absolute path naming an entry directly in
    ``/tmp`` (:func:`_rm_operand_is_scratch`).
    Options are only the ones that choose how to delete, not what.
    """
    if any(ch in _SCRATCH_RM_UNSAFE_CHARS for ch in segment):
        return False
    try:
        tokens = shlex.split(segment, posix=True)
    except ValueError:
        return False
    if len(tokens) < 2 or tokens[0] not in _RM_PROGRAMS:
        return False
    operands: list[str] = []
    options_done = False
    for token in tokens[1:]:
        if options_done or not token.startswith("-") or token == "-":
            operands.append(token)
        elif token == "--":
            options_done = True
        elif token.startswith("--"):
            if token not in _RM_LONG_FLAGS:
                return False
        elif not set(token[1:]) <= _RM_SHORT_FLAGS:
            return False
    if not operands:
        return False
    return all(_rm_operand_is_scratch(operand) for operand in operands)


def _simple_command_spans(text: str) -> list[tuple[int, int]]:
    """Where each simple command of *text* starts and ends.

    Split on an unquoted, unescaped ``;``, ``&``, ``|`` or newline. Quotes
    the scan cannot balance (a heredoc body with an apostrophe) only make a
    span longer, which never makes an ``rm`` read as scratch cleanup.
    """
    spans: list[tuple[int, int]] = []
    start = 0
    quote = ""
    escaped = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in ";&|\n":
            spans.append((start, index))
            start = index + 1
    spans.append((start, len(text)))
    return spans


def _without_scratch_rm(command: str) -> str:
    """*command* with each ``rm`` of scratch files only (:func:`_is_scratch_rm`) taken out.

    The rest is left for :data:`_IRREVERSIBLE_PATTERNS` as written, with ``:``
    where the ``rm`` was, so ``curl … | sh; rm -f /tmp/x`` still reads as
    running a download.
    """
    if "rm" not in command:
        return command
    pieces: list[str] = []
    last = 0
    for start, end in _simple_command_spans(command):
        segment = command[start:end]
        if "rm" in segment and _is_scratch_rm(segment.strip()):
            pieces.append(command[last:start])
            pieces.append(" : ")
            last = end
    pieces.append(command[last:])
    return "".join(pieces)


# --- reading the command the shell will run ----------------------------------
#
# The patterns above are searched in the text as written, and the shell does
# not run the text as written: it takes quotes and escapes out of a word
# (``r''m``, ``"rm"`` and ``\rm`` are all ``rm``), decodes ``$'\x72m'``, runs
# the program a wrapper names (``env rm``, ``timeout 5 rm``) and the text
# ``bash -c`` or ``eval`` is handed. So the line is also read the way the shell
# reads it, one simple command at a time, and the patterns are searched in that
# reading too. This is a reader for the words and quotes a command line is
# made of, not a full shell parser: what it cannot read with certainty is
# asked about (:data:`_CANNOT_READ`), never assumed harmless.

#: The rule a command gets when the text alone does not say what it runs: a
#: program named by a variable or another command's output, a ``bash -c`` or
#: ``eval`` given one, a shell reading its program from a file or a process
#: substitution, or quoting nested past what is read here.
_CANNOT_READ = "cannot read what runs"
#: How a running shell reads a ``#`` at the start of a word in input to it.
#: ``"always"``: a comment, as in ``sh``, bash and a zsh that is not
#: interactive. ``"never"``: text, as in interactive zsh, where comments are
#: off unless ``interactive_comments`` is set; a line the reader would read
#: with a comment cannot be read. ``"either"``: interactive zsh that may have
#: set ``interactive_comments`` (input it was given said so, but that input
#: may have gone to another program), or any zsh, whose comment character
#: ``histchars`` may have changed: the line is read both ways, and asks if
#: either reading does. Text that the shell reads as a string (``eval``, a
#: ``trap`` action, ``zsh -c``) in a zsh is read both ways too, and alias text
#: is read as the line that uses it is (:func:`_read_line`). ``"bash"``: a bash
#: that may be interactive, where ``shopt -u interactive_comments`` (or its
#: startup file) makes ``#`` text: read both ways too, but bash has no other
#: comment character, so a line left open at its end is still read.
CommentRule = Literal["always", "never", "either", "bash"]
#: The rule for ``python3 -c``, ``node -e`` and the like calling a file API that
#: deletes (:data:`_INLINE_DELETES`).
_INLINE_PROGRAM_DELETES = "inline program deletes files"

#: How many ``bash -c`` / ``eval`` layers are read; one more cannot be read.
_MAX_PAYLOAD_DEPTH = 3
#: How deeply ``$(…)``, backticks and ``<(…)`` may nest inside each other.
_MAX_SUBSTITUTION_NESTING = 8

#: Shells whose ``-c`` text and scripts are POSIX ``sh`` or bash, which is what
#: this reader reads (``rbash`` and ``static-sh`` ship with Ubuntu).
_POSIX_SHELLS: frozenset[str] = frozenset(
    {
        "sh", "bash", "rbash", "dash", "ash", "ksh", "ksh93", "mksh", "lksh",
        "oksh", "pdksh", "posh", "yash", "zsh", "static-sh", "bash-static",
    }
)  # fmt: skip
#: Shells with a language of their own: their inline or stdin program is not read.
_OTHER_SHELLS: frozenset[str] = frozenset(
    {"csh", "tcsh", "fish", "nu", "xonsh", "elvish", "pwsh", "powershell", "rc", "es"}
)
_SHELLS: frozenset[str] = _POSIX_SHELLS | _OTHER_SHELLS
#: zsh turns a word that starts with ``=`` into a program's path (``=rm`` is ``/bin/rm``).
_ZSH_EQUALS = re.compile(r"(?:^|[\s;&|(])=")
#: Shell options that take the next word as their value (``bash -o pipefail -c``).
_SHELL_OPTIONS_WITH_VALUE: frozenset[str] = frozenset(
    {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
)
#: A shell option cluster that hands it its program inline (``-c``, ``-lc``).
_SHELL_C_CLUSTER = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
#: A file name that is a program's standard input, and any open descriptor.
_STDIN_PATH = re.compile(r"/dev/stdin|/dev/fd/0|/proc/[^/]+/fd/0")
_DESCRIPTOR_PATH = re.compile(r"/dev/std(?:in|out|err)|/dev/fd/\d+|/proc/[^/]+/fd/\d+")
#: Programs that only filter or show text: a shell name among their arguments
#: is text (``ps aux | grep bash``), not a program they run.
_TEXT_FILTERS: frozenset[str] = frozenset(
    {
        "grep", "egrep", "fgrep", "rg", "ag", "ack", "sort", "uniq", "cut", "tr",
        "head", "tail", "wc", "tee", "cat", "less", "more", "jq", "column", "nl",
        "pgrep", "pkill", "killall", "pidof", "which", "whereis", "type", "man",
        "echo", "printf", "file", "stat", "ls",
    }
)  # fmt: skip
_XARGS_OPTIONS_WITH_VALUE: frozenset[str] = frozenset(
    {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter",
     "--max-args", "--max-procs", "--max-lines", "--max-chars", "--process-slot-var",
     "-J", "-R", "-S"}
)  # fmt: skip
#: ``xargs``'s options that name what it replaces with its input (``-I R``, ``-iR``).
_XARGS_REPLACES = re.compile(r"-[0oprtx]*([Ii])(.*)|--replace(?:=(.*))?", re.DOTALL)
_SETARCH_NAMES: tuple[str, ...] = ("setarch", "linux32", "linux64", "i386", "x86_64", "uname26")
#: Programs that run the command named after them, and those of their options
#: that take the next word as a value (``sudo -u root rm``, ``timeout -s KILL 5
#: rm``, ``xargs -I {} rm``).
_WRAPPERS: dict[str, frozenset[str]] = {
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "env": frozenset(),  # its options: _skip_env_options
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-T", "-R"}),
    "doas": frozenset({"-u", "-C"}),
    "time": frozenset({"-f", "-o"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "xargs": _XARGS_OPTIONS_WITH_VALUE,
    "busybox": frozenset(),
    "toybox": frozenset(),
    "caffeinate": frozenset({"-t", "-w"}),
    "arch": frozenset({"-arch", "-d", "-e"}),  # whole words: _skip_wrappers
    "setsid": frozenset(),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "chrt": frozenset({"-T", "-P", "-D", "--sched-runtime", "--sched-period", "--sched-deadline"}),
    "taskset": frozenset(),
    "flock": frozenset({"-w", "-E", "--timeout", "--wait", "--conflict-exit-code"}),
    "strace": frozenset(
        {"-a", "-b", "-e", "-E", "-I", "-o", "-O", "-p", "-P", "-s", "-S", "-u", "-U", "-X",
         "--abbrev", "--argv0", "--attach", "--columns", "--const-print-style", "--detach-on",
         "--env", "--fault", "--inject", "--interruptible", "--output", "--raw", "--read",
         "--signal", "--status", "--string-limit", "--trace", "--trace-path", "--user",
         "--verbose", "--write"}
    ),
    "watch": frozenset({"-n", "-q", "-s", "--equexit", "--interval", "--shotsdir"}),
    **dict.fromkeys(_SETARCH_NAMES, frozenset()),
    "prlimit": frozenset({"-p", "-o", "--pid", "--output"}),
    "unshare": frozenset(
        {"-S", "-G", "-R", "-w", "-l", "--boottime", "--load-interp", "--map-group",
         "--map-groups", "--map-user", "--map-users", "--monotonic", "--propagation", "--root",
         "--setgid", "--setgroups", "--setuid", "--wd"}
    ),
    "systemd-run": frozenset(
        {"-C", "-E", "-H", "-M", "-p", "-u", "--background", "--capsule", "--description",
         "--expand-environment", "--gid", "--host", "--job-mode", "--json", "--machine",
         "--nice", "--on-active", "--on-boot", "--on-calendar", "--on-startup",
         "--on-unit-active", "--on-unit-inactive", "--path-property", "--property",
         "--service-type", "--setenv", "--slice", "--socket-property", "--timer-property",
         "--uid", "--unit", "--working-directory"}
    ),
}  # fmt: skip
#: GNU tools as Homebrew and BSD ports install them, next to the system's own.
_GNU_NAMES: dict[str, str] = {
    "g" + name: name
    for name in (
        "rm", "unlink", "shred", "dd", "chmod", "chown", "chgrp", "find", "xargs",
        "env", "nice", "nohup", "stdbuf", "time", "timeout",
    )
}  # fmt: skip
#: Wrappers looked past only to a program the line names: with ``$X`` or a
#: shell after them (``caffeinate -i $PY x.py``, ``arch -x86_64 zsh``) they are
#: read as a program with arguments, so they add no :data:`_CANNOT_READ`.
_PLAIN_WRAPPERS: frozenset[str] = frozenset({"toybox", "caffeinate", "arch", *_GNU_NAMES})
#: Wrappers that take words of their own between their options and the
#: command (``timeout 5 rm``, ``chrt -o 0 rm``, ``taskset 0x1 rm``).
_WRAPPER_OPERANDS: dict[str, int] = {"timeout": 1, "chrt": 1, "taskset": 1, "flock": 1}
#: Wrappers the patterns name, kept in front of the command they run, as the
#: name the patterns know: running as root is ``sudo`` (``doas`` too), and
#: ``xargs`` hands the command arguments the line does not show.
_SHOWN_WRAPPERS: dict[str, str] = {"sudo": "sudo", "doas": "sudo", "xargs": "xargs"}
#: Reserved words that come before a command without being one.
_KEYWORDS: frozenset[str] = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until"}
)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
#: Variables whose value a program runs as a command line: prompts bash
#: expands with ``$(…)``, editors, pagers, ``git``'s and ``ssh``'s helpers.
_COMMAND_VARIABLES: frozenset[str] = frozenset(
    {
        "PS0", "PS1", "PS2", "PS3", "PS4", "PROMPT_COMMAND", "LESSOPEN", "LESSCLOSE",
        "EDITOR", "VISUAL", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "PAGER", "GIT_PAGER",
        "MANPAGER", "SYSTEMD_PAGER", "GIT_EXTERNAL_DIFF", "GIT_SSH", "GIT_SSH_COMMAND",
        "GIT_ASKPASS", "SSH_ASKPASS", "SUDO_ASKPASS", "GIT_PROXY_COMMAND", "RSYNC_RSH",
        "BROWSER", "SHELL",
    }
)  # fmt: skip
#: Variables naming a script a shell sources when it starts.
_SCRIPT_VARIABLES: frozenset[str] = frozenset({"BASH_ENV", "ENV"})
#: Builtins that set variables from ``NAME=VALUE`` operands.
_DECLARATIONS: frozenset[str] = frozenset({"export", "declare", "typeset", "readonly", "local"})
#: Programs that start a shell when no command is named (``unshare``,
#: ``doas -s``, ``script``): its program is whatever standard input holds.
_STARTS_A_SHELL: frozenset[str] = frozenset(
    {
        "unshare", "nsenter", "chroot", "script", "su", "runuser", "sudo", "doas",
        "newgrp", "sg", "firejail", "systemd-nspawn", "machinectl", "nix-shell",
        "toolbox", "distrobox",
    }
)  # fmt: skip
#: A program run from these is the running shell itself (``/proc/self/exe``)
#: or a descriptor, not a program named in the text.
_SELF_EXEC_PATHS = ("/proc/", "/dev/")

#: Interpreters, and the short options that hand them their program inline
#: (``python3 -c``, ``node -e``/``-p``, ``perl -e``/``-E``, ``ruby -e``,
#: ``php -r``). ``--eval``/``--print`` and ``deno eval`` are checked by name.
_INTERPRETER = re.compile(r"(python|pypy|node|nodejs|deno|bun|perl|ruby|php)(?:\d+(?:\.\d+)*)?")
_INLINE_PROGRAM_LETTERS: dict[str, str] = {
    "python": "c", "pypy": "c", "node": "ep", "nodejs": "ep", "bun": "ep",
    "perl": "eE", "ruby": "e", "php": "r", "deno": "",
}  # fmt: skip
#: File APIs that delete, as an inline program spells them: Python's
#: ``shutil.rmtree``, ``os.remove``/``unlink``/``rmdir``/``removedirs`` and
#: ``Path.unlink``/``rmdir``; Node's ``fs.rm``/``rmSync``/``unlink(Sync)``/
#: ``rmdir(Sync)``; Deno's ``Deno.remove(Sync)``; Ruby's ``FileUtils.rm*``/
#: ``remove*`` and ``File.delete``; Perl's and PHP's ``unlink``/``rmdir`` and
#: ``File::Path``'s ``rmtree``; and ``"rm"`` handed to a subprocess as a word
#: of its own.
_INLINE_DELETES = re.compile(
    r"\b(?:rmtree|remove_tree|removedirs|rmSync|rmdirSync|unlinkSync|unlink|rmdir)\b"
    r"|\bos\s*\.\s*remove\b"
    r"|\.\s*rm\s*\("
    r"|\bFileUtils\s*\.\s*(?:rm|remove)"
    r"|\b(?:File|Dir)\s*\.\s*delete\b"
    r"|\bDeno\s*\.\s*remove"
    r"|[\"'](?:/bin/|/usr/bin/)?(?:rm|shred)[\"'\s]"
)

#: What makes the scratch-``rm`` exemption's simple split of a line differ from
#: the shell's: any ``$`` but a plain parameter (``$NAME``, ``${NAME}``, or one
#: of ``$?``, ``$#``, ``$$``, ``$-``, ``$@``, ``$*``, ``$0``…``$9``):
#: a substitution, ``$'…'``, ``$"…"``, a parameter with an operator,
#: arithmetic, ``$!`` (a ``!`` an interactive shell may read as history),
#: zsh's ``$=``/``$~``/``${(…)…}``; a backtick, a heredoc, a
#: process substitution, or ``eval``. A plain parameter's value is never read
#: as syntax (no quote, operator or separator in it counts), so it leaves the
#: split as written; an ``rm`` it is part of has no exemption anyway
#: (:data:`_SCRATCH_RM_UNSAFE_CHARS`). A shell's ``-c`` is found by reading
#: (:attr:`_Reading.runs_inline_shell`). Scanned left to right, so ``$$`` is
#: one parameter and the ``$(`` in ``$$$(…)`` is still seen; ``$$(`` is read
#: as a blind spot too, whichever way a shell takes it.
_SCRATCH_BLIND_SPOTS = re.compile(
    r"\$(?:\$(?!\()|[A-Za-z_0-9?#@*-]|\{[A-Za-z_][A-Za-z0-9_]*\})"
    r"|(?P<blind>\$|`|<<|[<>]\(|\beval\b)"
)


def _has_scratch_blind_spot(text: str) -> bool:
    """Whether *text* has any of :data:`_SCRATCH_BLIND_SPOTS`' blind spots."""
    return any(match.group("blind") for match in _SCRATCH_BLIND_SPOTS.finditer(text))


_PLAIN_RUN = re.compile(r"[^ \t\n;&|()<>\\'\"$`*?\[{]+")
#: An unquoted ``~`` just after an ``=``, a ``:`` or an unquoted ``{`` or ``,``.
_TILDE = re.compile(r"(?<=[=:\ue000\ue001])~")
_DOUBLE_QUOTED_RUN = re.compile(r"[^\"\\$`]+")
_HEREDOC_RUN = re.compile(r"[^\\$`]+")
_ANSI_C_RUN = re.compile(r"[^'\\]+")
_PARAMETER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
_REDIRECT_OPERATOR = re.compile(r"&>>|&>|<<<|<<-|<<|<>|<&|>&|>>|>\||[<>]\(|<|>")
_CONTROL_OPERATOR = re.compile(r";;&|;;|;&|&&|\|\||\|&|[;&|]")
_ANSI_C_SIMPLE: dict[str, str] = {
    "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
    "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?",
}  # fmt: skip
_ANSI_C_NUMBER = {
    "x": re.compile(r"[0-9A-Fa-f]{1,2}"),
    "u": re.compile(r"[0-9A-Fa-f]{1,4}"),
    "U": re.compile(r"[0-9A-Fa-f]{1,8}"),
}
_OCTAL = re.compile(r"[0-7]{1,3}")

#: Unquoted ``{``, ``,`` and ``}`` as the lexer keeps them in a word, so brace
#: expansion (:func:`_expand_braces`) tells them from quoted ones. Characters
#: of Unicode's private use area: a line that holds one cannot be read.
_BRACE_OPEN, _BRACE_COMMA, _BRACE_CLOSE = "\ue000", "\ue001", "\ue002"
_BRACE_MARKS = re.compile("[\ue000-\ue002]")
_BRACE_IN_PLAIN_TEXT = str.maketrans({",": _BRACE_COMMA, "}": _BRACE_CLOSE})
_BRACE_LITERAL = str.maketrans({_BRACE_OPEN: "{", _BRACE_COMMA: ",", _BRACE_CLOSE: "}"})
#: ``{1..9}``, ``{a..e}``, ``{0..20..5}``: a sequence expression.
_BRACE_SEQUENCE = re.compile(r"(-?\d{1,6}|[A-Za-z])\.\.(-?\d{1,6}|[A-Za-z])(?:\.\.(-?\d{1,6}))?")
#: How many words one word may expand into; more cannot be read.
_MAX_BRACE_WORDS = 64
#: How many characters brace expansion may go over for one line.
_BRACE_BUDGET = 4 * MAX_CLASSIFIED_COMMAND_CHARS


class _UnreadableError(Exception):
    """The line hides what it runs from this reader (:data:`_CANNOT_READ`)."""


#: The ``${…}`` forms read exactly: a name, special parameter, positional
#: parameter or ``[@]``/``[*]``/``[N]`` element, with ``#`` for its length, and
#: an operator from POSIX or bash's case and pattern forms whose word has no
#: quote, escape, brace or substitution, only plain ``$NAME``/``${NAME}``.
#: Its first ``}`` closes it. Any other form (``${!x}``, ``${x@P}``,
#: ``${ cmd; }``, a quoted word) runs or decides more than this reader models.
_PARAMETER_EXPANSION = re.compile(
    r"\$\{#?(?:[A-Za-z_][A-Za-z0-9_]*(?:\[(?:[@*]|[0-9]+)\])?|[0-9]+|[@*#?$!-])"
    r"(?:(?::?[-=+?]|##?|%%?|/[/#%]?|\^\^?|,,?)"
    r"(?:[^{}'\"\\$`]|\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\}))*"
    r"|:[0-9]+(?::[0-9]+)?)?\}"
)
#: ``{NAME}`` in front of a redirection: the shell picks the descriptor and
#: stores it in NAME (as the lexer keeps it, with :data:`_BRACE_OPEN` marks).
_NAMED_DESCRIPTOR = re.compile("\ue000[A-Za-z_][A-Za-z0-9_]*\ue002")
#: Redirections that open a descriptor for reading or as a copy of another.
_INPUT_REDIRECTS: frozenset[str] = frozenset({"<", "<&", "<>"})
#: Redirections that only write to the file their target names.
_OUTPUT_REDIRECTS: frozenset[str] = frozenset({">", ">>", ">|", "&>", "&>>"})


def _brace_group(raw: str) -> tuple[int, int, list[int]] | None:
    """The first ``{…}`` in *raw* that brace expansion expands: its open, close and commas.

    Claim: as bash does, each ``}`` closes the nearest open ``{`` before it, and
    a pair expands when a ``,`` stands directly inside it (not in an inner
    pair) or it holds a sequence (``{1..3}``); any other brace is literal.
    """
    stack: list[tuple[int, list[int]]] = []
    best: tuple[int, int, list[int]] | None = None
    for mark in _BRACE_MARKS.finditer(raw):
        at, ch = mark.start(), mark.group()
        if ch == _BRACE_OPEN:
            stack.append((at, []))
        elif ch == _BRACE_COMMA:
            if stack:
                stack[-1][1].append(at)
        elif stack:
            start, commas = stack.pop()
            body = raw[start + 1 : at]
            if (commas or _BRACE_SEQUENCE.fullmatch(body)) and (best is None or start < best[0]):
                best = (start, at, commas)
    return best


def _brace_sequence(body: str) -> list[str]:
    """The words a sequence expression (:data:`_BRACE_SEQUENCE`) stands for."""
    match = _BRACE_SEQUENCE.fullmatch(body)
    assert match is not None
    first, last, step_text = match.groups()
    step = abs(int(step_text or "1")) or 1
    numeric = first.lstrip("-").isdigit()
    if numeric != last.lstrip("-").isdigit():
        return ["{" + body + "}"]  # ``{1..a}`` is not a sequence
    low, high = (int(first), int(last)) if numeric else (ord(first), ord(last))
    if abs(high - low) // step + 1 > _MAX_BRACE_WORDS:
        raise _UnreadableError
    values = range(low, high + (1 if high >= low else -1), step if high >= low else -step)
    return [str(value) if numeric else chr(value) for value in values]


def _expand_braces(raw: str, budget: list[int]) -> list[str]:
    """*raw* (a word with :data:`_BRACE_OPEN` marks) after brace expansion, as bash does it.

    Claim: ``pre{a,b}post`` is ``preapost prebpost``, groups nest and multiply
    left to right, and a brace that is not a group (:func:`_brace_group`)
    stays as it is. More than :data:`_MAX_BRACE_WORDS` words, or more work
    than *budget* (shared by the line) allows, cannot be read.
    """
    budget[0] -= len(raw)
    if budget[0] < 0:
        raise _UnreadableError
    group = _brace_group(raw)
    if group is None:
        return [raw.translate(_BRACE_LITERAL)]
    start, end, commas = group
    prefix, suffix = raw[:start].translate(_BRACE_LITERAL), raw[end + 1 :]
    if commas:
        bounds = [start, *commas, end]
        choices = [raw[a + 1 : b] for a, b in zip(bounds, bounds[1:], strict=False)]
    else:
        choices = _brace_sequence(raw[start + 1 : end])
    words: list[str] = []
    for choice in choices:
        for tail in _expand_braces(choice + suffix, budget):
            words.append(prefix + tail)
            if len(words) > _MAX_BRACE_WORDS:
                raise _UnreadableError
    return words


@dataclass
class _Word:
    """One word of a command as the shell will pass it."""

    text: str = ""
    #: A quote or an escape was taken out: the word is not spelled as written.
    quoted: bool = False
    #: Part of it is filled in when the command runs (``$VAR``, ``$(…)``).
    unknown: bool = False
    #: Part of it is another command's output (``$(…)``, backticks, ``<(…)``).
    runs: bool = False
    #: A ``$VAR``, ``$(…)`` or backtick outside quotes: the shell may split it into several words.
    splits: bool = False
    #: An unquoted ``*``, ``?``, ``[`` or ``{``: the shell may expand it.
    globs: bool = False
    #: An unquoted ``~`` the shell may replace with a directory (``$HOME``,
    #: ``$PWD``, ``$OLDPWD``, a user's home, the directory stack).
    tilde: bool = False
    #: ``<(…)`` or ``>(…)``: a file name standing for a command's output.
    process: bool = False
    #: One of the words brace expansion made of a word (``{a,b}``).
    braces: bool = False
    #: The redirection operator this word is, or is the target of; ``""`` if neither.
    redirect: str = ""
    parts: list[str] = field(default_factory=list)


@dataclass
class _Command:
    """One simple command: its words, where it stands, and what follows it."""

    words: list[_Word] = field(default_factory=list)
    start: int = -1
    end: int = -1
    #: The control operator after it (``;``, ``&&``, ``|``, a newline, ``)``).
    sep: str = ""
    #: Its standard input is redirected from something other than a heredoc
    #: or here-string written in it (``< x``, ``<&3``, ``<> x``).
    stdin_redirect: bool = False
    #: Its standard input is the output of the command before it (``a | b``).
    piped: bool = False
    #: Heredoc bodies and here-strings: text its program reads on stdin.
    inputs: list[_Word] = field(default_factory=list)
    #: How many ``$(…)``, backticks or ``<(…)`` it is inside; 0 on the line itself.
    nesting: int = 0
    #: It stands inside ``((…))`` or ``$((…))``: its words are an expression.
    arithmetic: bool = False

    @property
    def stdin_unknown(self) -> bool:
        """Its standard input is something the line does not spell out."""
        return self.piped or self.stdin_redirect


class _Lexer:
    """Splits a command line into :class:`_Command` objects, the way the shell does.

    One pass over the text, each character looked at a bounded number of
    times. It takes out quotes and escapes, decodes ``$'…'``, reads the
    commands inside ``$(…)``, backticks and ``<(…)`` as commands of their own,
    keeps heredoc bodies out of the command stream, and skips comments.

    It fails closed: syntax it does not model exactly goes through
    :meth:`_unmodelled`, and the line cannot be read.

    With *structure_only* it reads only where quotes, substitutions, heredocs
    and lines begin and end (:func:`leaves_shell_waiting`): what does not move
    them (brace expansion, a ``{NAME}`` descriptor, the target of a redirection
    other than a heredoc, a ``$'…'`` code point) is not checked, and the words
    are not to be trusted. A heredoc's delimiter decides where its body ends,
    so one with a substitution in it is checked in both modes.

    With *hash_is_text*, a ``#`` at the start of a word is text, not a comment,
    as interactive zsh reads it (:data:`CommentRule`).
    """

    def __init__(
        self, text: str, *, structure_only: bool = False, hash_is_text: bool = False
    ) -> None:
        if _BRACE_MARKS.search(text) and not structure_only:
            raise _UnreadableError
        self.text = text
        self.structure_only = structure_only
        self.hash_is_text = hash_is_text
        #: A ``#`` at the start of a word was skipped as a comment.
        self.comments = False
        #: Where each such comment starts and its line ends, and whether it
        #: stands inside a substitution (:func:`_hash_moves_lines`).
        self.comment_spans: list[tuple[int, int, bool]] = []
        self._brace_budget = [_BRACE_BUDGET]
        self.i = 0
        self.commands: list[_Command] = []
        self._target = ""
        #: The descriptor the pending redirection is for (``3<<E``); ``""`` if none.
        self._target_fd = ""
        #: (command, delimiter, strip tabs, expands, feeds standard input, nesting)
        self._heredocs: list[tuple[_Command, str, bool, bool, bool, int]] = []
        #: Where each heredoc body of the line itself starts and ends, its
        #: delimiter line included (:func:`_constant_programs`).
        self.heredoc_spans: list[tuple[int, int]] = []
        self._backticks = 0
        self._nesting = 0
        #: How many parentheses of a ``((`` or ``$((`` are open here.
        self._arithmetic = 0
        #: A quote left open or a ``\\`` at the very end: text the shell refuses.
        self.unterminated = False
        #: The text ends in a backslash-newline the shell joins to the next line.
        self.continued = False
        #: A heredoc whose delimiter line the text has not reached yet.
        self.heredoc_open = False
        #: A line ends inside a word (a quote, ``$'…'``, ``${…}``, an escaped
        #: newline) or a heredoc starts on it, and text follows: the next line
        #: is not read as commands (:func:`_read_line`).
        self.spans_lines = False

    def _spans(self, start: int, end: int) -> None:
        """Note a newline in ``text[start:end]``, inside a word, that text follows."""
        newline = self.text.find("\n", start, end)
        if 0 <= newline < len(self.text) - 1:
            self.spans_lines = True

    @staticmethod
    def _unmodelled() -> NoReturn:
        """The one way out for syntax this reader does not model exactly.

        Claim: what the shell runs is then not known here, so the line asks
        (:data:`_CANNOT_READ`). That covers: nesting deeper than
        :data:`_MAX_SUBSTITUTION_NESTING`; escapes inside backticks; ``${…}``
        beyond :data:`_PARAMETER_EXPANSION` (``${ cmd; }``, ``${x@P}``,
        ``${!x}``, a quoted word); ``$[…]``; ``case`` inside a substitution,
        whose ``)`` closes nothing it opened; a heredoc still waiting for its
        body when a substitution reaches a newline, or started inside one and
        left open; a substitution never closed; a redirection target or
        heredoc delimiter with a substitution in it (``<(…)`` too, for a
        delimiter); a
        redirection with no word after it (``> ;``, ``>#x``, ``> >x``); a
        ``{NAME}`` descriptor; an undecodable ``$'…'``.
        """
        raise _UnreadableError

    def _unchecked(self) -> None:
        """:meth:`_unmodelled`, for syntax that ends no quote, substitution,
        heredoc or line: skipped when reading *structure_only*."""
        if not self.structure_only:
            self._unmodelled()

    def read(self, nesting: int = 0, closer: str = "", *, arithmetic: bool = False) -> None:
        if nesting > _MAX_SUBSTITUTION_NESTING:
            self._unmodelled()
        outer_nesting, self._nesting = self._nesting, nesting
        outer_arithmetic, self._arithmetic = self._arithmetic, int(arithmetic)
        # A substitution is a command line of its own: a redirection waiting
        # for its target outside it does not take a word from inside it.
        target, target_fd = self._target, self._target_fd
        self._target = self._target_fd = ""
        self._read(nesting, closer)
        if self._target:
            self._unchecked()
        if closer and any(h[-1] >= nesting for h in self._heredocs):
            self._unmodelled()
        self._target, self._target_fd = target, target_fd
        self._nesting = outer_nesting
        self._arithmetic = outer_arithmetic

    def _read(self, nesting: int, closer: str) -> None:
        text, n = self.text, len(self.text)
        cmd = _Command(nesting=nesting, arithmetic=self._arithmetic > 0)
        word: _Word | None = None
        parens = 0
        closed = not closer
        while self.i < n:
            ch = text[self.i]
            if closer and ch == closer and (closer == "`" or parens == 0):
                self.i += 1
                closed = True
                break
            if word is None and ch == "#" and not self.hash_is_text:
                self.comments = True
                newline = text.find("\n", self.i)
                end = n if newline < 0 else newline
                self.comment_spans.append((self.i, end, nesting > 0))
                self.i = end
            elif ch in "<>" or (ch == "&" and text.startswith(">", self.i + 1)):
                self._redirect(cmd, word, nesting)
                word = None
            elif ch in " \t\n;&|()":
                self._finish(cmd, word)
                word = None
                cmd = self._operator(cmd, nesting)
                if ch == "(" and closer == ")":
                    parens += 1
                elif ch == ")" and closer == ")":
                    parens -= 1
            else:
                if word is None:
                    word = _Word()
                    if cmd.start < 0:
                        cmd.start = self.i
                self._word_char(word, nesting)
        if not closed:
            self._unmodelled()  # ``$(`` or a backtick the text never closes
        self._finish(cmd, word)
        self._next(cmd, "\n" if closer else "")

    def _operator(self, cmd: _Command, nesting: int) -> _Command:
        """Step over a blank or a control operator; an operator ends *cmd*."""
        text = self.text
        ch = text[self.i]
        if ch in " \t":
            self.i += 1
            return cmd
        if self._target:
            self._unchecked()  # ``> ;``: a redirection with no target
            self._target = self._target_fd = ""
        if ch == "\n":
            if any(heredoc[-1] < nesting for heredoc in self._heredocs):
                # The heredoc's body is the next line of the outer text.
                self._unmodelled()
            self.i += 1
            cmd = self._next(cmd, "\n")
            self._read_heredoc_bodies(nesting)
            return cmd
        if ch in "()":
            if ch == "(" and (self._arithmetic or text.startswith("((", self.i)):
                self._arithmetic += 1
            elif ch == ")" and self._arithmetic:
                self._arithmetic -= 1
            self.i += 1
            return self._next(cmd, ch)
        match = _CONTROL_OPERATOR.match(text, self.i)
        assert match is not None
        self.i = match.end()
        following = self._next(cmd, match.group())
        following.piped = match.group() in ("|", "|&")
        return following

    def _next(self, cmd: _Command, sep: str) -> _Command:
        following = _Command(nesting=self._nesting, arithmetic=self._arithmetic > 0)
        if cmd.words or cmd.inputs:
            cmd.sep = sep
            self.commands.append(cmd)
        else:
            # ``a | (sh)``: the group's first command still reads the pipe.
            following.piped = cmd.piped
        return following

    def _finish(self, cmd: _Command, word: _Word | None) -> None:
        if word is None:
            return
        raw = "".join(word.parts)
        word.parts = []
        if self._nesting and raw == "case" and not word.quoted:
            self._unmodelled()
        expanded: list[str] = []
        if self._target or _BRACE_OPEN not in raw or self.structure_only:
            word.text = raw.translate(_BRACE_LITERAL)
        else:
            word.text, *expanded = _expand_braces(raw, self._brace_budget)
            word.braces = True
        if self._target:
            word.redirect = self._target
            stdin = self._target_fd == "0" or (not self._target_fd and self._target.startswith("<"))
            heredoc = self._target in ("<<", "<<-")
            if heredoc and word.runs:
                # ``<<$(…)``, ``<< <(…)``: the shell takes the word as written,
                # but its text here is a placeholder, so where the body ends
                # is not known. That moves structure, so it is checked always.
                self._unmodelled()
            if (
                word.runs
                and not word.process
                and not self.structure_only
                and self._target not in _OUTPUT_REDIRECTS
            ):
                # ``< "$(…)"``, ``<<< "$(…)"``, ``>& "$(…)"``: what is read, or
                # which descriptor is copied, depends on a command's output.
                # Output to a file one names (``> "$(…)"``) is read: the
                # command inside is a command of its own, and where output
                # goes is as little known with ``> $f``.
                self._unmodelled()
            if heredoc:
                self._heredocs.append(
                    (cmd, word.text, self._target == "<<-", not word.quoted, stdin, self._nesting)
                )
            elif self._target == "<<<" and stdin:
                cmd.inputs.append(word)
            elif stdin:
                # ``< x``, ``<&3``, ``<> x``, and ``0>&3``, which makes
                # descriptor 3 standard input as well.
                cmd.stdin_redirect = True
            self._target = self._target_fd = ""
        cmd.words.append(word)
        cmd.words.extend(_Word(**{**word.__dict__, "text": text, "parts": []}) for text in expanded)
        cmd.end = self.i

    def _word_char(self, word: _Word, nesting: int) -> None:
        text, ch = self.text, self.text[self.i]
        if ch == "\\":
            word.quoted = True
            escaped = text[self.i + 1 : self.i + 2]
            if self._backticks and escaped in ("`", "$", "\\"):
                self._unmodelled()
            if not escaped:
                self.unterminated = True
            if escaped != "\n":
                word.parts.append(escaped)
            else:
                self._spans(self.i, self.i + 2)
                if self.i + 2 == len(text):
                    self.continued = True
            self.i += 2
        elif ch == "'":
            word.quoted = True
            end = text.find("'", self.i + 1)
            if end < 0:
                end = len(text)
                self.unterminated = True
            word.parts.append(text[self.i + 1 : end])
            self._spans(self.i, end)
            self.i = end + 1
        elif ch == '"':
            word.quoted = True
            self.i += 1
            self._double_quoted(word, nesting, '"')
        elif ch == "$":
            word.splits = word.splits or text[self.i + 1 : self.i + 2] not in ("'", '"')
            self._dollar(word, nesting, in_quotes=False)
        elif ch == "`":
            word.splits = True
            self._backtick(word, nesting)
        else:
            match = _PLAIN_RUN.match(text, self.i)
            if match is None:
                # ``*``, ``?``, ``[`` or ``{``, outside quotes.
                if ch == "{":
                    word.parts.append(_BRACE_OPEN)
                else:
                    word.globs = True
                    word.parts.append(ch)
                self.i += 1
            else:
                run = match.group().translate(_BRACE_IN_PLAIN_TEXT)
                if "~" in run and not word.tilde:
                    word.tilde = self._expands_tilde(word, run)
                word.parts.append(run)
                self.i = match.end()

    @staticmethod
    def _expands_tilde(word: _Word, run: str) -> bool:
        """Whether the shell may replace a ``~`` in *run*, plain text to be added to *word*.

        Claim: bash replaces an unquoted ``~`` that starts a word (``~``,
        ``~/x``, ``~+``, ``~-``, ``~user``, ``~2``), or a word brace expansion
        makes (``{~,x}``), and one just after the ``=`` or a ``:`` of a word
        shaped like an assignment (``a=~``, ``PATH=x:~``). Any ``=`` or ``:``
        is taken as such here, which may flag a word bash leaves alone.
        """
        # An empty quote just before it (``''~``, ``a=""~``): bash leaves it alone.
        before = (word.parts[-1][-1:] or "'") if word.parts else ("'" if word.quoted else "")
        if run[0] == "~" and before in ("", "=", ":", _BRACE_OPEN, _BRACE_COMMA):
            return True
        return _TILDE.search(run, 1) is not None

    def _double_quoted(self, word: _Word, nesting: int, terminator: str) -> None:
        """Inside ``"…"`` (or a heredoc body, with no *terminator*): only ``$``,
        backticks and ``\\`` mean anything."""
        text, n = self.text, len(self.text)
        while self.i < n:
            ch = text[self.i]
            if terminator and ch == terminator:
                self.i += 1
                return
            if ch == "\\":
                escaped = text[self.i + 1 : self.i + 2]
                if self._backticks and escaped in ("`", "$", "\\"):
                    self._unmodelled()
                if escaped in ("$", "`", "\\") or (terminator and escaped == terminator):
                    word.parts.append(escaped)
                    self.i += 2
                elif escaped == "\n":
                    if terminator:
                        self._spans(self.i, self.i + 2)
                    if self.i + 2 == n:
                        self.continued = True
                    self.i += 2
                else:
                    word.parts.append("\\")
                    self.i += 1
            elif ch == "$":
                self._dollar(word, nesting, in_quotes=True)
            elif ch == "`":
                self._backtick(word, nesting)
            else:
                run = (_DOUBLE_QUOTED_RUN if terminator else _HEREDOC_RUN).match(text, self.i)
                assert run is not None
                word.parts.append(run.group())
                if terminator:
                    self._spans(run.start(), run.end())
                self.i = run.end()
        if terminator:
            self.unterminated = True

    def _dollar(self, word: _Word, nesting: int, *, in_quotes: bool) -> None:
        text, i = self.text, self.i
        after = text[i + 1 : i + 2]
        if after == "(":
            word.unknown = word.runs = True
            word.parts.append("$(…)")
            self.i = i + 2
            self.read(nesting + 1, ")", arithmetic=text.startswith("(", i + 2))
        elif after == "{":
            match = _PARAMETER_EXPANSION.match(text, i)
            if match is None:
                self._unmodelled()
            if not self._home_lead(word, match.group() == "${HOME}", in_quotes=in_quotes):
                word.unknown = True
                word.parts.append(match.group())
            self._spans(i, match.end())
            self.i = match.end()
        elif after == "[":
            self._unmodelled()  # ``$[…]``: old arithmetic, which evaluates names
        elif after == "'" and not in_quotes:
            word.quoted = True
            self.i = i + 2
            self._ansi_c(word)
        elif after == '"' and not in_quotes:
            word.quoted = True
            self.i = i + 2
            self._double_quoted(word, nesting, '"')
        elif match := _PARAMETER_NAME.match(text, i + 1):
            if not self._home_lead(word, match.group() == "HOME", in_quotes=in_quotes):
                word.unknown = True
                word.parts.append("$" + match.group())
            self.i = match.end()
        else:
            word.parts.append("$")
            self.i = i + 1

    @staticmethod
    def _home_lead(word: _Word, home: bool, *, in_quotes: bool) -> bool:
        """Read a ``"$HOME"`` that starts *word* as the ``~`` it is, if it is one.

        Claim: in double quotes, ``$HOME`` at the start of a word is one field
        holding the home directory, as an unquoted ``~`` is; neither is split
        or globbed, and either follows a ``HOME`` the line sets. So the word is
        read as ``~`` and what follows (:attr:`_Word.tilde`): a program
        ``"$HOME/bin/x"`` is ``x`` (:func:`_read_command`), and text an
        ``eval`` or ``-c`` runs with it in cannot be read, as with ``~``.
        Unquoted, ``$HOME`` is split on blanks the line may have put in it,
        and anything after an earlier part of the word is not at its start.
        """
        if not (home and in_quotes) or word.parts or word.unknown or word.tilde:
            return False
        word.tilde = True
        word.parts.append("~")
        return True

    def _backtick(self, word: _Word, nesting: int) -> None:
        word.unknown = word.runs = True
        word.parts.append("`…`")
        self.i += 1
        self._backticks += 1
        try:
            self.read(nesting + 1, "`")
        finally:
            self._backticks -= 1

    def _ansi_c(self, word: _Word) -> None:
        """``$'…'``, decoded as bash does. A NUL (bash cuts the word there) or
        a code point that is not one cannot be read."""
        text, n = self.text, len(self.text)
        start = self.i
        while self.i < n:
            ch = text[self.i]
            if ch == "'":
                self._spans(start, self.i)
                self.i += 1
                return
            if ch != "\\":
                match = _ANSI_C_RUN.match(text, self.i)
                assert match is not None
                word.parts.append(match.group())
                self.i = match.end()
                continue
            escape = text[self.i + 1 : self.i + 2]
            value: int | None = None
            if escape in _ANSI_C_SIMPLE:
                word.parts.append(_ANSI_C_SIMPLE[escape])
                self.i += 2
            elif escape and escape in "01234567":
                digits = _OCTAL.match(text, self.i + 1)
                assert digits is not None
                value = int(digits.group(), 8)
                self.i = digits.end()
            elif escape in _ANSI_C_NUMBER and (
                digits := _ANSI_C_NUMBER[escape].match(text, self.i + 2)
            ):
                value = int(digits.group(), 16)
                self.i = digits.end()
            elif escape == "c" and text[self.i + 2 : self.i + 3] in ("'", "\\"):
                # The shell finds the closing quote first, a backslash
                # escaping one character: ``$'\c'`` ends at that quote, and
                # ``\c\`` takes one more. What bash decodes from either is not
                # modelled.
                self.i += 2 if text[self.i + 2] == "'" else 4
                self._unchecked()
            elif escape == "c" and self.i + 2 < n:
                # As bash's TOCTRL: ``\c?`` is DEL, any other the low five bits.
                value = 0x7F if text[self.i + 2] == "?" else ord(text[self.i + 2]) & 0x1F
                self.i += 3
            else:
                word.parts.append("\\" + escape)
                self.i += 2
            if value is not None:
                if value == 0 or value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
                    self._unchecked()
                else:
                    word.parts.append(chr(value))
        self.unterminated = True

    def _redirect(self, cmd: _Command, word: _Word | None, nesting: int) -> None:
        descriptor = ""
        raw = "" if word is None or word.quoted else "".join(word.parts)
        if raw.isascii() and raw.isdigit():
            descriptor = str(int(raw))  # ``00<&3`` is descriptor 0
            word = None  # ``2>``: the descriptor belongs to the operator
        elif _NAMED_DESCRIPTOR.fullmatch(raw) and not self.structure_only:
            self._unmodelled()
        self._finish(cmd, word)
        self._target_fd = descriptor
        match = _REDIRECT_OPERATOR.match(self.text, self.i)
        assert match is not None
        operator = match.group()
        self.i = match.end()
        if self._target and operator not in ("<(", ">("):
            self._unchecked()  # ``> >x``: a redirection with no target
        if cmd.start < 0:
            cmd.start = match.start()
        if operator in ("<(", ">("):
            process = _Word(unknown=True, runs=True, process=True, parts=[operator + "…)"])
            self.read(nesting + 1, ")")
            self._finish(cmd, process)
            return
        cmd.words.append(_Word(text=operator, redirect=operator))
        self._target = operator

    def _read_heredoc_bodies(self, nesting: int) -> None:
        """The heredocs started on the line just ended: their bodies are input, not commands.

        An unquoted delimiter means the body is expanded like ``"…"``, so the
        commands of its ``$(…)`` and backticks are read.
        """
        text, n = self.text, len(self.text)
        if self._heredocs:
            self._spans(self.i - 1, self.i)
        for cmd, delimiter, strip_tabs, expands, stdin, _ in self._heredocs:
            lines: list[str] = []
            body_start = self.i
            while True:
                if self.i >= n:
                    if nesting:
                        # Inside ``$(…)`` the shell may end the body at
                        # ``E)``; where it ends is not known here.
                        self._unmodelled()
                    self.heredoc_open = True
                    break
                newline = text.find("\n", self.i)
                line_end = n if newline < 0 else newline
                line = text[self.i : line_end]
                self.i = line_end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            if not nesting:
                self.heredoc_spans.append((body_start, self.i))
            body = _Word(text="\n".join(lines))
            if expands:
                inner = _Lexer(
                    body.text, structure_only=self.structure_only, hash_is_text=self.hash_is_text
                )
                inner._double_quoted(body, nesting, "")
                self.comments = self.comments or inner.comments
                self.comment_spans.extend(
                    (start + body_start, end + body_start, True)
                    for start, end, _ in inner.comment_spans
                )
                body.text = "".join(body.parts)
                body.parts = []
                for command in inner.commands:
                    if command.start >= 0:
                        # Where it stands in this text, as every other command says.
                        command.start += body_start
                        command.end += body_start
                self.commands.extend(inner.commands)
            if stdin:
                cmd.inputs.append(body)
        self._heredocs.clear()


def _program_name(word: _Word) -> str:
    """The program *word* names, without its directory (``/bin/rm`` and ``grm`` are ``rm``)."""
    name = word.text.rsplit("/", 1)[-1]
    return _GNU_NAMES.get(name, name)


def _shell_name(word: _Word) -> str | None:
    """The shell *word* runs (:data:`_SHELLS`); ``None`` if not one.

    A version or ``.exe`` after the name is taken off (``bash5.2``, ``pwsh-7``,
    ``pwsh.exe``).
    """
    name = _program_name(word).lower().removesuffix(".exe")
    if name not in _SHELLS:
        name = name.rstrip("0123456789.").removesuffix("-")
    return name if name in _SHELLS else None


#: ``env``'s long options, which GNU lets a command abbreviate to any unique
#: prefix, and which of them take a value.
_ENV_LONG_OPTIONS: dict[str, bool] = {
    "ignore-environment": False, "null": False, "unset": True, "chdir": True,
    "split-string": True, "argv0": True, "block-signal": False,
    "default-signal": False, "ignore-signal": False, "list-signal-handling": False,
    "debug": False, "help": False, "version": False,
}  # fmt: skip
#: ``env``'s short options that take a value, in the same word or the next.
_ENV_SHORT_WITH_VALUE = frozenset("uCSa")
#: ``env -S``'s escapes outside single quotes, as GNU ``env`` decodes them.
#: ``\_`` is a space inside ``"…"`` and a word break outside; ``\c`` (stop)
#: and ``${VAR}`` are not read here.
_ENV_SPLIT_ESCAPES: dict[str, str] = {
    "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
    "\\": "\\", "'": "'", '"': '"', "#": "#", "$": "$", "_": " ",
}  # fmt: skip
_ENV_SPLIT_BLANKS = " \t\n\v\f\r"


def _env_split(word: _Word) -> list[_Word]:
    """The words ``env -S TEXT`` splits TEXT into, by GNU ``env``'s rules.

    Claim: outside quotes a blank or ``\\_`` ends a word and ``#`` at the start
    of one ends the text; ``'…'`` keeps everything but ``\\\\`` and ``\\'``;
    ``"…"`` and bare text decode :data:`_ENV_SPLIT_ESCAPES`. A ``$`` (``env``
    expands ``${VAR}`` itself), ``\\c``, any other escape, an unclosed quote or
    text the outer shell fills in cannot be read.
    """
    if word.unknown or word.tilde:
        raise _UnreadableError
    text, n = word.text, len(word.text)
    words: list[_Word] = []
    current: list[str] = []
    in_word = False
    i = 0

    def escape(at: int, quote: str) -> str:
        code = text[at + 1 : at + 2]
        if quote == "'":
            return code if code in ("\\", "'") else "\\" + code
        if code not in _ENV_SPLIT_ESCAPES:
            raise _UnreadableError
        return _ENV_SPLIT_ESCAPES[code]

    while i < n:
        ch = text[i]
        if ch in _ENV_SPLIT_BLANKS or (ch == "\\" and text[i + 1 : i + 2] == "_"):
            if in_word:
                words.append(_Word(text="".join(current), quoted=True))
                current, in_word = [], False
            i += 2 if ch == "\\" else 1
        elif ch == "#" and not in_word:
            break
        elif ch in "'\"":
            in_word = True
            i += 1
            while i < n and text[i] != ch:
                if text[i] == "$" and ch == '"':
                    raise _UnreadableError
                if text[i] == "\\":
                    current.append(escape(i, ch))
                    i += 2
                else:
                    current.append(text[i])
                    i += 1
            if i >= n:
                raise _UnreadableError
            i += 1
        elif ch == "$":
            raise _UnreadableError
        else:
            in_word = True
            if ch == "\\":
                current.append(escape(i, ""))
                i += 2
            else:
                current.append(ch)
                i += 1
    if in_word:
        words.append(_Word(text="".join(current), quoted=True))
    return words


def _skip_env_options(words: list[_Word], i: int) -> tuple[int, bool]:
    """Step over ``env``'s options from ``words[i]``, splicing in what ``-S`` splits.

    Claim: GNU ``env`` reads a cluster (``-iS``, ``-vS TEXT``), a long option
    or a unique prefix of one (``--split-string=TEXT``, ``--sp TEXT``), and
    ``-`` (``-i``). The words ``-S`` splits (:func:`_env_split`) go back in
    where it stood, as ``env`` itself does, so they may hold more options.
    Returns the index of the first word after the options, and whether ``-S``
    was used. *words* is changed in place.
    """
    split = False
    while i < len(words):
        word = words[i]
        option = word.text
        if option == "-":
            i += 1
            continue
        if not option.startswith("-"):
            break
        i += 1
        if option == "--":
            break
        value: _Word | None = None
        takes_value = is_split = False
        if option.startswith("--"):
            key, equals, inline = option[2:].partition("=")
            names = [name for name in _ENV_LONG_OPTIONS if name.startswith(key)]
            if len(names) == 1:
                takes_value = _ENV_LONG_OPTIONS[names[0]]
                is_split = names[0] == "split-string"
            if takes_value and equals:
                value = _Word(text=inline, unknown=word.unknown or word.tilde)
        else:
            for at, letter in enumerate(option[1:], start=2):
                if letter in _ENV_SHORT_WITH_VALUE:
                    takes_value, is_split = True, letter == "S"
                    if option[at:]:
                        value = _Word(text=option[at:], unknown=word.unknown or word.tilde)
                    break
        if takes_value and value is None and i < len(words):
            value = words[i]
            i += 1
        if is_split and value is not None:
            words[i:i] = _env_split(value)
            split = True
    return i, split


def _value_follows(option: str, with_value: frozenset[str]) -> bool:
    """Whether a wrapper's *option* word takes the next word as its value.

    Claim: in a ``-`` cluster the first letter that takes a value takes the
    rest of the word, or the next one when it is the last (``-0n 1``); a long
    option may be cut short (``--max-a 1``) and may hold its value (``=``).
    """
    if option.startswith("--"):
        return "=" not in option and any(name.startswith(option) for name in with_value)
    for at, letter in enumerate(option[1:], start=2):
        if "-" + letter in with_value:
            return at == len(option)
    return False


def _as_sh_reads(words: list[_Word]) -> list[_Word]:
    """*words*, joined into text for ``sh -c``, with the variables in it to be read there.

    Claim: read as ``sh`` reads it, the text shows where a variable of the line
    (``watch "ls $DIR"``) stands: as an argument it is one filled in at run
    time, as the program it cannot be read. Its quotes are not around the
    variable (``watch "'$X' y"``: the value is put in first), so a single quote
    is read as a double one, in which a variable counts as filled in. Text that
    mixes quotes or holds a backslash, or a command's output, stays unknown.
    A value that ends the command and starts another is not noticed.
    """
    text = " ".join(word.text for word in words)
    if (
        not any(word.unknown or word.tilde for word in words)
        or any(word.runs or word.process for word in words)
        or "\\" in text
        or ("'" in text and '"' in text)
    ):
        return words
    return [_Word(text=text.replace("'", '"'), quoted=True)]


def _wrapped_command(name: str, options: list[_Word], words: list[_Word]) -> list[_Word]:
    """*words*, what wrapper *name* is given after its *options*, as the command it runs.

    Claim: ``watch`` joins them into text for ``sh -c``, as ``eval`` does,
    unless ``-x`` is among its options; ``flock FILE -c TEXT`` runs ``sh -c
    TEXT`` (both read by :func:`_as_sh_reads`); and a program ``xargs`` puts
    its input into (``-I {} {}``) is filled in when it runs.
    """
    if not words:
        return words
    if name == "watch":
        executes = any(re.fullmatch(r"-[^nqs-]*x.*|--exec", word.text) for word in options)
        return words if executes else [_Word(text="eval"), *_as_sh_reads(words)]
    if name == "flock" and words[0].text in ("-c", "--command"):
        return [_Word(text="sh"), _Word(text="-c"), *_as_sh_reads(words[1:2]), *words[2:]]
    if name == "xargs":
        for at, word in enumerate(options):
            match = _XARGS_REPLACES.fullmatch(word.text)
            if match is None:
                continue
            replaced = match.group(2) or match.group(3)
            if not replaced:
                replaced = options[at + 1].text if match.group(1) == "I" else "{}"
            if replaced in words[0].text:
                return [replace(words[0], unknown=True), *words[1:]]
    return words


def _skip_wrappers(
    words: list[_Word],
) -> tuple[list[_Word], list[str], bool, list[_Word]]:
    """The command a wrapper runs, the wrappers to show with it, whether ``env -S`` split it,
    and the variables set for it.

    Claim: ``VAR=x``, a reserved word (``if``, ``!``) and the wrappers of
    :data:`_WRAPPERS` with their options come before the program that runs, so
    ``env -i A=1 nice -n 5 rm x`` runs ``rm x``. The wrappers in
    :data:`_SHOWN_WRAPPERS` are kept so the reading still says ``sudo`` or
    ``xargs``. ``command -v rm`` only looks ``rm`` up, so it runs nothing.
    ``env``'s options are read by :func:`_skip_env_options`, and after them
    any word with ``=`` sets a variable, whatever its name, as ``env`` reads it.
    A wrapper of :data:`_PLAIN_WRAPPERS` is itself the program when what it
    runs is a shell or not spelled out.
    """
    words = list(words)
    shown: list[str] = []
    assignments: list[_Word] = []
    split = after_env = False
    plain: tuple[list[_Word], list[str], bool, list[_Word]] | None = None
    i = 0
    while i < len(words):
        word = words[i]
        if _ASSIGNMENT.match(word.text) or (after_env and "=" in word.text):
            assignments.append(word)
            i += 1
            continue
        after_env = False
        if not word.quoted and word.text in _KEYWORDS:
            i += 1
            continue
        if not word.quoted and word.text == "function":
            i += 2  # ``function NAME { …; }``: the body follows the name
            continue
        if not word.quoted and word.text == "coproc":
            # ``coproc CMD`` runs CMD; ``coproc NAME { …; }`` names a group first.
            i += 2 if i + 2 < len(words) and words[i + 2].text == "{" else 1
            continue
        name = _program_name(word)
        options = _WRAPPERS.get(name)
        if options is None:
            if plain is not None and (_filled_in(word) or _shell_name(word) is not None):
                return plain
            return words[i:], shown, split, assignments
        if plain is None and word.text.rsplit("/", 1)[-1] in _PLAIN_WRAPPERS:
            plain = words[i:], list(shown), split, list(assignments)
        if name == "command" and i + 1 < len(words) and words[i + 1].text in ("-v", "-V"):
            return [], shown, split, assignments
        if name in _SHOWN_WRAPPERS and _SHOWN_WRAPPERS[name] not in shown:
            shown.append(_SHOWN_WRAPPERS[name])
        i += 1
        if name == "env":
            i, env_split = _skip_env_options(words, i)
            split = split or env_split
            after_env = True
            continue
        if name == "setarch" and i < len(words) and not words[i].text.startswith("-"):
            i += 1  # the architecture comes first
        first = i
        while i < len(words) and words[i].text.startswith("-") and words[i].text != "-":
            option = words[i].text
            i += 1
            if option == "--":
                break
            # ``arch``'s options are words, not clusters: ``-arm64e`` holds no ``-e``.
            takes_next = option in options if name == "arch" else _value_follows(option, options)
            if takes_next and i < len(words):
                i += 1
        given = words[first:i]
        i += _WRAPPER_OPERANDS.get(name, 0)  # ``timeout``'s duration, ``flock``'s file
        words[i:] = _wrapped_command(name, given, words[i:])
    return [], shown, split, assignments


def _stdin_program(cmd: _Command) -> tuple[list[_Word], bool]:
    """What a program that reads its code from standard input runs, and whether it is unreadable.

    Claim: that code is the command's own heredoc or here-string when it has
    one and nothing else feeds its standard input. Fed by a pipe, a ``<``,
    ``<&`` or ``<>`` redirect, or with nothing written in the command (its
    input may come from a group or loop around it, ``{ sh; } <<E``), the code
    is not in the text that is read.
    """
    if cmd.inputs and not cmd.stdin_unknown:
        return list(cmd.inputs), False
    return [], True


def _names_a_file_it_runs(word: _Word) -> bool:
    """Whether *word*, as the script a shell or interpreter is handed, is a file named in the text.

    ``-``, ``/dev/stdin`` and ``/proc/self/fd/0`` are its standard input; another
    descriptor (``/dev/fd/3``) or ``<(…)`` is text the line does not show.
    """
    return not (word.process or word.text == "-" or _DESCRIPTOR_PATH.fullmatch(word.text))


def _program_from_operand(word: _Word, cmd: _Command) -> tuple[list[_Word], bool]:
    """The code a shell, ``source`` or an interpreter runs when *word* names its script."""
    if _names_a_file_it_runs(word):
        return [], False
    if word.text == "-" or _STDIN_PATH.fullmatch(word.text):
        return _stdin_program(cmd)
    return [], True


def _shell_options(words: list[_Word]) -> tuple[int, bool, bool, _Word | None]:
    """Where the shell *words* start with has its first operand, and what its options say.

    Returns that index, whether it runs inline text (``-c``, ``-ec``,
    ``--command``), whether it reads its program from stdin (``-s``), and the
    text ``--command=TEXT`` hands it, if that is how it got it. An option
    cluster with ``o``/``O`` takes the next word (``bash -euo pipefail``).
    """
    i = 1
    inline = stdin = False
    while i < len(words):
        option = words[i].text
        if option in ("--", "-"):
            i += 1
            break
        if not option.startswith(("-", "+")) or option == "+":
            break
        i += 1
        if option.startswith("--"):
            if option.startswith("--command"):
                inline = True
                if "=" in option:
                    value = _Word(
                        text=option.partition("=")[2],
                        unknown=words[i - 1].unknown or words[i - 1].tilde,
                    )
                    return i, True, stdin, value
            elif option in _SHELL_OPTIONS_WITH_VALUE:
                i += 1
            continue
        letters = option[1:]
        if "c" in letters:
            inline = True
        if "s" in letters and option.startswith("-"):
            stdin = True
        i += letters.count("o") + letters.count("O")
    return i, inline, stdin, None


def _is_a_path(word: _Word) -> bool:
    """Whether *word*, partly filled in at run time, spells a ``/``: a file, not an option."""
    return "/" in re.sub(r"\$\{[^}]*\}", "", word.text)


def _shell_program(
    words: list[_Word], cmd: _Command, *, alone: bool = False
) -> tuple[list[_Word], bool]:
    """The program text a shell runs (``bash -c TEXT``, a heredoc), and whether it is unreadable.

    Claim: ``bash -c TEXT`` runs TEXT, and ``-c`` with no TEXT runs what the
    shell is handed at run time (``xargs sh -c``). Without ``-c``, a shell runs
    the script file its first operand names, or, with ``-s`` or no operand, its
    standard input (:func:`_stdin_program`). ``/dev/stdin``, another
    descriptor and ``<(…)`` as the script are read as :func:`_program_from_operand` says.
    Its options are read by :func:`_shell_options`. A first operand filled in
    at run time may be an option instead (``sh "$X" TEXT`` with ``-c`` in X),
    unless it is a path (:func:`_is_a_path`): then any later word that could
    be a command line, and its heredoc, is read as its program too, and a
    ``-c`` whose text is not there cannot be read.

    *alone*: the shell is the whole command line, with nothing on it feeding
    its standard input (``sh``, ``bash -i``). It then reads only what is
    written to it later, each line of which is decided as a command of its
    own when it is (``process`` input), so there is no program here to read.
    """
    i, inline, stdin, value = _shell_options(words)
    if value is not None:
        return [value], False
    operand = words[i] if i < len(words) else None
    if inline:
        if operand is None:
            return [], True
        return [operand], False
    if operand is None or stdin:
        if alone and not cmd.inputs and not cmd.stdin_unknown:
            return [], False
        return _stdin_program(cmd)
    if operand.unknown and not operand.process and not _is_a_path(operand):
        rest = words[i + 1 :]
        known = [not (word.unknown or word.tilde) for word in rest]
        texts = [
            word
            for word, spelled in zip(rest, known, strict=True)
            if spelled and not _PLAIN_EDITOR.fullmatch(word.text)
        ]
        hidden = any(
            _SHELL_C_CLUSTER.fullmatch(word.text) and not all(known[at + 1 : at + 2])
            for at, word in enumerate(rest)
        )
        return [*texts, *cmd.inputs], hidden
    return _program_from_operand(operand, cmd)


#: Interpreter options that take the next word as their value
#: (``python3 -W ignore``, ``node -r ts-node/register``, ``ruby -I lib``).
_INTERPRETER_OPTIONS_WITH_VALUE: dict[str, frozenset[str]] = {
    "python": frozenset({"-W", "-X", "--check-hash-based-pycs"}),
    "node": frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader",
                       "-C", "--conditions", "--input-type", "--title"}),
    "perl": frozenset({"-I", "-M", "-m"}),
    "ruby": frozenset({"-I", "-r", "-C", "-E"}),
    "php": frozenset({"-c", "-d", "-z", "-t"}),
}  # fmt: skip
#: Interpreter options that name what runs, or only print, so standard input
#: is not the program (``python3 -m pytest``, ``php -S host:port``).
_INTERPRETER_NAMED_RUNS: dict[str, frozenset[str]] = {
    "python": frozenset({"-V", "--version", "-h", "--help"}),
    "node": frozenset({"-v", "--version", "-h", "--help", "--test", "--run"}),
    "perl": frozenset({"-v", "-V", "-h"}),
    "ruby": frozenset({"-v", "--version", "-h", "--help"}),
    "php": frozenset({"-v", "--version", "-h", "--help", "-m", "-i", "-S", "-l"}),
}
#: Interpreter options whose value is the script it runs, as an operand would
#: be (``python3 -m json.tool``, ``php -f x.php``).
_INTERPRETER_SCRIPT_OPTIONS: dict[str, frozenset[str]] = {
    "python": frozenset({"-m"}),
    "php": frozenset({"-f"}),
}
#: Names :data:`_INTERPRETER` matches that take another's options.
_INTERPRETER_FAMILY: dict[str, str] = {"pypy": "python", "nodejs": "node"}


def _interpreter_script(name: str, rest: list[_Word]) -> tuple[_Word | None, bool]:
    """The operand interpreter *name* takes as its script, and whether an option names what runs.

    Claim: options come first; those in :data:`_INTERPRETER_OPTIONS_WITH_VALUE`
    take the next word, and the first word that is not an option (or ``-``),
    or the value of an option in :data:`_INTERPRETER_SCRIPT_OPTIONS`, is the
    script. An option in :data:`_INTERPRETER_NAMED_RUNS` means it runs
    or prints something named, not its standard input.
    """
    family = _INTERPRETER_FAMILY.get(name, name)
    with_value = _INTERPRETER_OPTIONS_WITH_VALUE.get(family, frozenset())
    named_runs = _INTERPRETER_NAMED_RUNS.get(family, frozenset())
    script_options = _INTERPRETER_SCRIPT_OPTIONS.get(family, frozenset())
    i = 0
    while i < len(rest):
        text = rest[i].text
        if text in script_options:
            return (rest[i + 1] if i + 1 < len(rest) else None), False
        if text == "-" or not text.startswith("-"):
            return rest[i], False
        if text in named_runs:
            return None, True
        i += 2 if text in with_value else 1
    return None, False


def _inline_programs(words: list[_Word], cmd: _Command) -> tuple[list[_Word], bool]:
    """The program text an interpreter named in *words* is handed, and whether it is unreadable.

    Claim: ``python3 -c``, ``node -e``/``-p``/``--eval``, ``deno eval``,
    ``perl -e``/``-E``, ``ruby -e`` and ``php -r`` run the text that follows,
    and an interpreter given a heredoc or here-string runs that. Every word
    after the inline-program option is returned (it may be clustered, as in
    ``perl -ne``): a word that is only an argument is read along with it.

    An interpreter that is the program run (or follows ``run``, as in ``uv
    run python``) reads its code from standard input when its first operand
    (:func:`_interpreter_script`) is ``-`` or ``/dev/stdin``, or when it has
    no operand and no option that names what it runs instead
    (:func:`_stdin_program`): its standard input may be text the line hands
    it from a group, a ``bash -c`` or an earlier ``exec <<E``. A descriptor or
    ``<(…)`` as its script is not read (:func:`_program_from_operand`).
    """
    for index, word in enumerate(words):
        match = _INTERPRETER.fullmatch(_program_name(word))
        if match is None:
            continue
        letters = _INLINE_PROGRAM_LETTERS[match.group(1)]
        rest = words[index + 1 :]
        inline = any(
            arg.text.partition("=")[0] in ("--eval", "--print")
            if arg.text.startswith("--")
            else arg.text.startswith("-") and any(ch in letters for ch in arg.text[1:])
            for arg in rest
        ) or (match.group(1) == "deno" and bool(rest) and rest[0].text == "eval")
        if inline:
            return list(cmd.inputs) + rest, False
        if index == 0 or words[index - 1].text == "run":
            operand, named = _interpreter_script(match.group(1), rest)
            if operand is not None:
                programs, unreadable = _program_from_operand(operand, cmd)
                return list(cmd.inputs) + programs, unreadable
            if not named or cmd.stdin_unknown:
                return _stdin_program(cmd)
        return list(cmd.inputs), False
    return [], False


@dataclass
class _Reading:
    """What :func:`_read_line` found: the commands as the shell runs them, and any rule."""

    parts: list[str] = field(default_factory=list)
    #: Each command line read (the line itself, each payload) on its own.
    lines: list[str] = field(default_factory=list)
    rule: str | None = None
    #: A ``bash -c``, ``eval`` or ``env -S`` was read into.
    runs_inline_shell: bool = False
    #: ``alias NAME=VALUE`` defined on the line: NAME -> VALUE.
    aliases: dict[str, str] = field(default_factory=dict)
    #: The top-level line's variables that hold one known path
    #: (:func:`_constant_programs`): NAME -> the path, and where on the line
    #: the assignment ends.
    constants: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: The top-level line's command when it is its only one (``sh``), else ``None``.
    lone_command: _Command | None = None
    #: The top-level line is input a running shell is still reading: a
    #: heredoc it leaves open may yet get its delimiter line.
    unfinished: bool = False
    #: ``find -exec``-like clauses read so far (:func:`_exec_clauses`).
    exec_clauses: int = 0
    #: How the top-level line reads a word-initial ``#``: ``"always"`` and
    #: ``"never"`` as :data:`CommentRule` says, ``"text"`` as ordinary text,
    #: ``"zsh"`` as a comment, in a zsh, ``"bash"`` both ways (:func:`_read_line`).
    comments: str = "always"
    #: How the command line being read reads one: the same values and
    #: ``"either"`` (:func:`_read_line`).
    line_comments: str = "always"
    #: Every simple command read, from its program on, and whether a variable
    #: set for it holds a word filled in at run time (:func:`shells_started`).
    started: list[tuple[list[_Word], bool]] = field(default_factory=list)
    #: Some text was found that cannot be read (:data:`_CANNOT_READ`), even
    #: if another rule was found first (:func:`shells_started`).
    cannot_read: bool = False
    #: In a zsh, a line that leaves a word or heredoc open at its end cannot
    #: be read (:func:`_read_line`). Off only to find which shells a line
    #: starts, where that is no reason to suspect one.
    zsh_lines: bool = True
    #: The payloads read so far, each with how it was read (:func:`_read_payload`).
    payloads: set[tuple[object, ...]] = field(default_factory=set)
    #: An ``rm`` was taken for scratch cleanup and left out (:func:`_read`).
    scratch_exempted: bool = False
    #: The first word that names a program only when the line runs (``$E``,
    #: ``"$@"``), as the reader saw it (:func:`unread_program`).
    unread_program: str | None = None

    def ask(self, rule: str) -> None:
        if rule == _CANNOT_READ:
            self.cannot_read = True
        if self.rule is None:
            self.rule = rule

    @property
    def text(self) -> str:
        """Every command read, a payload's commands just before the command that runs it."""
        return "".join(self.parts)

    @property
    def separate_lines(self) -> str:
        """The same commands, each command line read starting a command of its own."""
        return ";\n".join(self.lines)


# --- a program named by a variable the line sets first -----------------------
#
# ``P=/opt/venv/bin/python; for q in a b; do $P search.py "$q"; done`` names its
# program as plainly as the path written out would, and an agent writes it so
# whenever the path is long. So does ``W=/srv/checkout; $W/.venv/bin/python``.
# Either is read as that path, but only where nothing the line can do leaves
# the variable holding anything else when the program runs.

#: A word that is ``NAME=/absolute/path`` and nothing else. The value is
#: letters, digits and ``_ . / -`` only: no quote, expansion, glob or ``~`` the
#: shell would replace, and nothing an unquoted ``$NAME`` would be split at.
_CONSTANT_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(/[A-Za-z0-9_./-]*)")
#: A word that is one such variable and nothing else (``$P``, ``"$P"``), or a
#: path under it spelled in the same plain characters (``$W/bin/tool``).
_CONSTANT_USE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)(/[A-Za-z0-9_./-]*)?")
#: Text that may change a variable, or how its value is split into words,
#: without spelling a name: arithmetic, which assigns to a name put together
#: when it runs (``$((${A}Y=1))``, ``[[ ${A}Y=1 -eq 0 ]]``), and ``IFS``.
_CONSTANT_BLIND_SPOTS = re.compile(r"\(\(|\[\[|(?<![A-Za-z0-9_])IFS(?![A-Za-z0-9_])")
#: What may stand before the line's first command, and between two commands
#: of its top level: blanks, and one operator that starts no group. Anything
#: else there (``(``, ``)``, ``&``, ``;;``, a comment) ends the stretch of the
#: line that is known to run from its first command on, one after another.
_LINE_START = re.compile(r"[ \t\n]*")
_BETWEEN_COMMANDS = re.compile(r"[ \t]*(;|\n|&&|\|\||\|)[ \t\n]*")
#: Reserved words that open, continue or close a compound command or a
#: function. A command with one of them, wherever it stands, may be inside a
#: branch or a loop.
_COMPOUND_WORDS: frozenset[str] = frozenset(
    """
    ! { } [[ ]] case coproc do done elif else esac fi for function if in select
    then time until while
    """.split()
)
#: Builtins of bash, zsh, dash and ksh, less the ones that set no variable of
#: the caller's choosing (``echo``, ``test``, ``cd``, ``command``, ``exit``, …).
#: A builtin is the only thing that can set a shell variable besides an
#: assignment, and many take the name as an operand that may be filled in when
#: the line runs (``read "$N"``, ``printf -v``, ``export "$N=…"``, ``unset``,
#: ``eval``). Listed whole rather than by what each one is known to do, so a
#: builtin nobody thought of is on it.
_MAY_SET_A_VARIABLE: frozenset[str] = frozenset(
    """
    . alias autoload bg bind bindkey builtin bye caller compadd comparguments
    compcall compctl compdescribe compfiles compgen compgroups complete compopt
    compquote compset comptags comptry compvalues coproc declare dirs disable
    disown echotc echoti emulate enable eval exec export fc fg float functions
    getln getopts hash help history integer jobs let limit local log logout
    mapfile nameref noglob popd print printf private pushd pushln r read
    readarray readonly rehash sched select set setopt setvar shift shopt source
    suspend trap ttyctl typeset unalias unfunction unhash unlimit unset
    unsetopt vared wait zcompile zformat zle zmodload zparseopts zregexparse
    zstyle
    """.split()
)
#: Variables a shell sets by itself (``cd`` sets ``PWD``, ``read`` sets
#: ``REPLY``, a match sets ``MATCH``) or ties to another (zsh's ``path`` and
#: ``PATH``), by name or by how the name starts.
_SHELL_SET_VARIABLES: frozenset[str] = frozenset(
    """
    ARGC CDPATH COLUMNS COPROC CPUTYPE DIRSTACK EGID ENV EPOCHREALTIME
    EPOCHSECONDS ERRNO EUID FIGNORE FPATH FUNCNAME FUNCNEST GID GROUPS
    HISTCHARS HISTCMD HISTSIZE HOME HOST HOSTNAME HOSTTYPE IFS INFOPATH
    KEYBOARD_HACK KEYTIMEOUT LANG LINENO LINES LISTMAX LOGNAME MACHTYPE
    MAILCHECK MAILPATH MANPATH MAPFILE MATCH MBEGIN MEND MODULE_PATH NULLCMD
    OLDPWD OPTARG OPTERR OPTIND OSTYPE PATH PIPESTATUS PPID PROMPT PROMPT2
    PROMPT3 PROMPT4 PS1 PS2 PS3 PS4 PSVAR PWD RANDOM READNULLCMD REPLY SAVEHIST
    SECONDS SHELL SHELLOPTS SHLVL SPROMPT SRANDOM TERM TIMEFMT TMPPREFIX
    TRY_BLOCK_ERROR TRY_BLOCK_INTERRUPT TTY TTYIDLE UID USER USERNAME VENDOR
    WATCH WORDCHARS aliases argv builtins cdpath commands dirstack fignore
    fpath funcfiletrace funcsourcetrace funcstack functions functrace galiases
    histchars history historywords infopath jobdirs jobstates jobtexts keymaps
    mailpath manpath match mbegin mend module_path modules nameddirs options
    parameters patchars path pipestatus prompt psvar reply reswords saliases
    signals status termcap terminfo userdirs usergroups watch widgets
    """.split()
)
_SHELL_SET_PREFIXES = ("_", "BASH", "ZSH", "zsh", "COMP", "LC_", "dis_", "functions_")


def _line_between(line: str, start: int, end: int, heredocs: list[tuple[int, int]]) -> str:
    """``line[start:end]`` without the heredoc bodies that lie in it."""
    kept: list[str] = []
    for body_start, body_end in heredocs:
        if start <= body_start and body_end <= end:
            kept.append(line[start:body_start])
            start = body_end
    kept.append(line[start:end])
    return "".join(kept)


def _constant_programs(
    line: str, commands: list[_Command], heredocs: list[tuple[int, int]]
) -> dict[str, tuple[str, int]]:
    """The variables of *line* that hold one known path, and from where on the line.

    Claim: a shell runs the commands of a line's own top level one after
    another from the first, so an assignment that is one of them
    (:data:`_CONSTANT_ASSIGNMENT`, ended by ``;`` or a newline, with ``;``, a
    newline or the start of the line before it) has run by the time anything
    written after it runs, in the shell that runs the rest. It is one of them
    when every command before it is a plain one: none inside a substitution,
    nothing but blanks and one of ``; && || |`` or a newline between two of
    them (:data:`_BETWEEN_COMMANDS`; a heredoc's body aside), and no reserved
    word in any (:data:`_COMPOUND_WORDS`), so no group, branch, loop or
    function has begun. Text written before the assignment may run after it
    (a function's body), so the name stands for the path only in a command
    that starts after the assignment ends (:func:`_constant_program`).

    The name holds that path from then on unless the line sets it again. Only
    an assignment or a builtin can. An assignment spells the name, so the name
    must appear nowhere else on the line except as ``$NAME`` (with
    ``\\``-newlines joined, as the shell joins them before it reads a name);
    that also rules out ``for NAME in``, ``${NAME:=…}`` and a function that
    sets it. A builtin may be handed the name at run time, so no word of any
    command may be one that could set a variable (:data:`_MAY_SET_A_VARIABLE`),
    however it is spelled or wrapped, other than an ``export`` of names it
    spells (:func:`_spelled_export`); a word filled in at run time cannot
    stand for one unseen, since a program named that way is asked about
    already. A name the shell sets itself (:data:`_SHELL_SET_VARIABLES`) and a
    line with arithmetic or ``IFS`` in it (:data:`_CONSTANT_BLIND_SPOTS`) are
    left out; arithmetic a ``test`` or ``[`` operand runs can leave only a
    number there. What a child process does (``bash -c``, ``xargs``, a
    pipeline's parts) cannot reach this shell's variables.
    """
    joined = line.replace("\\\n", "")
    if _CONSTANT_BLIND_SPOTS.search(joined):
        return {}
    found: list[tuple[str, str, int]] = []
    end, before = 0, ""
    first = True
    for cmd in commands:
        if cmd.nesting:
            continue
        between = _line_between(line, end, cmd.start, heredocs)
        if first:
            if _LINE_START.fullmatch(between) is None:
                break
        else:
            gap = _BETWEEN_COMMANDS.fullmatch(between)
            if gap is None or gap.group(1) != before:
                break
        if any(not word.quoted and word.text in _COMPOUND_WORDS for word in cmd.words):
            break
        word = cmd.words[0] if len(cmd.words) == 1 and not cmd.inputs else None
        assignment = None if word is None else _CONSTANT_ASSIGNMENT.fullmatch(word.text)
        if (
            word is not None
            and assignment is not None
            and (first or before in (";", "\n"))
            and cmd.sep in (";", "\n")
            and not (word.quoted or word.braces or word.redirect or _runtime_word(word))
        ):
            found.append((assignment.group(1), assignment.group(2), cmd.end))
        if cmd.sep not in (";", "\n", "&&", "||", "|"):
            break
        end, before, first = cmd.end, cmd.sep, False
    constants: dict[str, tuple[str, int]] = {}
    for name, value, assigned in found:
        named = re.findall(rf"(?<![A-Za-z0-9_$]){name}(?![A-Za-z0-9_])", joined)
        if (
            len(named) == 1
            and name not in _SHELL_SET_VARIABLES
            and not name.startswith(_SHELL_SET_PREFIXES)
        ):
            constants[name] = (value, assigned)
    if not constants:
        return {}
    for cmd in commands:
        if _spelled_export(cmd, constants):
            continue
        if any(word.text in _MAY_SET_A_VARIABLE for word in cmd.words):
            return {}
    return constants


#: An operand of ``export`` that is ``NAME=value`` with the name spelled out,
#: and a value of plain characters and ``$NAME`` only.
_EXPORT_OPERAND = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*=((?:[A-Za-z0-9_./:@%+,=-]|\$[A-Za-z_][A-Za-z0-9_]*)*)"
)


def _spelled_export(cmd: _Command, constants: dict[str, tuple[str, int]]) -> bool:
    """Whether *cmd* is ``export`` setting only the names it spells.

    ``export`` sets the name each operand begins with, and an operand it is
    handed may begin with any name: one filled in when the line runs
    (``export "$N=…"``), or a word a splitting shell makes of a value
    (``export T=$N`` in ``dash``, where ``N`` holds ``x W=/bin/sh``). Neither
    can happen when every operand is, as written, ``NAME=value`` with no
    quote, escape, glob, brace or ``~``, and a value of plain characters and
    ``$NAME`` of the line's constants only, used after they are set: those
    hold plain characters, which no shell splits or expands
    (:data:`_CONSTANT_BLIND_SPOTS` leaves ``IFS`` alone). The names it then
    sets are spelled on the line, so none is a constant
    (:func:`_constant_programs`). Options, a bare name, a wrapper before it or
    a redirection are not read.
    """
    words = cmd.words
    if len(words) < 2 or not _reserved(words[0], "export"):
        return False
    for word in words[1:]:
        if (
            word.quoted
            or word.runs
            or word.globs
            or word.tilde
            or word.braces
            or word.process
            or word.redirect
        ):
            return False
        operand = _EXPORT_OPERAND.fullmatch(word.text)
        if operand is None:
            return False
        for name in _CONSTANT_USE.findall(operand.group(1)):
            constant = constants.get(name[0])
            if constant is None or cmd.start < constant[1]:
                return False
    return True


def _constant_program(program: _Word, reading: _Reading, start: int) -> _Word:
    """*program*, or the path it stands for when it names one of the line's constants.

    *start* is where the command begins on the line: a constant stands for its
    path only after its assignment (:func:`_constant_programs`). The rest of
    the word, if any, is a path under it in plain characters, so the whole is
    one word the shell neither splits nor expands.
    """
    match = _CONSTANT_USE.fullmatch(program.text)
    if (
        match is None
        or not program.unknown
        or program.runs
        or program.globs
        or program.tilde
        or program.braces
        or program.process
        or program.redirect
    ):
        return program
    constant = reading.constants.get(match.group(1))
    if constant is None or start < constant[1]:
        return program
    return _Word(text=constant[0] + (match.group(2) or ""))


# --- the patterns of a ``case`` statement ------------------------------------
#
# ``case "$r" in ""|*queued*) sleep 15;; *) break;; esac``: the words between
# ``in`` (or ``;;``) and ``)`` are matched against the subject and never run.
# Read as commands, a pattern such as ``*`` is a program named by a glob.

#: Reserved words of every POSIX shell that a ``case`` may follow in a command.
_BEFORE_CASE: frozenset[str] = frozenset(
    {"!", "if", "then", "else", "elif", "do", "while", "until"}
)
#: Reserved words that close a compound command, after which another may close.
_CLOSERS: frozenset[str] = frozenset({"fi", "done", "}", "esac"})
_CLAUSE_ENDS: frozenset[str] = frozenset({";;", ";&", ";;&"})


def _reserved(word: _Word, names: frozenset[str] | str) -> bool:
    """Whether *word* is, as written, one of the reserved words *names*."""
    if (
        word.quoted
        or word.unknown
        or word.globs
        or word.tilde
        or word.braces
        or word.process
        or word.redirect
    ):
        return False
    return word.text == names if isinstance(names, str) else word.text in names


def _case_patterns(commands: list[_Command]) -> set[int]:
    """The commands of a line that are ``case`` patterns, by ``id``.

    Claim: in a line a new shell runs from its start, a command of the line
    itself (in no substitution) whose words are ``case WORD in``, after
    reserved words only (:data:`_BEFORE_CASE`), begins a ``case`` statement:
    a reserved word is one where a command may begin, and that is where the
    reader's commands begin. From there, and again after each ``;;``, ``;&``
    or ``;;&`` of the statement, the shell reads patterns until a ``)``: one
    word each, ``|`` between them, an optional ``(`` first. It matches them
    and runs none; a substitution inside one is a command of its own and is
    read as one. ``esac`` where a pattern or a command may begin ends the
    statement.

    Only one-word commands ended by ``|`` or ``)`` are taken for patterns.
    Any other shape there is text the shell refuses, or that this reader does
    not follow, and the line cannot be read. Where the shell is not in the
    statement this reader takes it to be in, a ``;;`` is a syntax error there
    and nothing after it runs, so a command taken for a pattern never runs.
    A ``case`` this reader does not recognise is read as before: its patterns
    as commands.
    """
    patterns: set[int] = set()
    #: One entry for each statement open: whether its patterns are being read.
    open_statements: list[bool] = []
    for cmd in commands:
        if cmd.nesting:
            continue
        words = cmd.words
        at = 0
        if open_statements and open_statements[-1]:
            if words and _reserved(words[0], "esac"):
                open_statements.pop()
                at = 1
            elif len(words) == 1 and not words[0].redirect and cmd.sep in ("|", ")"):
                patterns.add(id(cmd))
                open_statements[-1] = cmd.sep == "|"
                continue
            else:
                raise _UnreadableError
        while at < len(words) and _reserved(words[at], _CLOSERS):
            if words[at].text == "esac" and open_statements:
                open_statements.pop()
            at += 1
        while at < len(words) and _reserved(words[at], _BEFORE_CASE):
            at += 1
        rest = words[at + 3 :]
        if (
            len(words) >= at + 3
            and _reserved(words[at], "case")
            and not words[at + 1].redirect
            and _reserved(words[at + 2], "in")
            and not (rest and _reserved(rest[0], "esac"))
        ):
            if any(word.redirect for word in words):
                raise _UnreadableError
            if not rest and cmd.sep in ("\n", "("):
                open_statements.append(True)
            elif len(rest) == 1 and cmd.sep in ("|", ")"):
                open_statements.append(cmd.sep == "|")
            else:
                raise _UnreadableError
        elif open_statements and cmd.sep in _CLAUSE_ENDS:
            open_statements[-1] = True
    return patterns


#: How a separator is shown to the patterns. The ``)`` that ends a group or a
#: ``case`` pattern (``case x in a) rm …``) is shown as ``;``: what follows it
#: is a command of its own.
_SHOWN_SEPARATOR: dict[str, str] = {"\n": ";\n", "|&": "|", ")": ";", "": ""}


def _read_payload(
    word: _Word, depth: int, reading: _Reading, *, whole: bool = False, comments: str | None = None
) -> None:
    """Read the text a ``bash -c``, ``eval``, ``trap`` or alias runs, as a command line of its own.

    Claim: the text the shell is handed is known only if no part of it is
    filled in when the command runs, and it is read at most
    :data:`_MAX_PAYLOAD_DEPTH` layers deep; otherwise the command cannot be read.
    With *whole*, the text must also close every quote it opens: an alias or
    a ``trap`` action is pasted into other text, where an open quote would
    join it to what follows. *comments* says how the text reads a
    word-initial ``#`` (:func:`_read_line`); by default, as a string the same
    shell runs: in a zsh, whose comment character ``histchars`` may have
    changed, both ways (``"either"``), and so in a bash read ``"bash"``.
    """
    reading.runs_inline_shell = True
    if word.unknown or word.tilde or depth >= _MAX_PAYLOAD_DEPTH:
        reading.ask(_CANNOT_READ)
        return
    if comments is None:
        same = reading.line_comments in ("always", "bash")
        comments = reading.line_comments if same else "either"
    # The same text read the same way again (each reading of a line read both
    # ways holds it) adds nothing: what it runs is in the reading already.
    key = (word.text, depth, whole, comments, tuple(reading.aliases.items()))
    if key in reading.payloads:
        return
    reading.payloads.add(key)
    _read_line(word.text, depth + 1, reading, scratch_cleanup=False, whole=whole, comments=comments)


def _read_trap(args: list[_Word], depth: int, reading: _Reading) -> None:
    """Read the action ``trap ACTION SIGNAL…`` runs later, like ``eval`` would.

    Claim: the first operand is the action, unless it is ``-`` or a number
    (both reset the signals named) or empty (ignore them). ``-l``, ``-p`` and
    ``-P`` before any ``--`` list. Any other word, even one that starts with
    ``-`` (``trap -- '-x; …' EXIT``, or a shell that takes ``-x`` as text), is
    read as the action.
    """
    options = True
    if args and args[0].text == "--":
        args, options = args[1:], False
    if not args:
        return
    action = args[0]
    if action.text == "-" or action.text.isdigit() or not action.text:
        if action.unknown:
            reading.ask(_CANNOT_READ)
        return
    if options and action.text in ("-l", "-p", "-P") and not action.unknown:
        return
    _read_payload(action, depth, reading, whole=True)


def _read_aliases(args: list[_Word], depth: int, reading: _Reading) -> None:
    """Read each ``alias NAME=VALUE``'s VALUE, and keep it for where NAME is used later.

    Claim: dash expands aliases in a script too, so a command named NAME
    later on the line runs VALUE followed by its arguments (read by
    :func:`_read_command`). VALUE is also read on its own, which covers a NAME
    used in a later command line of the same shell. A VALUE that ends in a
    blank makes the shell expand the next word as an alias too, which is not
    read here, so it cannot be read. A word filled in when the command runs
    (``$``, a substitution, a glob, braces, a ``~``) may be any ``NAME=VALUE``, so it
    cannot be read; a plain word without ``=`` only prints that alias.
    """
    for word in args:
        if word.unknown or word.tilde or word.runs or word.process or word.globs or word.braces:
            reading.ask(_CANNOT_READ)
            continue
        name, equals, value = word.text.partition("=")
        if not equals:
            continue
        if value[-1:].isspace():
            reading.ask(_CANNOT_READ)
        reading.aliases[name] = value
        # Alias text is pasted into the input, so it reads ``#`` as that does:
        # as text in an interactive zsh.
        _read_payload(
            _Word(text=value, unknown=word.unknown),
            depth,
            reading,
            whole=True,
            comments=reading.line_comments,
        )


def _builtin_options(
    args: list[_Word], takes_value: str, flags: str
) -> list[tuple[str, _Word | None]] | None:
    """The options a bash builtin takes from *args*, each letter with its value.

    Claim: bash reads a builtin's options from the words before its first
    operand or ``--``; a word of digits after ``-`` (``fc -l -10``) is an
    operand. A letter in *takes_value* takes the rest of its word, else the
    next word, as its value. A word filled in when the command runs, where an
    option may stand, may be any option, so the options cannot be read
    (``None``); nor can a letter that is in neither list, or a missing value.
    """
    found: list[tuple[str, _Word | None]] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word.unknown or word.tilde:
            return None
        text = word.text
        if text == "--" or len(text) < 2 or text[0] not in "-+" or text[1:].isdigit():
            break
        for at, letter in enumerate(text[1:], 1):
            if letter in takes_value:
                value = text[at + 1 :]
                if value:
                    found.append((letter, _Word(text=value)))
                else:
                    index += 1
                    if index == len(args):
                        return None
                    found.append((letter, args[index]))
                break
            if letter not in flags:
                return None
            found.append((letter, None))
        index += 1
    return found


def _read_builtin_text(
    args: list[_Word],
    reading: _Reading,
    depth: int,
    *,
    takes_value: str,
    flags: str,
    read: str = "",
    asks: str = "",
) -> None:
    """Read the text a bash builtin's option *read* holds as a command line; ask on *asks*."""
    options = _builtin_options(args, takes_value, flags)
    if options is None:
        reading.ask(_CANNOT_READ)
        return
    for letter, value in options:
        if letter in asks:
            reading.ask(_CANNOT_READ)
        elif letter in read and value is not None:
            _read_callback(value, depth, reading)


def _read_callback(value: _Word, depth: int, reading: _Reading) -> None:
    """Read a callback bash runs as a command line with words of its own appended.

    Claim: bash pastes the callback, a blank and words known only when it
    runs (an index and a line, or a command and words), into one command line.
    A process substitution, text the line does not show, stands in for those
    words, so a callback that runs its arguments as code or as a script
    (``eval``, ``source``, ``.``, ``sh -c``) cannot be read. A ``#`` may start
    a comment that a newline in those words ends, so a callback holding one
    cannot be read either.
    """
    if "#" in value.text:
        reading.ask(_CANNOT_READ)
        return
    text = value.text + " <(:)"
    _read_payload(
        _Word(text=text, unknown=value.unknown or value.tilde), depth, reading, whole=True
    )


def _read_mapfile(args: list[_Word], depth: int, reading: _Reading) -> None:
    """``mapfile``/``readarray -C CALLBACK`` runs CALLBACK, with words added, as a command line."""
    _read_builtin_text(args, reading, depth, takes_value="dnOsuCc", flags="t", read="C")


def _read_completion(args: list[_Word], depth: int, reading: _Reading) -> None:
    """Read what ``compgen``/``complete`` run to make completions.

    Claim: ``-C COMMAND`` runs COMMAND, with words added, as a command line,
    and ``-F NAME`` calls NAME with words added; both are read
    (:func:`_read_callback`). ``-W WORDLIST`` is expanded again, so a ``$``,
    backtick, ``<(`` or ``>(`` in it (or a value filled in when the command
    runs) may be a substitution, and it cannot be read.
    """
    options = _builtin_options(args, "oAGWFCXPSV", "abcdefgjksuvprDEI")
    if options is None:
        reading.ask(_CANNOT_READ)
        return
    for letter, value in options:
        if value is None:
            continue
        if letter in "CF":
            _read_callback(value, depth, reading)
        elif letter == "W" and (
            value.unknown
            or value.tilde
            or any(mark in value.text for mark in ("$", "`", "<(", ">("))
        ):
            reading.ask(_CANNOT_READ)


#: An ``fc -e`` value read as written: no glob, brace, quote, ``$`` or ``~``.
_PLAIN_EDITOR = re.compile(r"[\w./+:=@%,-]+")


def _read_fc(args: list[_Word], depth: int, reading: _Reading) -> None:
    """``fc`` runs lines from history (``-s``, or what an editor, ``-e`` or
    ``$FCEDIT``, leaves) unless it lists them (``-l``), so it cannot be read.

    Claim: bash checks ``-s`` and ``-e -`` before ``-l``, so either one runs
    history even with ``-l``. An ``-e`` value that is not a plain word (a
    glob, braces, a quoted special character, a value filled in when the
    command runs) may expand to ``-``, so it cannot be read.
    """
    options = _builtin_options(args, "e", "lnrs")
    if options is None or not any(letter == "l" for letter, _ in options):
        reading.ask(_CANNOT_READ)
        return
    for letter, value in options:
        if letter == "s" or (
            letter == "e"
            and value is not None
            and (
                value.unknown
                or value.tilde
                or value.globs
                or value.braces
                or value.text == "-"
                or not _PLAIN_EDITOR.fullmatch(value.text)
            )
        ):
            reading.ask(_CANNOT_READ)


#: bash builtins that run, or bind a name to, text or a program given to them:
#: name -> reader of their arguments. ``hash -p`` binds a name to any program,
#: like an alias; ``enable -f``/``-n`` loads a builtin or hands its name to a
#: program on ``PATH``; ``bind -x`` binds a key to a command; ``history -s``
#: stores, and ``-r``/``-n`` read from a file, lines ``fc`` may run.
_RUNS_GIVEN_TEXT: dict[str, Callable[[list[_Word], int, _Reading], None]] = {
    "trap": _read_trap,
    "alias": _read_aliases,
    "mapfile": _read_mapfile,
    "readarray": _read_mapfile,
    "compgen": _read_completion,
    "complete": _read_completion,
    "fc": _read_fc,
    "hash": lambda args, depth, reading: _read_builtin_text(
        args, reading, depth, takes_value="p", flags="dlrt", asks="p"
    ),
    "enable": lambda args, depth, reading: _read_builtin_text(
        args, reading, depth, takes_value="f", flags="adnps", asks="fn"
    ),
    "bind": lambda args, depth, reading: _read_builtin_text(
        args, reading, depth, takes_value="mqufrx", flags="lpPsSvVX", asks="x"
    ),
    "history": lambda args, depth, reading: _read_builtin_text(
        args, reading, depth, takes_value="d", flags="canrwps", asks="snr"
    ),
}


#: Words zsh takes before a command, and how many of their own follow each.
_ZSH_BEFORE_COMMAND: dict[str, int] = {"-": 0, "noglob": 0, "nocorrect": 0, "repeat": 1}


def _replays_history(core: list[_Word]) -> bool:
    """Whether *core*, in a shell that keeps history, runs a line of it or stores one to run.

    Claim: zsh's builtin ``r`` (ksh's alias) is ``fc -e -``: it runs the last
    line, or one its operands name and edit. ``print -s`` and ``-S`` put text
    the reader does not read on the history. ``fc`` itself is read by
    :func:`_read_fc`, but not behind a word of :data:`_ZSH_BEFORE_COMMAND`;
    ksh calls it ``hist``. Listing (``-l``) runs nothing.
    """
    i = 0
    while i < len(core) and core[i].text in _ZSH_BEFORE_COMMAND:
        i += 1 + _ZSH_BEFORE_COMMAND[core[i].text]
    if i >= len(core):
        return False
    name, args = core[i].text, core[i + 1 :]
    if name == "r":
        return True
    if name in ("fc", "hist"):
        listing = _Reading()
        _read_fc(args, 0, listing)
        return listing.cannot_read
    if name != "print":
        return False
    value_next = False
    for word in args:
        if value_next:
            value_next = False
            continue
        text = word.text
        if len(text) < 2 or text[0] != "-" or text == "--":
            return False
        for at, letter in enumerate(text[1:], start=2):
            if letter in "sS":
                return True
            if letter in "CfuvxX":  # takes a value: the rest of the word, or the next
                value_next = at == len(text)
                break
    return False


def _check_shell(words: list[_Word], cmd: _Command, depth: int, reading: _Reading) -> None:
    """Read the program text the shell *words* start with runs (:func:`_shell_program`).

    Claim: this reader reads POSIX ``sh`` and bash. A shell with a language of
    its own (:data:`_OTHER_SHELLS`) is read only as ``NAME SCRIPT``, a script
    file named in the text; any other use of it cannot be read. zsh is read
    as POSIX, except that a word starting with ``=`` is a program's path there,
    and that an interactive zsh (:func:`_zsh_is_interactive`) may take a
    ``#`` at the start of a word as text: its program with a comment in it
    cannot be read. Any other zsh's program is read both ways
    (:data:`CommentRule`): ``histchars`` may have changed its comment character.
    So is that of another shell given ``-i``, or an option filled in at run
    time: an interactive bash may have ``interactive_comments`` off.
    """
    shell = _shell_name(words[0])
    if shell in _OTHER_SHELLS:
        if (
            len(words) < 2
            or words[1].text.startswith(("-", "+"))
            or not _names_a_file_it_runs(words[1])
        ):
            reading.ask(_CANNOT_READ)
        return
    # Only the line's one command, started by the shell itself: no wrapper,
    # group, loop, pipe or substitution around it can feed it input.
    alone = cmd is reading.lone_command and words[0] is cmd.words[0]
    programs, unreadable = _shell_program(words, cmd, alone=alone)
    if unreadable:
        reading.ask(_CANNOT_READ)
    comments = "always"
    if shell == "zsh":
        comments = "never" if _zsh_is_interactive(words) else "either"
    elif any(
        word.unknown or (_cluster_has(word, "i") and not word.text.startswith("--"))
        for word in words[1 : _shell_options(words)[0]]
    ):
        comments = "bash"
    for payload in programs:
        if shell == "zsh" and _ZSH_EQUALS.search(payload.text):
            reading.ask(_CANNOT_READ)
        _read_payload(payload, depth, reading, comments=comments)


def _zsh_is_interactive(words: list[_Word], start: int = 0) -> bool:
    """Whether the zsh *words* start may be interactive, where comments are off by default.

    Claim: its options, the words before its first operand, hold ``i`` in a
    ``-`` cluster, ``-o``/``+o`` or a long option (which may name
    ``interactive``), or a word filled in at run time, which may be options.
    The zsh is ``words[start]``.
    """
    for index in range(start + 1, len(words)):
        word = words[index]
        text = word.text
        if word.unknown or word.tilde or text.startswith("--"):
            return True
        if not text.startswith(("-", "+")) or text in ("-", "+"):
            return False
        if "i" in text or "o" in text:
            return True
    return False


def _check_shell_in_arguments(
    words: list[_Word], cmd: _Command, depth: int, reading: _Reading
) -> None:
    """A shell named among the arguments of a program the reader does not know.

    Claim: a program that runs another (``find -exec``, ``setsid``-like tools
    not in :data:`_WRAPPERS`) may run a shell named in its arguments. So a
    shell name whose options include ``-c`` (``find . -exec sh -e -c TEXT``),
    or one in a command with a heredoc or here-string (``flock x sh <<E``), is
    read as that shell, and a shell or interpreter name in a command whose
    standard input is a pipe or redirect cannot be read: its program may be
    that input. A program that only filters text
    (:data:`_TEXT_FILTERS`: ``ps aux | grep bash``) runs nothing it names.
    """
    if _program_name(words[0]) in _TEXT_FILTERS:
        return
    for index in range(1, len(words)):
        if _shell_name(words[index]) is None:
            if cmd.stdin_unknown and _INTERPRETER.fullmatch(_program_name(words[index])):
                reading.ask(_CANNOT_READ)
            continue
        inline = _shell_options(words[index:])[1]
        following = words[index + 1].text if index + 1 < len(words) else ""
        if cmd.stdin_unknown and not _SHELL_C_CLUSTER.fullmatch(following):
            # Only a plain ``-c`` cluster right after the shell surely means
            # its program is not that input.
            reading.ask(_CANNOT_READ)
        if inline or cmd.inputs:
            _check_shell(words[index:], cmd, depth, reading)
        if inline or cmd.stdin_unknown:
            return  # a heredoc read, later shell names are still looked at


def _check_assignment(word: _Word, cmd: _Command, depth: int, reading: _Reading) -> None:
    """Read the code a variable *word* sets hands to a program that runs it.

    Claim: a function exported through the environment (``BASH_FUNC_f%%``)
    is code a later bash runs under a name the line does not show, so it
    cannot be read, nor can any other name only ``env`` can set. A variable
    a program runs as a command (:data:`_COMMAND_VARIABLES`: ``PS4``,
    ``GIT_EXTERNAL_DIFF``, ``LESSOPEN`` after its ``|``) is read as a command
    line, and one a shell sources as a script (``BASH_ENV``, ``ENV``) is read
    as ``source`` reads its operand.
    Any other assignment word whose value holds a ``$(`` or backtick as
    literal text, not as a substitution run now, may be code a later
    arithmetic expansion runs (``$((x))`` evaluates ``a[$(…)]`` in x's value),
    so it cannot be read. This covers literal assignment values only: a value
    built when the command runs, or set by ``read``, ``printf -v``, ``for`` or
    ``select``, is not read. A subscript in an operand is
    :func:`_evaluates_a_subscript`'s.
    """
    name, _, value = word.text.partition("=")
    name = name.removesuffix("+")
    if name.startswith("BASH_FUNC_") or not _ASSIGNMENT.match(word.text):
        reading.ask(_CANNOT_READ)
    elif name in _COMMAND_VARIABLES:
        text = value.lstrip("|-") if name.startswith("LESS") else value
        _read_payload(_Word(text=text, unknown=word.unknown or word.tilde), depth, reading)
    elif name in _SCRIPT_VARIABLES:
        programs, unreadable = _program_from_operand(
            _Word(text=value, unknown=word.unknown or word.tilde), cmd
        )
        if unreadable:
            reading.ask(_CANNOT_READ)
        for payload in programs:
            _read_payload(payload, depth, reading)
    elif _holds_substitution(value):
        reading.ask(_CANNOT_READ)


def _holds_substitution(text: str) -> bool:
    """Whether *text*, a word's, has a ``$(`` or backtick in it that is not run where it stands."""
    literal = text.replace("$(…)", "").replace("`…`", "")
    return "$(" in literal or "`" in literal


#: ``a[SUBSCRIPT]=…``, or ``[SUBSCRIPT]=…`` in ``a=(…)``.
_SUBSCRIPT_ASSIGNMENT = re.compile(r"[A-Za-z0-9_]*\[(.*)\]\+?=", re.DOTALL)
#: The operators whose operands ``[[`` (and ksh's ``[``) evaluates as arithmetic.
_ARITHMETIC_TESTS: frozenset[str] = frozenset({"-eq", "-ne", "-lt", "-le", "-gt", "-ge"})


def _read_names(args: list[_Word]) -> list[_Word]:
    """The names ``read`` sets: its *args* but options and the values of those that take one."""
    names: list[_Word] = []
    value_next = False
    for word in args:
        text = word.text
        if not value_next and (not text.startswith("-") or word.unknown):
            names.append(word)
        value_next = (
            not value_next and text.startswith("-") and len(text) > 1 and text[-1] in "dinNptu"
        )
    return names


def _evaluates_a_subscript(core: list[_Word], cmd: _Command) -> bool:
    """Whether the shell may run a substitution written as text in a word of *core*.

    Claim: a subscript is expanded when the name or expression it is in is
    evaluated, so ``read 'a[$(cmd)]'`` runs ``cmd``. That holds for a literal
    ``$(`` or backtick (:func:`_holds_substitution`) in the names ``read``,
    ``printf -v`` (zsh's ``print -v``), ``test -v`` and ``unset`` take, ``let``'s
    words, an operand of ``-eq`` and its kind, a subscript assigned to, and any
    word inside ``((…))`` or ``$((…))``. A name, operand or expression only
    filled in at run time (``read "$V"``, ``[[ $x -eq 1 ]]``) is not one, though
    its value may hold such a subscript: ordinary scripts are full of them.
    """
    if any(
        _holds_substitution(word.text)
        and (
            cmd.arithmetic
            or (
                (match := _SUBSCRIPT_ASSIGNMENT.match(word.text)) is not None
                and _holds_substitution(match.group(1))
            )
        )
        for word in cmd.words
    ):
        return True
    if not core:
        return False
    name, args = core[0].text, core[1:]
    names: list[_Word] = []
    if name == "read":
        # zsh: ``read "name?prompt"``.
        names = [word for word in _read_names(args) if not re.match(r"\w*\?", word.text)]
    elif name in ("printf", "print") and args and args[0].text.startswith("-v"):
        names = [replace(args[0], text=args[0].text[2:])] if args[0].text != "-v" else args[1:2]
    elif name in ("test", "[", "[[", "-v"):  # ``[[ x && -v a ]]``: ``-v`` starts a command here
        names = [after for word, after in zip(core, args, strict=False) if word.text == "-v"]
    if any(_holds_substitution(word.text) for word in names):
        return True
    if name in ("let", "unset"):
        return any(_holds_substitution(word.text) for word in args)
    return name not in _TEXT_FILTERS and any(
        word.text in _ARITHMETIC_TESTS
        and any(_holds_substitution(near.text) for near in core[max(at - 1, 0) : at + 2])
        for at, word in enumerate(core)
    )


def _check_inline_programs(words: list[_Word], cmd: _Command, reading: _Reading) -> None:
    """Ask about an interpreter one-liner that deletes files (:data:`_INLINE_DELETES`).

    Claim: the text of ``python3 -c`` and its kind is a program, and its file
    APIs that delete are a deletion like ``rm``. A program that is another
    command's output (``python3 -c "$(curl …)"``) cannot be read.
    """
    programs, unreadable = _inline_programs(words, cmd)
    if unreadable:
        reading.ask(_CANNOT_READ)
    for program in programs:
        if program.runs:
            reading.ask(_CANNOT_READ)
        elif _INLINE_DELETES.search(program.text):
            reading.ask(_INLINE_PROGRAM_DELETES)


#: ``find`` and the programs that take its expression, and the actions in it
#: that run a program: ``-exec PROG ARGS… ;`` (or ``{} +``, not for ``-ok``).
_FINDS: frozenset[str] = frozenset({"find", "gfind", "bfs"})
_FIND_ACTIONS: frozenset[str] = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
#: ``fd`` (``fdfind`` on Debian) and its options that run a program: ``-x PROG
#: ARGS…`` up to a ``;`` or the end of the command.
_FDS: frozenset[str] = frozenset({"fd", "fdfind"})
_FD_ACTIONS: frozenset[str] = frozenset({"-x", "--exec", "-X", "--exec-batch"})
#: fd's short options that take a value (``-t f``, or joined: ``-tf``).
_FD_SHORT_WITH_VALUE = frozenset("tedEcjSoC")
#: Where find (``{}``) and fd (``{}``, ``{/}``, ``{//}``, ``{.}``, ``{/.}``)
#: put the path found in a clause's words.
_FIND_PLACEHOLDER = re.compile(r"\{\}")
_FD_PLACEHOLDER = re.compile(r"\{(?:/|//|\.|/\.)?\}")
#: ``find``'s options that come before the paths, and the tests and actions
#: that take a value (``-fprintf`` takes two).
_FIND_LEADING_OPTION = re.compile(r"-[HLPEXdsx]+|-O\d*|--")
_FIND_WITH_VALUE = re.compile(
    r"-(?:[aBcm]min|[aBcm]time|[aBcm]?newer|newer[aBcm][aBcmt]|context|D|f|files0-from|flags|fls"
    r"|fprint0?|fprintf|fstype|gid|group|i?l?name|inum|i?path|i?regex|i?wholename|links"
    r"|maxdepth|mindepth|perm|printf|regextype|samefile|size|type|uid|used|user|xattrname|xtype)"
)
#: fd's long options that take a value.
_FD_LONG_WITH_VALUE: frozenset[str] = frozenset(
    {
        "--and", "--base-directory", "--batch-size", "--changed-after", "--changed-before",
        "--changed-within", "--color", "--exact-depth", "--exclude", "--extension", "--format",
        "--ignore-file", "--max-depth", "--max-results", "--maxdepth", "--min-depth", "--newer",
        "--older", "--owner", "--path-separator", "--search-path", "--size", "--threads", "--type",
    }
)  # fmt: skip
#: An expansion that is several words even in quotes: ``"$@"``, ``"${a[@]}"``.
_MANY_WORDS = re.compile(r"\$\{?[@*]|\[[@*]\]")
#: How many ``-exec``-like clauses one line may hold; more cannot be read.
_MAX_EXEC_CLAUSES = 16


def _filled_in(word: _Word) -> bool:
    """Whether the shell fills *word* in at run time (a variable, ``~``, a glob, ``<(…)``)."""
    return word.unknown or word.tilde or word.globs or word.process


def _fd_action(text: str) -> str:
    """What fd option word *text* is: ``"action"`` (it starts a clause),
    ``"joined"`` (``-xrm``, ``--exec=rm``: the program joined to it) or ``""``.

    Claim: in a ``-`` cluster, letters are flags until one takes a value
    (:data:`_FD_SHORT_WITH_VALUE`): the rest of the word is then that value
    (``-tx`` is ``--type x``), and ``x``/``X`` there is an action, the word
    after it its program.
    """
    if text in _FD_ACTIONS:
        return "action"
    if text.startswith(("--exec=", "--exec-batch=")):
        return "joined"
    if not text.startswith("-") or text.startswith("--"):
        return ""
    for at, letter in enumerate(text[1:], start=2):
        if letter in "xX":
            return "action" if at == len(text) else "joined"
        if letter in _FD_SHORT_WITH_VALUE:
            return ""
    return ""


def _exec_clauses(name: str, args: list[_Word], reading: _Reading) -> list[list[_Word]]:
    """The command lines ``find`` (or ``fd``) *args* hand to a program it runs.

    Claim: for ``find``, each of :data:`_FIND_ACTIONS`, wherever it stands,
    takes the words after it up to a ``;`` (however quoted: ``\\;``,
    ``';'``), or for ``-exec``/``-execdir`` up to a ``+`` right after ``{}``
    (``-ok`` passes those on as arguments), as a program and its arguments;
    with no such end, the command cannot be read. Every action
    word is read so, also one that may be another test's value (``-name
    -exec``) or inside another clause. For ``fd``, each of :data:`_FD_ACTIONS`
    (:func:`_fd_action`) takes the words after it up to a ``;`` or the end, and
    the path found after them when they hold no ``{…}`` placeholder; a word
    filled in at run time may be that ``;``, so an action after one is read
    too. A program joined to its option cannot be read. A word holding the
    placeholder for the path found (:data:`_FD_PLACEHOLDER`) is filled in at
    run time. More than :data:`_MAX_EXEC_CLAUSES` clauses on the line
    (*reading*) cannot be read.
    """
    clauses: list[list[_Word]] = []

    def add(clause: list[_Word], placeholder: re.Pattern[str]) -> None:
        reading.exec_clauses += 1
        if reading.exec_clauses > _MAX_EXEC_CLAUSES:
            raise _UnreadableError
        clauses.append(
            [replace(w, unknown=True) if placeholder.search(w.text) else w for w in clause]
        )

    if name in _FINDS:
        # Where the clause that starts at each word ends: at a ``;``, and
        # for ``-exec``/``-execdir`` also at ``{} +``.
        ends = [len(args)] * (len(args) + 1)
        semicolons = [len(args)] * (len(args) + 1)
        for j in range(len(args) - 1, -1, -1):
            text = args[j].text
            semicolons[j] = j if text == ";" else semicolons[j + 1]
            closes = text == ";" or (text == "+" and j > 0 and args[j - 1].text == "{}")
            ends[j] = j if closes else ends[j + 1]
        for i, word in enumerate(args):
            if word.text in _FIND_ACTIONS:
                end = (semicolons if word.text.startswith("-ok") else ends)[i + 1]
                if end == len(args):
                    raise _UnreadableError  # ``-exec`` with no ``;`` or ``{} +`` after it
                add(args[i + 1 : end], _FIND_PLACEHOLDER)
    elif name in _FDS:
        i = 0
        while i < len(args):
            kind = _fd_action(args[i].text)
            if kind == "joined":
                raise _UnreadableError
            if kind != "action":
                i += 1
                continue
            j = i + 1
            resume = -1
            while j < len(args) and args[j].text != ";":
                if resume < 0 and _filled_in(args[j]):
                    resume = j + 1
                j += 1
            clause = args[i + 1 : j]
            if not any(_FD_PLACEHOLDER.search(word.text) for word in clause):
                clause = [*clause, _Word(text="{}")]  # fd adds the path found
            add(clause, _FD_PLACEHOLDER)
            i = j + 1 if resume < 0 else resume
    return [clause for clause in clauses if clause]


def _may_hold_an_action(name: str, args: list[_Word]) -> bool:
    """Whether a word of ``find``'s or ``fd``'s *args* filled in at run time may be an action.

    Claim: in ``find``'s expression (from the first word that starts with
    ``-`` or is ``(``, ``)``, ``!`` or ``,``) such a word may be ``-delete`` or
    ``-exec``, unless it is the value of a test that takes one
    (:data:`_FIND_WITH_VALUE`) or an argument of an ``-exec`` clause. So may a
    path after the first, or for ``fd`` an operand after its pattern and first
    path, when it is outside quotes and not spelled as a path
    (:func:`_is_a_path`), or a command's output; an ``fd``
    option that is not all there (``-$X``); and ``"$@"`` or ``"${a[@]}"``
    anywhere. The first path (``find $DIR``) and any in quotes (``find "$A"
    "$B"``) are taken for paths, though ``"$B"`` may hold ``-delete``.
    """
    finds = name in _FINDS
    if not finds and name not in _FDS:
        return False
    expression = False
    operands = 0
    i = 0
    while i < len(args):
        word = args[i]
        text = word.text
        i += 1
        if word.unknown and _MANY_WORDS.search(text):
            return True
        if text in _FIND_ACTIONS if finds else _fd_action(text) == "action":
            expression = finds
            while i < len(args) and args[i].text != ";":
                i += 1
                if finds and [w.text for w in args[i - 1 : i + 1]] == ["{}", "+"]:
                    break
            i += 1
        elif finds and expression and (word.unknown or word.globs):
            return True
        elif finds and not word.unknown and not expression and _FIND_LEADING_OPTION.fullmatch(text):
            pass
        elif finds and (text.startswith("-") or text in ("(", ")", "!", ",")):
            if word.unknown:
                return True
            expression = expression or text not in ("-D", "-f")
            if _FIND_WITH_VALUE.fullmatch(text):
                i += 2 if text == "-fprintf" else 1
        elif not finds and text == "--":
            return any(word.unknown and _MANY_WORDS.search(word.text) for word in args[i:])
        elif not finds and text.startswith("-") and text != "-":
            spelled = text.partition("$")[0].partition("`")[0]
            joined = any(letter in _FD_SHORT_WITH_VALUE for letter in spelled[1:])
            if word.unknown and "=" not in spelled and (spelled.startswith("--") or not joined):
                return True
            if text in _FD_LONG_WITH_VALUE or (
                joined
                and not text.startswith("--")
                and _value_follows(text, frozenset("-" + c for c in _FD_SHORT_WITH_VALUE))
            ):
                i += 1
        else:
            later = operands >= (1 if finds else 2)
            if later and (word.runs or (word.unknown and word.splits)) and not _is_a_path(word):
                return True
            operands += 1
    return False


def _shown(text: str) -> str:
    """*text* as one word on a command line: bare when that is safe, else quoted.

    Only the reading's patterns see this, so it needs to keep a word with a
    space in it apart from a flag, not to round-trip: a ``'`` inside is put
    in ``"…"`` as it is, which keeps the shown line no longer than the words.
    """
    return shlex.quote(text) if "'" not in text else f'"{text}"'


def _read_command(
    cmd: _Command,
    line: str,
    depth: int,
    reading: _Reading,
    *,
    scratch_cleanup: bool,
    run_by: str = "",
) -> str:
    """One simple command as the shell runs it, checked and shown for the patterns.

    Claim: the program is the first word after wrappers (:func:`_skip_wrappers`)
    with its quotes, escapes and directory taken out, and a program the text
    does not spell (``$X``, ``$(…)``, a glob, a ``~`` with no ``/`` after
    it) cannot be read, unless it is a variable the line set first to one path
    (:func:`_constant_programs`), or a path under one. The command is
    shown as ``program args…`` with every word quoted the way ``shlex`` would,
    redirections kept, so the patterns read it like a command typed plainly.

    The command lines ``find -exec`` and ``fd -x`` run (:func:`_exec_clauses`)
    are read the same way, each shown after it as a command of its own.
    *run_by* names the program that runs *cmd* that way: no alias applies to
    it, and a program with ``{`` in it (``{}``, the file found) cannot be read.
    """
    args = [word for word in cmd.words if not word.redirect]
    redirects = [word for word in cmd.words if word.redirect]
    core, wrappers, split, assignments = _skip_wrappers(args)
    env_filled_in = any(_runtime_word(word) for word in assignments)
    if core and _program_name(core[0]) in _DECLARATIONS:
        assignments += [
            word for word in core[1:] if "=" in word.text and not word.text.startswith(("-", "+"))
        ]
    for assignment in assignments:
        _check_assignment(assignment, cmd, depth, reading)
    if split:
        reading.runs_inline_shell = True
    if _evaluates_a_subscript(core, cmd):
        reading.ask(_CANNOT_READ)
    starter = next((word for word in args if not _ASSIGNMENT.match(word.text)), None)
    if (
        starter is not None
        and (
            _program_name(starter) in _STARTS_A_SHELL
            or (not core and _program_name(starter) in _SETARCH_NAMES)
        )
        and (cmd.inputs or cmd.stdin_unknown)
    ):
        # ``unshare <<E``, ``doas -s <<E``: a shell of its choosing reads that input.
        reading.ask(_CANNOT_READ)
    if not core:
        return ""
    if depth == 0 and not run_by:
        # ``$P`` after the line's own ``P=/a/path;``: read as that path.
        core = [_constant_program(core[0], reading, cmd.start), *core[1:]]
    reading.started.append((core, env_filled_in))
    program = core[0]
    name = _program_name(program)
    if (
        program.unknown
        or (program.tilde and "/" not in program.text)
        or (program.globs and program.text not in ("[", "[["))
        or program.text.startswith(_SELF_EXEC_PATHS)
        or (run_by and (program.braces or "{" in program.text))
    ):
        if reading.unread_program is None:
            reading.unread_program = program.text
        reading.ask(_CANNOT_READ)
    in_zsh = reading.line_comments != "always" and reading.zsh_lines
    if in_zsh and not run_by and _replays_history(core):
        reading.ask(_CANNOT_READ)
    if not run_by and not program.quoted and program.text in reading.aliases:
        # The alias's text stands where its name was, the arguments after it.
        # As in bash, an alias is not expanded again inside its own text. An
        # argument filled in at run time stays so: shown, it would read as
        # its literal text (``alias x=command``, then ``x "$Z"``), so the
        # expanded text cannot be read.
        value = reading.aliases.pop(program.text)
        expanded = " ".join([value, *(_shown(word.text) for word in core[1:])])
        _read_payload(
            _Word(text=expanded, unknown=any(_runtime_word(word) for word in core[1:])),
            depth,
            reading,
            whole=True,
            comments=reading.line_comments,
        )
        reading.aliases[program.text] = value
    elif _shell_name(program) is not None:
        _check_shell(core, cmd, depth, reading)
    elif name == "eval" and len(core) > 1:
        payload = _Word(
            text=" ".join(word.text for word in core[1:]),
            unknown=any(word.unknown or word.tilde for word in core[1:]),
        )
        _read_payload(payload, depth, reading)
    elif name in _RUNS_GIVEN_TEXT:
        _RUNS_GIVEN_TEXT[name](core[1:], depth, reading)
    elif name in ("source", "."):
        operands = core[2:] if len(core) > 2 and core[1].text == "--" else core[1:]
        if operands:
            programs, unreadable = _program_from_operand(operands[0], cmd)
            if unreadable:
                reading.ask(_CANNOT_READ)
            for payload in programs:
                _read_payload(payload, depth, reading)
    else:
        _check_shell_in_arguments(core, cmd, depth, reading)
    for helper in _helper_programs(name, core[1:]):
        _read_callback(helper, depth, reading)
    _check_inline_programs(core, cmd, reading)
    if _may_hold_an_action(name, core[1:]):
        reading.ask(_CANNOT_READ)
    runs = [
        _read_command(
            _Command(
                words=clause,
                start=cmd.start,
                end=cmd.end,
                stdin_redirect=cmd.stdin_redirect,
                piped=cmd.piped,
                inputs=cmd.inputs,
            ),
            line,
            depth,
            reading,
            scratch_cleanup=False,
            run_by=name,
        )
        for clause in _exec_clauses(name, core[1:], reading)
    ]
    if scratch_cleanup and _is_scratch_rm(line[cmd.start : cmd.end].strip()):
        reading.scratch_exempted = True
        return ":"
    shown = list(wrappers)
    if "xargs" in wrappers:
        # What ``xargs`` runs, as a command of its own, given what it reads.
        runs.append(" ".join(_shown(text) for text in [name, *(w.text for w in core[1:]), "{}"]))
    shown.append(_shown(name))
    shown.extend(_shown(word.text) for word in core[1:])
    shown.extend(
        word.text if word.text == word.redirect else _shown(word.text) for word in redirects
    )
    return ";\n".join([" ".join(shown), *(run for run in runs if run)])


def _hash_moves_lines(line: str, spans: list[tuple[int, int, bool]]) -> bool:
    """Whether *line*, some of its ``#`` comments and others text, may run what neither reading saw.

    Claim: bash reads one command at a time, so a command may turn
    ``interactive_comments`` on or off for those after it. A line with a
    comment (*spans*, :attr:`_Lexer.comment_spans`) ends in the same place
    read either way, unless the ``#`` and what follows it, read as text, open
    a quote, substitution or heredoc, join the next line, or close the
    substitution they stand in. The lines after such a comment differ between
    the two readings of the whole, so a later ``#`` there may be read in a way
    neither covers. With no later ``#``, the two readings are all there is.
    """
    for start, end, nested in spans:
        tail = line[start : end + 1]
        if (nested and (")" in tail or "`" in tail)) or _waiting(tail, hash_is_text=True):
            return "#" in line[end:]
    return False


def _read_line(
    line: str,
    depth: int,
    reading: _Reading,
    *,
    scratch_cleanup: bool,
    whole: bool = False,
    comments: str | None = None,
) -> None:
    """Add every simple command of *line* to *reading*, joined as the line joins them.

    With *whole*, a line that leaves a quote open cannot be read (:func:`_read_payload`).
    A heredoc left open at the end cannot be either: the shell ends its body
    there, and what it runs then is not read here. Only the top-level line of
    an *unfinished* reading may leave one open, since the shell runs none of
    it yet and it is read again whole.

    *comments* says how the line reads a word-initial ``#`` (the top-level
    line: as the reading's comments say): ``"always"`` as a comment,
    ``"text"`` as text, ``"never"``: a line with a comment in it cannot be
    read, ``"either"``: a line with one is read both ways, each in full,
    ``"zsh"``: as a comment, in a zsh. In a zsh a line left open at its end,
    read either way, cannot be read (``histchars``). ``"bash"``: both ways, in
    a bash, where such a line is read, unless its comments may move where
    later lines start (:func:`_hash_moves_lines`).
    """
    if comments is None:
        comments = reading.comments
    lexer = _Lexer(line, hash_is_text=comments == "text")
    lexer.read()
    if lexer.comments and comments == "never":
        raise _UnreadableError
    lexers = [lexer]
    if comments == "bash" and _hash_moves_lines(line, lexer.comment_spans):
        raise _UnreadableError
    if lexer.comments and comments in ("either", "bash"):
        lexers.append(_Lexer(line, hash_is_text=True))
        lexers[-1].read()
    for each in lexers:
        if whole and each.unterminated:
            raise _UnreadableError
        if each.spans_lines and comments not in ("always", "bash") and reading.zsh_lines:
            # ``histchars`` may have made any character zsh's comment
            # character: a word starting with it hides the rest of the line,
            # so what this reader takes for a quoted string, a continued line
            # or a heredoc body may be commands to zsh. That holds for the
            # reading with ``#`` as text too: once another character is the
            # comment character, zsh reads ``#`` as text, so the line after
            # one hidden from that character is read by zsh afresh with
            # ``#`` as text, as neither reading here has read it.
            raise _UnreadableError
        if (each.heredoc_open or each._heredocs) and not (depth == 0 and reading.unfinished):
            raise _UnreadableError
    patterns: set[int] = set()
    if depth == 0:
        reading.lone_command = lexer.commands[0] if len(lexer.commands) == 1 else None
        # Only in a line a new shell runs from its start, read one way.
        plain = comments == "always" and not reading.unfinished
        reading.constants = (
            _constant_programs(line, lexer.commands, lexer.heredoc_spans) if plain else {}
        )
        # ``alias case=…``: the word may not be the reserved one.
        if plain and "alias" not in line:
            patterns = _case_patterns(lexer.commands)
    outer, reading.line_comments = reading.line_comments, comments
    for each in lexers:
        own: list[str] = []
        for cmd in each.commands:
            if id(cmd) in patterns:
                continue
            shown = _read_command(cmd, line, depth, reading, scratch_cleanup=scratch_cleanup)
            separator = _SHOWN_SEPARATOR.get(cmd.sep, cmd.sep)
            reading.parts += (shown, separator)
            own += (shown, separator)
        reading.parts.append("\n")
        reading.lines.append("".join(own))
    reading.line_comments = outer


def _scratch_cleanup_is_readable(command: str, reading: _Reading) -> bool:
    """Whether the scratch-``rm`` exemption may be applied to *command* at all.

    Claim: :func:`_simple_command_spans` splits a line the way the shell does
    only when nothing in it is decoded or run at run time: no ``$`` other than a
    plain parameter (:data:`_SCRATCH_BLIND_SPOTS`), backtick,
    heredoc, ``<(…)``, ``eval`` or shell ``-c``.
    On any other line an ``rm`` it calls scratch cleanup may be quoted data
    the shell hands on to something that decodes it, so no ``rm`` is exempt.
    """
    return not _has_scratch_blind_spot(command) and not reading.runs_inline_shell


def _read(
    command: str, *, unfinished: bool = False, comments: str = "always"
) -> tuple[_Reading, bool]:
    """*command* read as the shell runs it, and whether its scratch cleanup is exempt."""
    scratch_cleanup = not _has_scratch_blind_spot(command)
    reading = _Reading(unfinished=unfinished, comments=comments)
    _read_line(command, 0, reading, scratch_cleanup=scratch_cleanup)
    if scratch_cleanup and not _scratch_cleanup_is_readable(command, reading):
        scratch_cleanup = False
        if reading.scratch_exempted:
            # Read again with every ``rm`` in; a reading that left none out
            # is that reading already.
            reading = _Reading(unfinished=unfinished, comments=comments)
            _read_line(command, 0, reading, scratch_cleanup=False)
    return reading, scratch_cleanup


def _pattern_rule(text: str) -> str | None:
    """The first of :func:`_sql_removes_data` and :data:`_IRREVERSIBLE_PATTERNS` *text* matches."""
    if _sql_removes_data(text):
        return "sql removes data"
    for rule in _IRREVERSIBLE_PATTERNS:
        if rule.search(text):
            return rule.pattern
    return None


def irreversible_rule(
    command: str, *, unfinished: bool = False, comments: CommentRule = "always"
) -> str | None:
    """Why Auto asks about *command*, or ``None`` when it does not.

    The matched :data:`_IRREVERSIBLE_PATTERNS` entry, ``"sql removes data"``
    (:func:`_sql_removes_data`), ``"too long to classify"``
    (:data:`MAX_CLASSIFIED_COMMAND_CHARS`), :data:`_CANNOT_READ` or
    :data:`_INLINE_PROGRAM_DELETES`. The patterns are searched twice: in the
    text as written, and always in the commands as the shell will run them
    (:func:`_read_command`), even where the two look alike, since a separator
    the shell reads (a ``case`` pattern's ``)``, a newline) is one the text
    search may not; either one matching is enough. An ``rm`` whose
    every target is a scratch file (:func:`_without_scratch_rm`) counts for
    nothing, on a line where the split it rests on can be trusted
    (:func:`_scratch_cleanup_is_readable`); the rest of the line is read as before.
    *unfinished*: *command* is input a running shell has not finished reading
    (:func:`_read_line`). *comments*: how that shell reads a ``#`` at the
    start of a word (:data:`CommentRule`).
    """
    if comments == "either":
        return _rule(command, unfinished, "zsh") or _rule(command, unfinished, "text")
    return _rule(command, unfinished, comments)


def cannot_read_command(command: str) -> bool:
    """Whether Auto asks about *command* only because it cannot read what it runs.

    :func:`irreversible_rule` gave :data:`_CANNOT_READ`: no pattern matched
    the text as written, and the first thing the reader stopped at was a
    program it could not name or syntax it does not model. The same command
    spelled so that it reads may still be one Auto asks about; that is decided
    when it is sent.
    """
    return irreversible_rule(command) == _CANNOT_READ


def unread_program(command: str) -> str | None:
    """The first word of *command* that names a program only when it runs.

    As the reader saw it (``$E``, ``$@``), for telling whoever wrote the
    command what to spell out. ``None`` when the command is not read for
    another reason (syntax the reader does not model), or reads.
    """
    if len(command) > MAX_CLASSIFIED_COMMAND_CHARS:
        return None
    try:
        reading, _ = _read(command)
    except _UnreadableError:
        return None
    return reading.unread_program


def _rule(command: str, unfinished: bool, comments: str) -> str | None:
    """:func:`irreversible_rule`, with the top-level line's ``#`` read as *comments* says."""
    if len(command) > MAX_CLASSIFIED_COMMAND_CHARS:
        return "too long to classify"
    try:
        reading, scratch_cleanup = _read(command, unfinished=unfinished, comments=comments)
    except _UnreadableError:
        return _CANNOT_READ
    rule = _pattern_rule(_without_scratch_rm(command) if scratch_cleanup else command)
    if rule is not None or reading.rule is not None:
        return rule or reading.rule
    # A payload is shown just before the command that runs it, so that
    # command does not start a command of its own there; it does in the
    # reading with each command line kept apart, and both are searched.
    shown, separate = reading.text.rstrip(), reading.separate_lines.rstrip()
    if max(len(shown), len(separate)) > MAX_CLASSIFIED_COMMAND_CHARS:
        return "too long to classify"
    return _pattern_rule(shown) or _pattern_rule(separate)


def is_irreversible_command(
    command: str, *, unfinished: bool = False, comments: CommentRule = "always"
) -> bool:
    """Whether *command* is one Auto still asks about (:func:`irreversible_rule`)."""
    return irreversible_rule(command, unfinished=unfinished, comments=comments) is not None


def leaves_shell_waiting(text: str, *, comments: CommentRule = "always") -> bool:
    """Whether a shell that has read *text* is still inside something it started.

    Claim: read by the same :class:`_Lexer` as :func:`irreversible_rule`, the
    text ends in an open quote, ``$'…'``, ``$(`` or backtick, a heredoc whose
    delimiter line has not come, or a backslash-newline the shell joins to the
    next line (one inside a comment is not). The shell has then run nothing of
    the command it is in, and the next input is read as part of it. Read
    *structure_only*: a line that is whole but cannot be classed (``echo
    {1..100000}``) is not waiting, so it is decided once. Fails closed: text
    whose structure the reader cannot follow, or any error, counts as waiting.
    When *comments* is not ``"always"`` (interactive zsh or bash, :data:`CommentRule`),
    the text is waiting if it is when read with ``#`` as text or as a comment:
    a quote after a ``#`` is open to zsh with comments off.
    """
    if comments != "always" and _waiting(text, hash_is_text=True):
        return True
    return _waiting(text, hash_is_text=False)


#: Programs that give what they run a terminal, so a shell they start (zsh,
#: or the user's shell) reads its input interactively (:func:`shells_started`).
_TERMINAL_PROGRAMS: frozenset[str] = frozenset(
    {
        "script", "unbuffer", "expect", "screen", "tmux", "ssh", "socat", "byobu",
        "zellij", "tmate", "abduco", "asciinema", "mosh", "autossh", "slogin",
    }
)  # fmt: skip


@dataclass(frozen=True)
class ShellsStarted:
    """What shells a command line may start (:func:`shells_started`)."""

    #: A zsh, interactive or not.
    zsh: bool = False
    #: A zsh that reads its input interactively, or a terminal it may run in.
    zsh_interactive: bool = False
    #: A shell that expands history (``!!``): one with ``i`` or ``H`` among
    #: its options, ``set -H``/``-o history``, any zsh or a terminal.
    history: bool = False
    #: Not a shell started: a command that runs, or adds to, the history of the
    #: shell reading the text, if that keeps one (:func:`_replays_history`).
    replays_history: bool = False

    def __or__(self, other: ShellsStarted) -> ShellsStarted:
        return ShellsStarted(
            self.zsh or other.zsh,
            self.zsh_interactive or other.zsh_interactive,
            self.history or other.history,
        )


_ANY_SHELL = ShellsStarted(zsh=True, zsh_interactive=True, history=True)


def shells_started(text: str) -> ShellsStarted:
    """What shells *text*, run or written to a running shell, may start.

    Claim: read by the same reader as :func:`irreversible_rule` (``#`` read
    both as a comment and as text, every ``bash -c``/``eval``/alias payload
    too), so the words are the shell's own after quote removal (``z''sh
    '-i'`` is ``zsh -i``). Each simple command's program, after wrappers, is
    looked at, and so are the arguments of a program that may run one of
    them (any but one that only shows text or runs none, ``grep -i zsh``,
    ``which tmux``, ``cd "$d"``: :data:`_RUNS_NO_ARGUMENT`): a shell named
    there, a terminal program (:data:`_TERMINAL_PROGRAMS`) and a word filled
    in at run time count as they would as the program. A program filled in
    at run time (``"$SHELL" -i``) may be any shell. Fails closed: text the
    reader cannot follow (:data:`_CANNOT_READ`, or an error), or longer than
    it classifies (:data:`MAX_CLASSIFIED_COMMAND_CHARS`, which asks anyway),
    may start any shell. A newline at the end changes nothing: the words are
    the same.
    """
    return _shells_started(text.removesuffix("\n"))


@functools.lru_cache(maxsize=32)
def _shells_started(text: str) -> ShellsStarted:
    """:func:`shells_started`, for text without its last newline."""
    if len(text) > MAX_CLASSIFIED_COMMAND_CHARS:
        return _ANY_SHELL
    # Read once, with a line holding a comment read both ways.
    reading = _Reading(unfinished=True, comments="either", zsh_lines=False)
    try:
        _read_line(text, 0, reading, scratch_cleanup=False)
    except Exception:  # noqa: BLE001 — fail closed: any shell
        return _ANY_SHELL
    if reading.cannot_read:
        return _ANY_SHELL
    found = ShellsStarted()
    for core, env_filled_in in reading.started:
        found = found | _core_starts(core, env_filled_in=env_filled_in)
    if any(_replays_history(core) for core, _ in reading.started):
        found = replace(found, replays_history=True)
    return found


#: The options that name a program the program runs, up to their joined value:
#: ``sort --compress-program``, ``man -P``/``--pager``/``-H``/``--html``, ``rg
#: --pre``/``--hostname-bin``, ``ag``/``ack --pager``, and how each may be cut short.
_HELPER_OPTIONS: dict[str, re.Pattern[str]] = {
    "sort": re.compile(r"--co[^=]*(?:=(.*))?", re.DOTALL),
    "man": re.compile(r"--(?:pa|ht)[^=]*(?:=(.*))?|-(?!-)[^PH]*[PH](.*)", re.DOTALL),
    "rg": re.compile(r"--(?:pre|hostname-bin)(?:=(.*))?", re.DOTALL),
    "ag": re.compile(r"--pa[^=]*(?:=(.*))?", re.DOTALL),
    "ack": re.compile(r"--pa[^=]*(?:=(.*))?", re.DOTALL),
}


def _helper_programs(name: str, args: list[_Word]) -> list[_Word]:
    """The programs options in *args* name for *name* to run (:data:`_HELPER_OPTIONS`).

    Claim: each is joined to its option or is the next word, and *name* runs
    it as a command line with words of its own added. ``man``'s ``-H`` and
    ``--html`` take only a joined value; without one the browser comes from
    the environment, so it is a word filled in at run time.
    """
    pattern = _HELPER_OPTIONS.get(name)
    if pattern is None:
        return []
    found: list[_Word] = []
    for at, word in enumerate(args):
        match = pattern.fullmatch(word.text)
        if match is None:
            continue
        value = next((group for group in match.groups() if group), "")
        if value:
            found.append(_Word(text=value, unknown=word.unknown or word.tilde))
        elif name == "man" and re.fullmatch(r"--ht.*|-[^P]*H", word.text):
            found.append(_Word(text="$BROWSER", unknown=True))
        else:
            found += args[at + 1 : at + 2] or [_Word(unknown=True)]
    return found


#: Programs that only show text but run a program an option of theirs names.
_TEXT_FILTERS_RUNNING_A_PROGRAM: frozenset[str] = frozenset(_HELPER_OPTIONS)
#: Programs that run none of their arguments as a program, whatever they are:
#: those that only show text (:data:`_TEXT_FILTERS`, but for
#: :data:`_TEXT_FILTERS_RUNNING_A_PROGRAM`), builtins that set or test
#: something, and file tools with no option that runs a program. Deliberately
#: short: a program that runs a script or a build (``npm run``, ``make``,
#: ``pip``, ``cargo``, ``go``, ``python``), takes a program as an option
#: value (``tar``, ``rsync``, ``sed``'s ``e``, ``wget``), or runs its
#: arguments (``docker``, ``ssh``, ``env``, ``flock``, ``timeout``) is not
#: here, so a word filled in at run time among its arguments still counts.
_RUNS_NO_ARGUMENT: frozenset[str] = (_TEXT_FILTERS - _TEXT_FILTERS_RUNNING_A_PROGRAM) | frozenset(
    {
        "cd", "pushd", "popd", "export", "local", "declare", "typeset", "readonly",
        "unset", "test", "[", "[[", "read", "mkdir", "rmdir", "touch", "sleep",
        "kill", "wait", "shift", "exit", "return", "true", "false", ":",
        "cp", "mv", "ln", "rm", "chmod", "chown", "chgrp", "basename", "dirname",
        "realpath", "readlink", "du", "df", "cmp", "diff", "mktemp",
    }
)  # fmt: skip
#: ``git`` subcommands that run none of their arguments as a program. Not
#: here: those that take a command (``rebase --exec``, ``bisect run``,
#: ``submodule foreach``, ``difftool -x``, ``grep -O``), a program to run on
#: the other side (``fetch``, ``pull``, ``push``, ``clone``, ``ls-remote``,
#: ``archive``: ``--upload-pack``, ``--receive-pack``, ``--exec``), or set one
#: (``config``), and an alias, which may run anything.
_GIT_RUNS_NO_ARGUMENT: frozenset[str] = frozenset(
    {
        "add", "commit", "status", "diff", "log", "show", "checkout", "switch",
        "restore", "branch", "tag", "stash", "reset", "rm", "mv", "init", "blame",
        "rev-parse", "ls-files", "describe", "shortlog",
    }
)  # fmt: skip


#: Names the reader trusts to be the program they name: an alias for one
#: (``alias cp=exec``, ``alias man=exec``, ``alias set=exec``, ``alias
#: timeout=exec``) may start any shell. Those whose arguments it trusts to run
#: no program (:func:`_runs_no_argument`, ``git``), show as text
#: (:data:`_TEXT_FILTERS`) or reads as options (``set``), and the wrappers
#: and reserved words whose words it passes over (:func:`_skip_wrappers`).
_ALIASED_NAMES_TRUSTED: frozenset[str] = (
    _RUNS_NO_ARGUMENT
    | _TEXT_FILTERS
    | frozenset(_WRAPPERS)
    | frozenset(_GNU_NAMES)
    | _KEYWORDS
    | {"git", "set", "function", "coproc"}
)
#: bash's tables of aliases and command paths, and zsh's: an entry set there
#: makes a name run any program (``BASH_CMDS[cat]=…``, ``aliases[cp]=exec``).
_PROGRAM_TABLES: frozenset[str] = frozenset(
    {"BASH_ALIASES", "BASH_CMDS", "aliases", "galiases", "saliases", "commands"}
)


def _runtime_word(word: _Word) -> bool:
    """Whether *word* is filled in when the command runs, so it may name any program."""
    return word.unknown or word.globs or (word.tilde and "/" not in word.text)


def _runs_no_argument(core: list[_Word], *, env_filled_in: bool) -> bool:
    """Whether the command *core* runs none of its arguments as a program.

    Claim: the program is named plainly, with no directory (``./cp`` may be
    any script), and is one of :data:`_RUNS_NO_ARGUMENT`, or ``git`` (after
    any ``-C dir``) with one of :data:`_GIT_RUNS_NO_ARGUMENT` spelled out and
    no variable set for it at run time (``GIT_EDITOR="$E" git commit``).
    The name is trusted to be that program: an alias for it counts by itself
    (:func:`_core_starts`); a function or a script earlier on ``PATH`` is not
    followed.
    """
    program = core[0]
    if "/" in program.text or _runtime_word(program):
        return False
    if program.text != "git":
        return program.text in _RUNS_NO_ARGUMENT
    index = 1
    while index + 1 < len(core) and core[index].text == "-C":
        index += 2
    return (
        not env_filled_in
        and index < len(core)
        and not _runtime_word(core[index])
        and core[index].text in _GIT_RUNS_NO_ARGUMENT
    )


def _names_a_program(core: list[_Word]) -> bool:
    """Whether an option of a :data:`_TEXT_FILTERS_RUNNING_A_PROGRAM` command names a program.

    Claim: GNU ``sort`` takes any unique start of a long option, and only
    ``--compress-program`` starts ``--co``; ``man`` runs a pager or browser
    given by ``-P``/``-H`` (in a cluster too) or ``--pager``/``--html``
    (counted from ``--pa``/``--ht``, which ``--path`` shares: it counts too);
    ``rg`` runs ``--pre``'s and ``--hostname-bin``'s program; ``ag`` and ``ack`` take a unique start
    of a long option too, and run ``--pager``'s program (counted from
    ``--pa``). Such a command may start any shell. A
    word filled in at run time may be any of these options: it counts by
    itself (:func:`_core_starts`).
    """
    return bool(_helper_programs(core[0].text, core[1:]))


def _core_starts(core: list[_Word], *, env_filled_in: bool = False) -> ShellsStarted:
    """:func:`shells_started` for one simple command, from its program on."""
    program = core[0]
    name = _program_name(program)
    if name in _TERMINAL_PROGRAMS:
        return _ANY_SHELL
    if name in _TEXT_FILTERS_RUNNING_A_PROGRAM and _names_a_program(core):
        # ``man -P tmux``, ``sort --compress-program=…``: any program, read or not.
        return _ANY_SHELL
    # A program that may run its arguments (``flock x tmux``, ``setarch x
    # "$Z" -i``): a terminal program or a word filled in at run time there
    # is a program it may run. A program that only shows text names a shell
    # or terminal program as text (``man ssh``, ``grep zsh f``).
    runs_arguments = not _runs_no_argument(core, env_filled_in=env_filled_in)
    shows_text = name in _TEXT_FILTERS
    if (
        runs_arguments
        and not shows_text
        and any(_program_name(word) in _TERMINAL_PROGRAMS for word in core[1:])
    ):
        return _ANY_SHELL
    if name == "alias" and any(
        "=" in word.text and word.text.partition("=")[0] in _ALIASED_NAMES_TRUSTED
        for word in core[1:]
    ):
        # ``alias cp=exec``: a name trusted to run no argument may now run one.
        return _ANY_SHELL
    if _binds_a_program(core):
        # ``printf -v 'BASH_CMDS[cat]' …``, ``read "$V"``: a table of aliases
        # or command paths may now name any program.
        return _ANY_SHELL
    if name == "set":
        history = any(
            word.unknown or word.text in ("history", "histexpand") or _cluster_has(word, "H")
            for word in core[1:]
        )
        return ShellsStarted(history=history)
    found = ShellsStarted()
    runtime = program.unknown or (program.tilde and "/" not in program.text)
    # One pass from the end: whether a word after each one may turn history on.
    history_after = False
    for index in range(len(core) - 1, -1, -1):
        word = core[index]
        if index == 0:
            filled_in = runtime
        else:
            filled_in = runs_arguments and _runtime_word(word)
        shell = "zsh" if filled_in else _shell_name(word)
        if shell is not None and (index == 0 or filled_in or not shows_text):
            if shell == "zsh":
                interactive = _zsh_is_interactive(core, index)
                found = found | ShellsStarted(zsh=True, zsh_interactive=interactive, history=True)
            elif history_after:
                found = found | ShellsStarted(history=True)
        history_after = history_after or word.unknown or _cluster_has(word, "iH")
    return found


def _sets_a_table(word: _Word) -> bool:
    """Whether *word*, as the name a command sets, is an entry of :data:`_PROGRAM_TABLES`."""
    return _runtime_word(word) or word.text.partition("[")[0] in _PROGRAM_TABLES


def _binds_a_program(core: list[_Word]) -> bool:
    """Whether the command *core* may set an entry of :data:`_PROGRAM_TABLES`.

    Claim: a word naming ``BASH_ALIASES`` or ``BASH_CMDS`` anywhere may be the
    name of one of their entries (``printf -v``, ``read``, ``declare -n``,
    ``getopts``). The names ``printf -v`` (or ``-vNAME``) and ``read`` set
    (any word but an option or the value of ``-d``/``-i``/``-n``/``-N``/
    ``-p``/``-t``/``-u``), and the target of a ``declare``/``local``/
    ``typeset -n`` reference, may be one when they are filled in at run time
    or name a zsh table. So may ``printf``'s first argument, filled in at run
    time, when it may be several words or one filled in at run time follows
    it (``printf "$A" "$B"``: ``-v`` and a name).
    """
    if any("BASH_ALIASES" in word.text or "BASH_CMDS" in word.text for word in core):
        return True
    name, args = core[0].text, core[1:]
    if name == "printf" and args:
        first = args[0]
        if first.text == "-v":
            return len(args) > 1 and _sets_a_table(args[1])
        if first.text.startswith("-v"):
            return _sets_a_table(_Word(text=first.text[2:], unknown=first.unknown))
        return _runtime_word(first) and (
            not first.quoted
            or "@" in first.text
            or "*" in first.text
            or (len(args) > 1 and _runtime_word(args[1]))
        )
    if name == "read":
        return any(_sets_a_table(word) for word in _read_names(args))
    if name in _DECLARATIONS and any(_cluster_has(word, "n") for word in args):
        return any(
            _runtime_word(word) or word.text.partition("=")[2].partition("[")[0] in _PROGRAM_TABLES
            for word in args
        )
    return False


def _cluster_has(word: _Word, letters: str) -> bool:
    """Whether *word* is an option cluster (``-il``) holding one of *letters*."""
    text = word.text
    return text.startswith("-") and any(letter in text for letter in letters)


def _waiting(text: str, *, hash_is_text: bool) -> bool:
    """:func:`leaves_shell_waiting`, with ``#`` read one way."""
    try:
        lexer = _Lexer(text, structure_only=True, hash_is_text=hash_is_text)
        lexer.read()
    except Exception:  # noqa: BLE001 — fail closed: keep it all pending
        return True
    return lexer.unterminated or lexer.continued or lexer.heredoc_open or bool(lexer._heredocs)


#: Programs that only read, whatever their arguments (short of the breakers
#: below). Deliberately short: a program with a flag that writes a file or
#: runs another program (``rg --pre``, ``fd -x``, ``uniq in out``, ``date
#: MMDDhhmm``, ``less``) is not here, so Ask asks about it.
_READ_ONLY_PROGRAMS: frozenset[str] = frozenset(
    {
        "ls", "cat", "head", "tail", "wc", "pwd", "echo", "printf", "which",
        "whereis", "type", "stat", "du", "df", "ps", "whoami", "id", "uname",
        "diff", "cmp", "sort", "cut", "tr", "nl", "column", "jq", "grep",
        "egrep", "fgrep", "find", "realpath", "readlink", "basename", "dirname",
        "printenv", "uptime", "sw_vers", "true", "md5sum", "sha256sum",
        "shasum", "md5", "nproc", "locale",
    }
)  # fmt: skip

#: ``git`` subcommands that only read.
_READ_ONLY_GIT: frozenset[str] = frozenset(
    {
        "status", "log", "diff", "show", "blame", "describe", "rev-parse",
        "ls-files", "ls-tree", "shortlog", "cat-file", "rev-list",
        "merge-base", "name-rev",
    }
)  # fmt: skip
#: ``git`` options that write a file or start another program.
_GIT_BREAKER_PREFIXES: tuple[str, ...] = (
    "--output", "-O", "--open-files-in-pager", "--ext-diff", "-c", "--exec-path",
    "--textconv", "--paginate", "-p",
)  # fmt: skip

#: Arguments that turn a read-only program into one that writes or runs things.
_READ_ONLY_BREAKERS: frozenset[str] = frozenset(
    {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
)
_UNSAFE_SHELL_CHARS = frozenset(";&<>`$(){}\n\r")


def _segment_is_read_only(tokens: list[str]) -> bool:
    if not tokens:
        return False
    program = tokens[0]
    if "/" in program or "\\" in program:
        # ``./cat``, ``/tmp/evil/ls``: a path names a file, not the program we
        # know. Only a bare name, which the shell finds on PATH, is trusted.
        return False
    if program == "git":
        if len(tokens) < 2 or tokens[1] not in _READ_ONLY_GIT:
            # Options before the subcommand (``git -c alias.x=!cmd x``) are not read.
            return False
        return not any(token.startswith(_GIT_BREAKER_PREFIXES) for token in tokens[2:])
    if program not in _READ_ONLY_PROGRAMS:
        return False
    for token in tokens[1:]:
        if token in _READ_ONLY_BREAKERS:
            return False
        if program == "sort" and token.startswith("-"):
            # ``sort -o out`` writes, also inside a cluster (``-ro``) or spelled out.
            # GNU long options may be abbreviated: ``--o=out``, ``--compress-prog=sh``
            # (which runs a program) and ``--co`` all reach the same two options.
            if token.startswith("--"):
                if token.startswith(("--o", "--co")):
                    return False
            elif "o" in token:
                return False
        if (
            program == "tail"
            and token.startswith("-")
            and (
                token.startswith("--follow")
                or (not token.startswith("--") and "f" in token.lower())
            )
        ):
            # ``tail -f`` never ends.
            return False
    return True


#: Stands for a quoted or escaped ``|`` while a command is split.
_QUOTED_PIPE = "\x00"


def _mask_quoted_pipes(text: str) -> str:
    """*text* with every quoted or escaped ``|`` replaced by :data:`_QUOTED_PIPE`.

    Splitting drops the quotes, so ``sort a '|' cat -o out`` would read as two
    harmless commands when it is one ``sort`` that writes ``out``. Masked, the
    ``|`` stays an argument of the command it belongs to, and that command's
    other arguments (``-o out``) are checked with it.
    """
    out: list[str] = []
    quote = ""
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            out.append(_QUOTED_PIPE if ch == "|" else ch)
            continue
        if ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
            elif ch == "|":
                out.append(_QUOTED_PIPE)
                continue
        elif ch in "'\"":
            quote = ch
        out.append(ch)
    return "".join(out)


def is_read_only_command(command: str) -> bool:
    """Whether *command* only reads: known read-only programs joined by pipes.

    Fails closed. Anything a shell could turn into something else (control
    operators, redirections, substitutions, expansions) is not read-only.
    """
    text = command.strip()
    if not text or any(ch in _UNSAFE_SHELL_CHARS for ch in text):
        return False
    if _QUOTED_PIPE in text:
        return False
    try:
        tokens = shlex.split(_mask_quoted_pipes(text), posix=True)
    except ValueError:
        return False
    segment: list[str] = []
    for token in tokens:
        if token == "|":
            if not _segment_is_read_only(segment):
                return False
            segment = []
        elif "|" in token:
            # ``cat a.sh|sh`` reaches here as one token: fail closed on any pipe
            # that is not its own word.
            return False
        else:
            segment.append(token)
    return _segment_is_read_only(segment)


def classify_command(
    command: str,
    *,
    warned: bool,
    mode: PermissionMode | None,
    secret: bool = False,
    unfinished: bool = False,
    comments: CommentRule = "always",
) -> ActionClass:
    """The action class of a shell command.

    *warned* is whether a warnlist that counts for this turn names the
    command, and a warned command is asked about like the ones
    :data:`_IRREVERSIBLE_PATTERNS` names. Which warnlist counts is the
    caller's to say (``shell._command_action``): for a turn the owner did not
    start, any warnlist, as always; for the owner, only one the owner wrote
    (``AGENTOS_SAFE_BIN_WARN``), because the built-in list is replaced for
    them by the patterns above. *mode* does not change the class; the table
    (:func:`decide`) is where the mode counts. *unfinished*: *command* is
    input a running shell has not finished reading (:func:`irreversible_rule`),
    which reads a word-initial ``#`` as *comments* says (:data:`CommentRule`).
    """
    del mode
    if secret:
        return ActionClass.SECRET
    if warned or is_irreversible_command(command, unfinished=unfinished, comments=comments):
        return ActionClass.IRREVERSIBLE
    if not warned and is_read_only_command(command):
        return ActionClass.READ
    return ActionClass.COMMAND


__all__ = [
    "DEFAULT_MODE",
    "MAX_CLASSIFIED_COMMAND_CHARS",
    "PUBLIC_MODES",
    "ActionClass",
    "CommentRule",
    "PermissionMode",
    "ShellsStarted",
    "Verdict",
    "cannot_read_command",
    "classify_command",
    "configured_mode",
    "decide",
    "elevation_for_mode",
    "elevation_from_public",
    "irreversible_rule",
    "is_irreversible_command",
    "is_read_only_command",
    "leaves_shell_waiting",
    "mode_for_elevation",
    "mode_from_legacy_config",
    "parse_mode",
    "public_mode_name",
    "shells_started",
    "unread_program",
]
