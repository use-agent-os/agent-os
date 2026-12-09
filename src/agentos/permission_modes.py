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

import os
import re
import shlex
import tempfile
from enum import StrEnum
from typing import Any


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
#: below are searched on the gateway's event loop, and several of them take time
#: that grows with the square of a line's length on text built to make them (one
#: line that repeats ``rm`` or ``git push`` thousands of times): about half a
#: second at this length, where an ordinary command of this size takes a few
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


_IRREVERSIBLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        # rm with a recursive or force flag, short (-rf, -fR) or long.
        r"\brm\b(?:\s+\S+)*?\s+(?:-[A-Za-z]*[rRf][A-Za-z]*|--recursive|--force)\b",
        r"\bgit\s+push\b.*(?:--force\b|--force-with-lease\b|\s-f\b|\s\+\S+)",
        r"\bgit\s+reset\b.*--hard\b",
        r"\bgit\s+clean\b.*\s-[A-Za-z]*f",
        r"\bgit\s+branch\b.*\s-D\b",
        r"\bsudo\b",
        r"\bfind\b.*\s-delete\b",
        r"\bshred\b",
        # Throwing away uncommitted work, or a remote branch.
        r"\bgit\s+(?:checkout|restore)\b.*(?:\s--\s|\s\.(?:\s|$))",
        r"\bgit\s+restore\b",
        r"\bgit\s+stash\s+(?:clear|drop)\b",
        r"\bgit\s+push\b.*(?:--delete\b|\s-d\b|\s:\S+)",
        # Deleting through another program.
        r"(?:\bxargs\b|\s-exec(?:dir)?\b).*\brm\b",
        r"\b(?:chmod|chown|chgrp)\b.*\s-[A-Za-z]*R",
        r"\bcrontab\s+-r\b",
        # Running whatever a download or a pipe hands over.
        r"\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b",
        # ``curl x | python3``: an interpreter reading its program from the pipe.
        # Nothing after it, or ``-`` (stdin as the program, arguments or not);
        # ``cat data | python3 report.py`` names its own script and is not this.
        r"\|\s*(?:sudo\s+)?(?:python3?|node|perl|ruby|php)(?:\s+-(?:\s|$)|\s*(?:$|[;&|]))",
        # ``curl -o x.sh URL; sh x.sh``: a download, then an interpreter that may
        # be running it: handed a script file, or reading its program from
        # stdin. An interpreter whose program is written in the command itself
        # (``python3 -c '…'``, ``bash -lc '…'``, ``node -e``, ``perl -ne``,
        # ``ruby -e``, a heredoc) is running that text, not the download:
        # ``curl -o a.json URL; python3 -c 'json.load(open("a.json"))'`` reads
        # the file as data. Each interpreter is followed by one fixed-shape
        # lookahead, so the search costs what it did before.
        r"\b(?:curl|wget)\b.*(?:&&|;)\s*(?:sudo\s+)?"
        r"(?:(?:(?:ba|z|da|k)?sh|python3?)\b(?!\s+-[A-Za-z]*c\s)"
        r"|node\b(?!\s+(?:-[ep]|--eval|--print)[\s=])"
        r"|perl\b(?!\s+-[A-Za-z]*[eE]\s)"
        r"|ruby\b(?!\s+-[A-Za-z]*e\s))"
        r"(?!\s*(?:-\s*)?<<)",
        # Deleting a file at all: ``rm x`` as a command of its own (not ``git
        # rm``, ``docker run --rm``, ``npm run rm-cache``).
        r"(?:^|[;&|(]|\bthen\b|\bdo\b)\s*"
        r"(?:(?:env|time|nohup|nice|command|exec)\s+|\w+=\S*\s+)*"
        r"(?:\S*/)?(?:rm|unlink|srm)\s+\S",
        # Disks and filesystems.
        r"\bdd\b.*\bof=",
        r"\bmkfs(?:\.\w+)?\b",
        r"\bwipefs\b",
        r"\bdiskutil\s+(?:erase\w*|reformat|partitionDisk|secureErase|apfs\s+delete\w*)\b",
        # Infrastructure, containers and clusters.
        # ``terraform plan -destroy`` only plans; ``apply -destroy`` destroys.
        r"\b(?:terraform|tofu)\s+(?:-chdir=\S+\s+)?(?:destroy\b|apply\b.*\s-destroy\b)",
        r"\bpulumi\s+(?:destroy|stack\s+rm)\b",
        r"\bcdk\s+destroy\b",
        # ``delete`` as kubectl's verb, after any flags (``-n prod delete``); not
        # a resource that is merely named ``delete-me``.
        r"\bkubectl\s+(?:-{1,2}[\w-]+(?:=\S+|\s+[^-\s]\S*)?\s+)*delete(?:\s|$)",
        r"\bhelm\s+(?:uninstall|delete)\b",
        r"\bdocker\b.*\bprune\b",
        r"\bdocker\s+volume\s+rm\b",
        r"\bdocker(?:\s+compose|-compose)\b.*\bdown\b.*(?:\s-v\b|--volumes\b)",
        r"\b(?:aws|gcloud|az|doctl|flyctl|fly|heroku|vercel|supabase)\b.*\s"
        r"(?:delete(?:-[a-z-]+)?|destroy|rm|rb|remove(?:-[a-z-]+)?|terminate(?:-[a-z-]+)?|purge)"
        r"(?:\s|$)",
        r"\bheroku\s+\S*:(?:destroy|delete|remove)\b",
        r"\bgh\s+(?:repo|release)\s+delete\b",
        # A copy that deletes what the source does not have.
        r"\brsync\b.*\s--(?:del\b|delete|remove-source-files)",
        # Publishing: a released version cannot be taken back.
        r"\b(?:npm|pnpm|yarn|bun|cargo|uv|poetry|flit|hatch)\s+publish\b",
        r"\btwine\s+upload\b",
        r"\bgem\s+push\b",
        # Sending funds from a command line.
        r"\bcast\s+(?:send|publish)\b",
        r"\b(?:solana|spl-token)\s+transfer\b",
        r"\bbitcoin-cli\b.*\bsend\w*",
    )
)


#: Where a command's own throwaway files live. ``rm`` of a path inside one
#: (never the root itself) is cleanup, not a deletion worth asking about.
_FIXED_SCRATCH_ROOTS: tuple[str, ...] = ("/tmp", "/private/tmp")
_TMPDIR_REF_RE = re.compile(r"\$\{TMPDIR\}|\$TMPDIR(?![A-Za-z0-9_])")
#: In an ``rm`` the scratch exemption reads, anything the shell would expand
#: or redirect: a variable other than ``$TMPDIR``, a substitution, a group.
_SCRATCH_RM_UNSAFE_CHARS = frozenset("$`(){}<>!\n\r")
_RM_PROGRAMS: frozenset[str] = frozenset({"rm", "/bin/rm", "/usr/bin/rm"})
_RM_SHORT_FLAGS = frozenset("rRfvdiI")
_RM_LONG_FLAGS: frozenset[str] = frozenset({"--recursive", "--force", "--verbose", "--dir"})
_GLOB_CHARS = frozenset("*?[")
_BRACKET_EXPRESSION_RE = re.compile(r"\[[^]]*\]")


def _scratch_roots() -> list[str]:
    """The scratch directories, resolved (``/tmp`` is ``/private/tmp`` on macOS)."""
    roots = [*_FIXED_SCRATCH_ROOTS, tempfile.gettempdir()]
    tmpdir = os.environ.get("TMPDIR")
    if tmpdir:
        roots.append(tmpdir)
    resolved: list[str] = []
    for root in roots:
        real = os.path.realpath(root).rstrip("/")
        if real and real != "/" and real not in resolved:
            resolved.append(real)
    return resolved


def _under(path: str, root: str, *, or_equal: bool = False) -> bool:
    return (or_equal and path == root) or path.startswith(root + "/")


def _rm_operand_is_scratch(operand: str, roots: list[str]) -> bool:
    """Whether deleting *operand* can only remove a file inside a scratch root.

    The path is resolved as the shell will reach it: symlinks first, then
    ``..`` (``os.path.realpath``; normalizing first would read
    ``/tmp/link/../x`` as ``/tmp/x``). A glob may only sit in the last
    component, after literal text: ``/tmp/aos_*.json`` but not ``/tmp/*``
    or ``/tmp/*/x``.
    """
    if not operand.startswith("/"):
        return False
    head, _, last = operand.rstrip("/").rpartition("/")
    if any(ch in _GLOB_CHARS for ch in head):
        return False
    if any(ch in _GLOB_CHARS for ch in last):
        literal = _BRACKET_EXPRESSION_RE.sub("", last)
        if not literal.strip("*?.") or last in (".", ".."):
            return False
        parent = os.path.realpath(head or "/")
        return any(_under(parent, root, or_equal=True) for root in roots)
    real = os.path.realpath(operand)
    return any(_under(real, root) for root in roots)


def _is_scratch_rm(segment: str) -> bool:
    """Whether *segment* (one simple command) is an ``rm`` of scratch files only.

    Every operand must be a literal absolute path (``$TMPDIR`` aside) that
    resolves inside ``/tmp``, the platform temp directory or ``$TMPDIR``,
    and not the directory itself. Options are only the ones that choose how
    to delete, not what.
    """
    tmpdir = os.environ.get("TMPDIR", "")
    if _TMPDIR_REF_RE.search(segment):
        if not tmpdir:
            return False
        segment = _TMPDIR_REF_RE.sub(lambda _m: tmpdir, segment)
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
    roots = _scratch_roots()
    return all(_rm_operand_is_scratch(operand, roots) for operand in operands)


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


def irreversible_rule(command: str) -> str | None:
    """Why Auto asks about *command*, or ``None`` when it does not.

    The matched :data:`_IRREVERSIBLE_PATTERNS` entry, ``"sql removes data"``
    (:func:`_sql_removes_data`), or ``"too long to classify"``
    (:data:`MAX_CLASSIFIED_COMMAND_CHARS`). An ``rm`` whose every target is a
    scratch file (:func:`_without_scratch_rm`) counts for nothing; the rest
    of the line is read as before.
    """
    if len(command) > MAX_CLASSIFIED_COMMAND_CHARS:
        return "too long to classify"
    checked = _without_scratch_rm(command)
    if _sql_removes_data(checked):
        return "sql removes data"
    for pattern in _IRREVERSIBLE_PATTERNS:
        if pattern.search(checked):
            return pattern.pattern
    return None


def is_irreversible_command(command: str) -> bool:
    """Whether *command* is one Auto still asks about (:func:`irreversible_rule`)."""
    return irreversible_rule(command) is not None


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
) -> ActionClass:
    """The action class of a shell command.

    *warned* is whether a warnlist that counts for this turn names the
    command, and a warned command is asked about like the ones
    :data:`_IRREVERSIBLE_PATTERNS` names. Which warnlist counts is the
    caller's to say (``shell._command_action``): for a turn the owner did not
    start, any warnlist, as always; for the owner, only one the owner wrote
    (``AGENTOS_SAFE_BIN_WARN``), because the built-in list is replaced for
    them by the patterns above. *mode* does not change the class; the table
    (:func:`decide`) is where the mode counts.
    """
    del mode
    if secret:
        return ActionClass.SECRET
    if warned or is_irreversible_command(command):
        return ActionClass.IRREVERSIBLE
    if not warned and is_read_only_command(command):
        return ActionClass.READ
    return ActionClass.COMMAND


__all__ = [
    "DEFAULT_MODE",
    "MAX_CLASSIFIED_COMMAND_CHARS",
    "PUBLIC_MODES",
    "ActionClass",
    "PermissionMode",
    "Verdict",
    "classify_command",
    "configured_mode",
    "decide",
    "elevation_for_mode",
    "elevation_from_public",
    "irreversible_rule",
    "is_irreversible_command",
    "is_read_only_command",
    "mode_for_elevation",
    "mode_from_legacy_config",
    "parse_mode",
    "public_mode_name",
]
