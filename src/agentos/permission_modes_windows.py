"""Windows command lines for the Auto check: ``cmd.exe`` and PowerShell.

:func:`agentos.permission_modes.irreversible_rule` reads a command line the
way bash runs it. On Windows the shell tool hands the line to ``cmd.exe``
(``asyncio.create_subprocess_shell``), which has its own deletions (``rd /s``,
``del``), its own escapes (``^``), and expands ``%VAR%`` before it splits the
line. :func:`windows_rule` reads a line the way ``cmd.exe`` does, and the
text a line hands to ``cmd /c`` or to PowerShell (``-Command`` text, and the
base64 of ``-EncodedCommand``), and names what in it cannot be undone. It only
adds to what the POSIX reading asks: its answer is consulted when that one
found nothing.

Where it applies: on a Windows host (:data:`HOST_IS_WINDOWS`), where every
line is a ``cmd.exe`` line, and on any host for a ``cmd``, ``powershell`` or
``pwsh`` the POSIX reading finds where a command starts (WSL's ``cmd.exe``,
PowerShell on Linux): after a pipe, a wrapper, ``exec``, in ``$(…)``, or
among the words of a program that may run it (``find -exec``). There only
those invocations are read; a shell's name as a word of ``grep`` or ``tee``
is text.

This module imports nothing from AgentOS: the caller hands in the POSIX
patterns (*pattern_rule*), which are searched in every text read here as well.
"""

from __future__ import annotations

import base64
import binascii
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

#: Whether the shell tool runs command lines through ``cmd.exe`` on this host.
#: Tests patch it to read a line as Windows would on any host.
HOST_IS_WINDOWS: bool = sys.platform == "win32"

#: The rule names, as :func:`agentos.permission_modes.irreversible_rule` returns them.
CANNOT_READ = "cannot read what runs"
INLINE_PROGRAM_DELETES = "inline program deletes files"
RULE_TREE = "cmd removes a directory tree (rd /s)"
RULE_DELETE = "cmd deletes files (del, erase)"
RULE_DISK = "formats or wipes a disk"
RULE_MIRROR = "robocopy deletes what the source does not have (/mir, /purge)"
RULE_ACL = "recursive permission or owner change (icacls /t, takeown /r, cacls /t)"
RULE_BACKUPS = "deletes shadow copies or backups"
RULE_PS_REMOVE = "PowerShell deletes items (Remove-Item)"
RULE_PS_CLEAR = "PowerShell empties a file (Clear-Content)"
RULE_RECYCLE_BIN = "empties the recycle bin"
RULE_WSL = "deletes a WSL distribution (wsl --unregister)"
#: Files a written script is run from (``echo … > x.cmd``).
_SCRIPT_SUFFIXES = (".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".js", ".wsf")
#: What ``mshta`` may be handed and still run only a file or a page: a plain
#: ``.hta`` path (lower case) or an http(s) address.
_PLAIN_HTA = re.compile(r"https?://[^\s\"'<>^`]+|(?:[a-z]:)?[\w .\\/~()+,=-]*\.hta")

#: How many ``cmd /c`` / ``powershell -Command`` layers are read; one more cannot be.
_MAX_DEPTH = 4
#: Characters read in all, per character of the line, plus a floor (:attr:`_Reading.budget`).
_BUDGET_PER_CHAR = 8
_BUDGET_BASE = 4096
#: ``if``, ``call`` and ``start`` read one inside another in one command.
_MAX_HOPS = 16
#: Windows shell invocations read in one line on another host; past it, it cannot be read.
_MAX_INVOCATIONS = 32
#: The same, for :mod:`agentos.permission_modes`, which stops keeping them past it.
MAX_INVOCATIONS = _MAX_INVOCATIONS

#: A line that names one of the Windows shells, however a POSIX shell or
#: ``cmd.exe`` spells the name (quotes, ``\``, ``^`` and backticks taken out).
_INVOKES = re.compile(
    r"(?i)(?<![\w.-])(?:cmd|powershell|pwsh)(?:-?[\d.]+|-preview)?(?:\.exe)?(?![\w-])"
)
#: A program word that is one of the Windows shells (:func:`names_windows_shell`).
_WINDOWS_SHELL_WORD = re.compile(
    r"(?:cmd|powershell(?:-?[\d.]+)?|pwsh(?:-?[\d.]+|-preview)?)(?:\.exe)?"
)
_SPELLING = re.compile(r"[\"'^`$]")
_SPELLING_AND_ESCAPES = re.compile(r"[\"'^`$\\]")
#: Brace expansion's punctuation, read as blanks (``{cmd.exe,}``).
_BRACES = str.maketrans("{},", "   ")
#: What ``cmd.exe`` expands before or while it runs a line: ``%VAR%``, ``%~dp0``,
#: ``%1``, a ``for`` variable (``%i``, ``%%i``), and ``!VAR!`` (delayed expansion).
_CMD_VARIABLE = re.compile(r"%[^%\s]*%|%~|%%?[A-Za-z0-9*]|![^!\s]+!")
#: A ``%NAME%`` in text a second ``cmd.exe`` reads (``cmd /c``, ``for /f``,
#: ``start``, ``forfiles /c``): one the first left as written, a name the line
#: itself may set by then (``set X=…& cmd /c echo %X%``), is expanded there.
_REREAD_VARIABLE = re.compile(r"%[^%\r\n]+%")
#: A character that makes ``cmd.exe`` run a line other than as written.
_CMD_REWRITES = re.compile(r"\^|" + _CMD_VARIABLE.pattern)
#: Word delimiters ``cmd.exe`` uses besides blanks.
_CMD_DELIMITERS = frozenset(" \t,;=\x0b\x0c\xa0")
#: Where a ``cmd.exe`` builtin's name ends: ``rd/s``, ``cd..``, ``del"x"``.
_NAME_END = re.compile(r"[/\\.+,;=(\[\]\"']")

_SHELLS = frozenset({"cmd", "powershell", "pwsh"})
_PWSH_NAME = re.compile(r"pwsh(?:-?[\d.]+|-preview)?|powershell(?:-?[\d.]+)?")
#: Programs that only show or search text: a shell named among their words is text.
_TEXT_FILTERS = frozenset(
    {"echo", "rem", "findstr", "find", "type", "more", "title", "where", "help", "write-host",
     "write-output", "select-string", "sls", "out-host", "write-verbose", "write-debug"}
)  # fmt: skip
#: What ``cmd.exe`` runs that only filters text it is piped: a shell name
#: among their words is text (``dir | findstr cmd``).
TEXT_FILTERS: frozenset[str] = frozenset({"findstr", "find", "more", "sort", "clip"})

#: PowerShell's Remove-Item, by its names and aliases.
_PS_REMOVE = frozenset({"remove-item", "ri", "rm", "rmdir", "rd", "del", "erase"})
_PS_CLEAR = frozenset({"clear-content", "clc"})
_PS_DISK = frozenset({"format-volume", "clear-disk", "initialize-disk", "remove-partition"})
_PS_RECYCLE = frozenset({"clear-recyclebin"})
#: PowerShell commands that run text as code.
_PS_RUNS_TEXT = frozenset({"iex", "invoke-expression"})
#: PowerShell commands that run a script block, read when it is written as ``{…}``.
_PS_RUNS_BLOCK = frozenset({"invoke-command", "icm", "start-job", "sajb", "start-threadjob"})
_PS_START = frozenset({"start-process", "saps", "start"})
_PS_FOREACH = frozenset({"foreach-object", "%", "foreach"})
#: .NET calls that delete, and ways to run text PowerShell builds at run time.
_PS_DOTNET_DELETES = re.compile(
    r"(?i)::\s*['\"]?delete|\.\s*['\"]?delete\w*['\"]?\s*\("
    r"|\bdelete(?:file|folder|directory)\b"
)
_PS_RUNS_BUILT_TEXT = re.compile(
    r"(?i)\.invoke\s*\(|\binvoke(?:command|script)\b|\[scriptblock\]::create|\bnewscriptblock\b"
    r"|(?:\.|::)\s*\$\w+\s*\("
    # A method named by a string or an expression: ``."Del$()ete"(``, ``.('De'+'lete')(``.
    r"|(?:\.|::)\s*(?:\"[^\"]*\"|'[^']*'|\([^()]*\))\s*\("
    # A function made from text: ``New-Item function:f -Value '…'``, ``${function:f} = '…'``,
    # and an alias: ``Set-Item alias:x Remove-Item``.
    r"|\bfunction:|\balias:"
    # A member named by a string at run time: ``[IO.Directory].InvokeMember('Delete', …)``.
    r"|\.\s*invokemember\b"
    # ``Start-Process`` by its .NET name: its arguments are values made at run time.
    # A ``Process`` made with ``::new()`` or ``New-Object`` is started with ``.Start()``.
    r"|\bprocess\s*\]\s*::\s*(?:start|new)\b|\bprocessstartinfo\b"
    # Tokens, not call shapes: a script block from text by any name
    # (``[System.Management.Automation.ScriptBlock]``, ``[type]'scriptblock'``),
    # any ``.…Invoke…(`` (``BeginInvoke``, ``InvokeAsync``, ``InvokeReturnAsIs``),
    # a runspace given text, and the provider API that makes functions. (The
    # member name is looked ahead once, then taken whole: linear in the line.)
    r"|\bscriptblock\b|\.\s*(?=\w*invoke)\w++\s*\(|\baddscript\b|\bcreatepipeline\b"
    r"|\binvokeprovider\b"
    # ``Diagnostics.Process`` however it is reached (a variable, ``[type]'…'``,
    # ``[Type]::GetType``, assembly-qualified, a hashtable cast), but for the
    # calls that only list processes; an instance made by ``Activator``; a
    # type named at run time.
    r"|\bdiagnostics\.process\b"
    r"(?!\s*\]\s*::\s*(?:getcurrentprocess|getprocesses\w*|getprocessbyid)\b)"
    r"|\bprocess\s*,\s*system\.diagnostics\b|\bactivator\b"
    r"|\[\s*(?:system\.)?type\s*\]\s*(?:::\s*gettype\b|[$(])"
    r"|\bnew-object\s+(?:-\w+[:\s]\s*)?[$(@]"
    # COM launchers: ``WScript.Shell`` ``Run``/``Exec``, ``Shell.Application``
    # ``ShellExecute``.
    r"|\bwscript\.|\bshell\.application\b|\bshellexecute\b|\bcreateobject\b"
    # A static call on a type made at run time (``(…).GetType()::Start(``,
    # ``$t::Create(``, ``(… -as [type])::Start(``): any ``::`` call on
    # something but a ``[Type]`` literal. Names resolved against a namespace
    # the line sets (``using namespace``), a drive the line makes, and COM
    # routes that reach a class without ``New-Object``.
    r"|[^\]\s]\s*::\s*\w+\s*\(|\busing\s+namespace\b|\bpsdriveinfo\b"
    r"|\bbindtomoniker\b|\bgetactiveobject\b|\bexecuteshellcommand\b"
)
#: PowerShell commands that make a new name for a command.
#: ``New-PSDrive`` too: a drive on the Function or Alias provider makes
#: commands under a name of its own (``q:\x``).
_PS_ALIASES = frozenset({"set-alias", "new-alias", "sal", "nal", "new-psdrive", "ndr", "mount"})
#: PowerShell commands that make or set a provider item: with a ``function:``
#: or ``alias:`` path, a command made from text.
_PS_ITEM_SETTERS = frozenset({"new-item", "ni", "set-item", "si"})
#: Commands whose path, made at run time, may be ``function:`` or ``alias:``
#: too: what they write there is a command (``Set-Content``), or a later
#: relative ``New-Item`` lands there (``Set-Location``).
_PS_PATH_TAKERS = frozenset(
    {"set-content", "add-content", "sc", "ac", "set-location", "sl", "cd", "chdir",
     "push-location", "pushd"}
)  # fmt: skip
#: ``New-Object``, whose type or COM class named at run time may start a process.
_PS_NEW_OBJECT = frozenset({"new-object"})
#: Their parameters that name the item, and those of theirs that take no value.
_PS_ITEM_PATH_PARAMETERS = ("path", "literalpath", "pspath", "lp")
_PS_ITEM_SWITCHES = ("force", "passthru", "whatif", "confirm", "verbose", "debug")
#: ``Add-Type`` compiles code from text or loads it from a file; only
#: ``-AssemblyName`` loads an installed assembly by name.
_PS_ADD_TYPE = frozenset({"add-type"})
#: A splatted variable or hashtable among a command's words (``cmd @a``,
#: ``cmd @{…}``, where ``@`` is a word before the ``{``): its values become the words.
_PS_SPLAT = re.compile(r"@(?:[\w{?:]|$)")
#: Start-Process parameters, and those of them that take a value.
_PS_START_VALUE_PARAMETERS = (
    "verb", "workingdirectory", "windowstyle", "redirectstandardinput",
    "redirectstandardoutput", "redirectstandarderror", "credential", "environment",
)  # fmt: skip

#: ``powershell.exe`` parameters that take no value. A name that may be one of
#: these or one that takes a value is read as this: the word after it is then
#: read as code too, which reads more, not less.
_PWSH_FLAGS = (
    "noprofile", "nologo", "noninteractive", "noexit", "sta", "mta", "interactive", "login",
    "nop", "noprofileloadtime", "help",
)  # fmt: skip
#: What PowerShell reads as a plain quote or dash (curly quotes, en and em
#: dashes), and characters it ignores before a name (a byte-order mark).
_PS_SPELLING = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"',
     "\u201d": '"', "\u201e": '"', "\u2013": "-", "\u2014": "-", "\u2015": "-",
     "\ufeff": None, "\u200b": None}
)  # fmt: skip
#: ``powershell.exe`` parameters that take the next word as their value.
_PWSH_VALUE_PARAMETERS = (
    "executionpolicy", "ep", "ex", "windowstyle", "version", "psconsolefile", "inputformat",
    "outputformat", "configurationname", "workingdirectory", "wd", "settingsfile",
    "custompipename", "encodedarguments", "configurationfile", "if", "of", "inp", "in",
)  # fmt: skip


@dataclass
class _Word:
    text: str
    start: int
    end: int


@dataclass
class _Statement:
    words: list[_Word] = field(default_factory=list)
    end: int = 0
    #: Its standard input is a pipe or a ``<`` redirect.
    fed: bool = False
    #: The separator that ended it (PowerShell: ``(`` and ``{`` start code).
    closer: str = ""
    #: The files its redirects name.
    targets: list[str] = field(default_factory=list)


@dataclass
class _Reading:
    rule: str | None = None
    #: Each text read here, for the POSIX patterns.
    texts: list[str] = field(default_factory=list)
    #: How many more characters may be read: payloads read inside payloads
    #: stay linear in the line, and a line that needs more cannot be read.
    budget: int = 0

    def ask(self, rule: str) -> None:
        if self.rule is None:
            self.rule = rule

    def spend(self, text: str) -> bool:
        """Take *text*'s length from :attr:`budget`; ``False`` (and ask) when it runs out."""
        self.budget -= len(text)
        if self.budget < 0:
            self.ask(CANNOT_READ)
            return False
        return True


def invokes_windows_shell(text: str) -> bool:
    """Whether *text* names ``cmd``, ``powershell`` or ``pwsh``, however it is spelled."""
    spread = text.translate(_BRACES)
    return bool(
        _INVOKES.search(_SPELLING.sub("", spread))
        or _INVOKES.search(_SPELLING_AND_ESCAPES.sub("", spread))
    )


def names_windows_shell(word: str) -> bool:
    """Whether the program word *word* is ``cmd``, ``powershell`` or ``pwsh``.

    *word* as the POSIX shell passes it. Its directory, an ``@`` or ``(``
    before it and ``.exe`` after it are taken off:
    ``/mnt/c/Windows/System32/cmd.exe`` is ``cmd``, ``cmd.log`` is not.
    """
    name = re.split(r"[\\/]", word.lstrip("@("))[-1].lower()
    return bool(_WINDOWS_SHELL_WORD.fullmatch(name))


def applies(command: str, *, windows: bool | None = None) -> bool:
    """Whether :func:`windows_rule` reads *command* at all."""
    host = HOST_IS_WINDOWS if windows is None else windows
    return host or invokes_windows_shell(command)


def windows_rule(
    command: str,
    *,
    pattern_rule: Callable[[str], str | None],
    windows: bool | None = None,
    invocations: Sequence[tuple[Sequence[str], bool]] = (),
) -> str | None:
    """Why Auto asks about *command* as ``cmd.exe`` and PowerShell run it, or ``None``.

    Claim: on a Windows host the whole line is read as ``cmd.exe`` reads it
    (:func:`_read_cmd`): carets taken out outside quotes, split at ``&``,
    ``&&``, ``||``, ``|`` and newlines, each command's program found after
    ``@``, ``(``, ``if``, ``for … do``, ``else``, ``call`` and ``start``. On
    any host *invocations* are read too (on another host, only they are):
    the words the POSIX reading found a ``cmd``/``powershell``/``pwsh``
    starting with (as the POSIX shell passes them, its quotes and escapes
    taken out), each with whether a pipe or ``<`` feeds it, joined into the
    command line Windows hands the program (:func:`subprocess.list2cmdline`)
    and, in case it quotes otherwise, with blanks alone. Every text read
    (each payload, the line without its carets) is also searched with
    *pattern_rule*, the POSIX patterns. A line where ``cmd.exe`` expands or
    escapes something is searched whole, without the POSIX reading's
    ``/tmp`` cleanup exemption.
    """
    host = HOST_IS_WINDOWS if windows is None else windows
    if not host and not invocations:
        return None
    reading = _Reading(budget=_BUDGET_PER_CHAR * len(command) + _BUDGET_BASE)
    if host:
        normalised = _read_cmd(command, 0, reading)
        if normalised != command or _CMD_REWRITES.search(command):
            reading.texts.append(command)
            reading.texts.append(normalised)
    # On a Windows host too: WSL's ``bash -c "cmd.exe /c …"`` runs that cmd.exe.
    if len(invocations) > _MAX_INVOCATIONS:
        reading.ask(CANNOT_READ)
    for words, fed in invocations[:_MAX_INVOCATIONS]:
        if reading.rule is not None:
            break
        for line in dict.fromkeys((subprocess.list2cmdline(words), " ".join(words))):
            _read_cmd(line, 0, reading, fed=fed)
    if reading.rule is not None:
        return reading.rule
    texts = [text for text in reading.texts if text.strip()]
    return pattern_rule(";\n".join(texts)) if texts else None


#: What may make an expanded ``%NAME%`` value a command of its own, or a new
#: reference: a value holding one of these is not plain text.
ENV_VALUE_SPECIALS = re.compile(r"[&|<>^()%!\"\r\n]")
#: The same, on a line with no ``(``/``)`` of its own and no ``:`` modifier
#: (:func:`env_value_specials`).
_ENV_VALUE_SPECIALS_OUTSIDE_BLOCKS = re.compile(r"[&|<>^%!\"\r\n]")
#: A ``%NAME:…%`` / ``!NAME:…!`` substring or replacement, or what may be one.
#: Matched as its start only (a ``%``/``!``, then a ``:`` before the next
#: mark), which may find more and never backtracks: linear in the line.
_REFERENCE_MODIFIER = re.compile(r"[%!][^%!:\r\n]*:")


def env_value_specials(command: str) -> re.Pattern[str]:
    """What makes a value the call's env sets not plain text on *command*.

    Claim: ``(`` and ``)`` act only on a line that opens a block. A line with
    neither of its own and no substring or replacement (``%X:~1%``,
    ``%X:a=b%``) gets a ``%NAME%`` value put in whole before cmd.exe parses
    it, so the expanded line that is classified holds every bracket cmd.exe
    sees; a ``!NAME!`` value is not parsed at all. A ``:`` modifier may turn
    the value's text into brackets (``%X:_=)%``), so there they count.
    ``C:\\Program Files (x86)`` in ``PATH`` is then plain on ``echo %PATH%``.
    """
    if "(" in command or ")" in command or _REFERENCE_MODIFIER.search(command):
        return ENV_VALUE_SPECIALS
    return _ENV_VALUE_SPECIALS_OUTSIDE_BLOCKS


def expand_cmd_variables(
    command: str, env: Mapping[str, str], *, limit: int | None = None
) -> str | None:
    """*command* with each ``%NAME%`` / ``!NAME!`` that *env* sets replaced by its value.

    ``cmd.exe`` expands ``%NAME%`` before it splits the line, so a value
    holding ``&`` starts a command the text does not show. *env* is what the
    tool call itself sets (names compared without case, as Windows does);
    the gateway's own environment is the owner's. A name may hold blanks
    (``%A B%``), and a substring or replacement after it (``%X:~0,4%``,
    ``%X:a=b%``) is taken off and the whole value put in: what is cut or
    replaced is not worked out here. Read left to right as ``cmd.exe`` does: a
    ``%`` that starts no name *env* sets stays, and the scan goes on after it.
    ``None`` when nothing is replaced. *limit*: once the result is longer
    than that, it is returned there, longer than *limit*, and no more is built.
    """
    if not env:
        return None
    values = {str(name).upper(): str(value) for name, value in env.items()}
    changed = False
    text = command
    for mark in "%!":
        pieces: list[str] = []
        size = start = i = 0
        while True:
            i = text.find(mark, i)
            close = text.find(mark, i + 1) if i >= 0 else -1
            if close < 0:
                break
            value = values.get(text[i + 1 : close].split(":", 1)[0].upper())
            if value is None or "\n" in text[i:close]:
                i += 1
                continue
            pieces += (text[start:i], value)
            size += i - start + len(value)
            start = i = close + 1
            changed = True
            if limit is not None and size > limit:
                return "".join(pieces)
        pieces.append(text[start:])
        text = "".join(pieces)
        if limit is not None and len(text) > limit:
            return text[: limit + 1]
    return text if changed else None


# --- cmd.exe ----------------------------------------------------------------


class _CmdLexer:
    """One ``cmd.exe`` line: the text with its carets taken out, split into statements.

    Claim: every carriage return is taken out first, as ``cmd.exe`` does.
    Outside double quotes a caret escapes the next character (taken out, the
    character kept as text; a caret before a newline joins the lines) and
    ``&``, ``&&``, ``||``, ``|`` and a newline end a statement. Inside quotes
    nothing is special. Words are split at blanks and at ``,``, ``;`` and
    ``=``; ``(`` and ``)`` are words of their own (``)do(``, ``a==a(rd``); a
    redirect (``>x``, ``2>&1``, ``<in``) and its target are not words, the
    target is kept in :attr:`_Statement.targets`.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.out: list[str] = []
        self.statements: list[_Statement] = []
        self._current = _Statement()
        self._word_start = -1
        self._skip_target = False

    def read(self) -> str:
        text, n, i = self.text, len(self.text), 0
        quote = ""
        while i < n:
            ch = text[i]
            if ch == "\r":
                i += 1
                continue
            if quote:
                self._char(ch)
                quote = "" if ch == quote else quote
                i += 1
                continue
            if ch == "^":
                following = text[i + 1 : i + 3]
                if following.startswith("\n"):
                    i += 2
                elif following == "\r\n":
                    i += 3
                elif following:
                    self._char(following[0])
                    i += 2
                else:
                    i += 1
                continue
            if ch == '"':
                self._char(ch)
                quote = ch
                i += 1
            elif ch in "()":
                self._end_word()
                self._char(ch)
                self._end_word()
                i += 1
            elif ch in "&|\n":
                separator = ch * 2 if ch in "&|" and text[i + 1 : i + 2] == ch else ch
                self._end_statement(separator)
                i += len(separator)
            elif ch in "<>":
                i = self._redirect(i)
            elif ch in _CMD_DELIMITERS:
                self._end_word()
                self.out.append(ch)
                i += 1
            else:
                self._char(ch)
                i += 1
        self._end_statement("")
        return "".join(self.out)

    def _char(self, ch: str) -> None:
        if self._word_start < 0:
            self._word_start = len(self.out)
        self.out.append(ch)

    def _end_word(self) -> None:
        if self._word_start < 0:
            return
        start, self._word_start = self._word_start, -1
        word = "".join(self.out[start:])
        if self._skip_target:
            self._skip_target = False
            self._current.targets.append(word)
            return
        self._current.words.append(_Word(word, start, len(self.out)))

    def _end_statement(self, separator: str) -> None:
        self._end_word()
        self._current.end = len(self.out)
        self._current.closer = separator
        self.statements.append(self._current)
        self._current = _Statement(fed=separator == "|")
        self._skip_target = False
        self.out.extend(separator)

    def _redirect(self, i: int) -> int:
        text, n = self.text, len(self.text)
        start = self._word_start
        self._end_word()
        words = self._current.words
        if start >= 0 and words and words[-1].start == start and words[-1].text.isdigit():
            words.pop()  # the descriptor of ``2>``
        j = i
        while j < n and text[j] in "<>":
            j += 1
        if "<" in text[i:j]:
            self._current.fed = True
        if j < n and text[j] == "&":
            j += 1
            while j < n and text[j].isdigit():
                j += 1
        else:
            self._skip_target = True
        self.out.extend(text[i:j])
        return j


def _unquoted(text: str) -> str:
    return text.replace('"', "").replace("'", "").replace("`", "")


def _names(text: str) -> tuple[set[str], str]:
    """The program names *text* may be as ``cmd.exe`` reads it, and what is glued after the name.

    Both the text up to the first character that ends a builtin's name
    (``rd/s/q`` is ``rd``, ``cmd.exe`` is ``cmd``) and the last path component
    (``C:\\Windows\\System32\\cmd.exe`` is ``cmd``) count, lower case.
    """
    bare = _unquoted(text).lstrip("@($({").rstrip(")}")
    lowered = bare.lower()
    end = _NAME_END.search(lowered)
    head = lowered[: end.start()] if end else lowered
    base = re.split(r"[\\/]", lowered)[-1]
    base_end = _NAME_END.search(base)
    names = {head, base, base[: base_end.start()] if base_end else base}
    names.discard("")
    glued = lowered[len(head) :] if head and lowered[len(head) :].startswith("/") else ""
    return names, glued


def _switches(words: list[str]) -> set[str]:
    """The switches among *words*, lower case, with any ``:value``: ``/s/q`` is ``s`` and ``q``."""
    found: set[str] = set()
    for word in words:
        text = _unquoted(word).lower().strip("()")
        if not text.startswith(("/", "-")):
            continue
        for part in re.split(r"[/]", text.lstrip("-")) if text.startswith("/") else [text[1:]]:
            if part:
                found.add(part)
                found.add(part.split(":", 1)[0])
    return found


def _shell_of(names: set[str]) -> str | None:
    if "cmd" in names:
        return "cmd"
    for name in names:
        if _PWSH_NAME.fullmatch(name):
            return "powershell"
    return None


_KEYWORDS = frozenset({"do", "else"})
#: ``cmd`` written with a switch glued to it (``cmd/c``, ``"cmd.exe"/k``).
_GLUED_CMD = re.compile(r'[@("]*(?:[^\s/]*\\)?cmd(?:\.exe)?"?(?=/)')
#: ``/s`` glued to another word (``x/s``), which ``rd`` may take as the switch.
_GLUED_S = re.compile(r"(?i)/s\b")


def _read_cmd(text: str, depth: int, reading: _Reading, *, fed: bool = False) -> str:
    """Read one ``cmd.exe`` line (:class:`_CmdLexer`); return it with its carets taken out.

    Each command in it is checked (:func:`_check_cmd_command`). *fed*: a
    pipe or ``<`` feeds the line's first command.
    """
    if reading.rule is not None:
        return text  # the line already asks; reading on cannot change why
    if depth > _MAX_DEPTH:
        reading.ask(CANNOT_READ)
        return text
    if not reading.spend(text):
        return text
    lexer = _CmdLexer(text)
    normalised = lexer.read()
    lexer.statements[0].fed |= fed
    for statement in lexer.statements:
        words = statement.words
        if not words or reading.rule is not None:
            continue
        # A command starts the statement, after ``do`` or ``else``, and after ``(``.
        starts = [0]
        for index in range(1, len(words)):
            before = words[index - 1].text.lower()
            if before == "(" or before in _KEYWORDS:
                starts.append(index)
        starts.append(len(words))
        for first, last in zip(starts, starts[1:], strict=False):
            if reading.rule is not None:
                break
            _check_cmd_command(words[first:last], statement, normalised, depth, reading)
    return normalised


#: ``if`` tests that take one operand (``exist X``), and comparison operators.
_IF_ONE_OPERAND = frozenset({"exist", "defined", "errorlevel", "cmdextversion"})
_IF_OPERATORS = frozenset({"equ", "neq", "lss", "leq", "gtr", "geq"})


def _if_body(words: list[_Word]) -> int:
    """Where the command of ``if [/i] [not] TEST CMD`` starts (``==`` is a delimiter, gone)."""
    index = 1
    for flag in ("/i", "not"):
        if index < len(words) and words[index].text.lower() == flag:
            index += 1
    if index < len(words) and words[index].text.lower() in _IF_ONE_OPERAND:
        return index + 2
    if index + 1 < len(words) and words[index + 1].text.lower() in _IF_OPERATORS:
        return index + 3
    return index + 2


def _skip_keyword(words: list[_Word]) -> list[_Word]:
    while words and words[0].text.lower().strip("()") in _KEYWORDS | {"", "@"}:
        words = words[1:]
    return words


def _check_cmd_command(
    words: list[_Word],
    statement: _Statement,
    text: str,
    depth: int,
    reading: _Reading,
    hops: int = 0,
) -> None:
    """Check one command of a ``cmd.exe`` line, *words* starting at its program.

    *hops*: how many ``if``, ``call`` and ``start`` led here; past
    :data:`_MAX_HOPS` the line cannot be read.
    """
    words = _skip_keyword(words)
    if not words:
        return
    if hops > _MAX_HOPS:
        reading.ask(CANNOT_READ)
        return
    program = words[0].text
    if program.startswith(("'", "`")):
        # A ``for /f`` set in ``'…'`` (or backquotes): a line ``cmd /c`` runs.
        inner = text[words[0].start + 1 : words[-1].end].rstrip("'`")
        _read_cmd_text(inner, depth, reading)
        return
    names, glued = _names(program)
    args = [glued, *(word.text for word in words[1:])] if glued else [w.text for w in words[1:]]
    bare = _unquoted(program).lower().lstrip("@(")
    end = _NAME_END.search(bare)
    keyword = bare[: end.start()] if end else bare
    if keyword == "if":
        # The test is read as ``cmd.exe`` reads it; the words either side of
        # where its command starts are checked too when they name a program
        # that matters, in case it was not.
        body = _if_body(words)
        _check_cmd_command(words[body:], statement, text, depth, reading, hops + 1)
        for index in (body - 1, body + 1):
            if 1 <= index < len(words) and _matters(_names(words[index].text)[0]):
                _check_by_name(words[index:], statement, text, depth, reading)
        return
    if _CMD_VARIABLE.search(program) and not (program.startswith('"') and " " in program):
        # The program is a variable's value. (A quoted name with a blank in it
        # is one name, as ``cmd /c "…"`` may keep it: a value cannot split it.)
        reading.ask(CANNOT_READ)
        return
    if keyword == "for":
        return  # its set and ``do`` body are commands of their own (:func:`_read_cmd`)
    if keyword == "call":
        # ``call`` expands the line a second time, with what the first run set.
        rest = text[words[0].end : statement.end]
        if "%" in rest or _CMD_VARIABLE.search(rest):
            reading.ask(CANNOT_READ)
            return
        _check_cmd_command(words[1:], statement, text, depth, reading, hops + 1)
        return
    if keyword == "start":
        options = [_Word(glued, words[0].end, words[0].end), *words[1:]] if glued else words[1:]
        started = _skip_start_options(options)
        if started and _REREAD_VARIABLE.search(text[started[0].start : statement.end]):
            reading.ask(CANNOT_READ)  # the new window's ``cmd.exe`` expands it again
            return
        _check_cmd_command(started, statement, text, depth, reading, hops + 1)
        return
    _check_by_name(words, statement, text, depth, reading, names=names, args=args)


def _skip_start_options(words: list[_Word]) -> list[_Word]:
    """``start``'s title (its first quoted word, before or among the options) and options.

    A quoted word after the title is the program (``start "" "C:\\x\\app.exe"``).
    """
    index = 0
    titled = False
    while index < len(words):
        option = words[index].text.lower()
        if option.startswith('"') and not titled:
            index += 1  # the window title
            titled = True
        elif option.startswith("/"):
            index += 1
            if option in ("/d", "/node", "/affinity", "/machine") and index < len(words):
                index += 1
        else:
            break
    return words[index:]


#: Every program name a rule here names (:func:`_matters`).
_RULED_NAMES = frozenset(
    {"rd", "rmdir", "del", "erase", "format", "diskpart", "sdelete", "sdelete64", "cipher",
     "robocopy", "icacls", "takeown", "cacls", "xcacls", "vssadmin", "wbadmin", "wmic",
     "forfiles", "mshta", "wsl", "start", "call", "echo", "set-alias", "new-alias", "sal", "nal"}
) | _PS_REMOVE | _PS_CLEAR | _PS_DISK | _PS_RECYCLE | _PS_RUNS_TEXT  # fmt: skip


def _matters(names: set[str]) -> bool:
    """Whether a program by one of *names* has a rule here, or is a shell."""
    return bool(names & _RULED_NAMES) or _shell_of(names) is not None


def _check_by_name(
    words: list[_Word],
    statement: _Statement,
    text: str,
    depth: int,
    reading: _Reading,
    *,
    names: set[str] | None = None,
    args: list[str] | None = None,
) -> None:
    """The rules for the program *words* start with, in a ``cmd.exe`` line."""
    if not words:
        return
    if names is None or args is None:
        names, glued = _names(words[0].text)
        args = [glued, *(word.text for word in words[1:])] if glued else [w.text for w in words[1:]]
    shell = _shell_of(names)
    if shell == "cmd":
        _read_cmd_payload(words, statement, text, depth, reading)
        return
    if shell == "powershell":
        _read_pwsh_invocation(words, statement, text, depth, reading, cmd_line=True)
        return
    if args and all(_unquoted(arg) == "/?" for arg in args if arg):
        return  # help text only
    if "echo" in names and any(
        target.lower().endswith(_SCRIPT_SUFFIXES) for target in statement.targets
    ):
        # ``echo … > x.cmd``: the text written is a script; read it as one.
        written = text[words[0].end : statement.end]
        _read_cmd(written, depth + 1, reading)
        _read_pwsh(written, depth + 1, reading)
    switches = _switches(args)
    expands = any(_CMD_VARIABLE.search(arg) for arg in args)
    if names & {"rd", "rmdir"}:
        if "s" in switches or any(_GLUED_S.search(arg) for arg in args):
            reading.ask(RULE_TREE)
        elif expands:
            reading.ask(CANNOT_READ)  # a variable may hold ``/s``
    elif names & {"del", "erase"}:
        reading.ask(RULE_DELETE)
    else:
        _check_native(names, args, switches, expands, reading, depth)
        if names & (_PS_REMOVE - {"rd", "rmdir", "del", "erase", "rm"}):
            reading.ask(RULE_PS_REMOVE)
        _check_cmdlet_names(names, reading)
    if not names & _TEXT_FILTERS:
        _read_shells_in_arguments(words, statement, text, depth, reading)


def _check_native(
    names: set[str],
    args: list[str],
    switches: set[str],
    expands: bool,
    reading: _Reading,
    depth: int = 0,
) -> None:
    """Windows programs that cannot be undone, the same from ``cmd.exe`` and PowerShell."""
    lowered = [_unquoted(arg).lower() for arg in args]
    if "forfiles" in names:
        # ``forfiles /c "cmd /c …"`` runs its command with ``0xHH`` decoded.
        # ``-c`` is read as ``/c``: Windows programs often take either.
        for index, arg in enumerate(lowered[:-1]):
            if arg in ("/c", "-c"):
                command = _unquoted(args[index + 1])
                decoded = re.sub(r"0x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), command)
                if _REREAD_VARIABLE.search(decoded):
                    reading.ask(CANNOT_READ)
                _read_cmd(decoded, depth + 1, reading)
    elif "mshta" in names:
        target = next((arg for arg in lowered if arg), None)
        if target is not None and not _PLAIN_HTA.fullmatch(target):
            # Anything but an ``.hta`` file or a web page: inline VBScript or
            # JScript (``vbscript:``, ``javascript:``, ``about:<script>``).
            reading.ask(CANNOT_READ)
    elif "wsl" in names:
        if any(arg.startswith("--unregister") for arg in lowered):
            reading.ask(RULE_WSL)
    elif names & {"format", "diskpart", "sdelete", "sdelete64"}:
        reading.ask(RULE_DISK)
    elif "cipher" in names:
        if "w" in switches:
            reading.ask(RULE_DISK)
        elif expands:
            reading.ask(CANNOT_READ)
    elif "robocopy" in names:
        if switches & {"mir", "purge"}:
            reading.ask(RULE_MIRROR)
        elif expands or "job" in switches:  # ``/job:x``: switches from a file
            reading.ask(CANNOT_READ)
    elif "icacls" in names:
        changes = {"reset", "grant", "deny", "remove", "inheritance", "setowner",
                   "setintegritylevel", "restore", "substitute"}  # fmt: skip
        if "t" in switches and switches & changes:
            reading.ask(RULE_ACL)
        elif expands:
            reading.ask(CANNOT_READ)
    elif names & {"takeown", "cacls", "xcacls"}:
        if switches & {"r", "t"}:
            reading.ask(RULE_ACL)
        elif expands:
            reading.ask(CANNOT_READ)
    elif names & {"vssadmin", "wbadmin"}:
        if "delete" in lowered:
            reading.ask(RULE_BACKUPS)
    elif "wmic" in names and "shadowcopy" in lowered and "delete" in lowered:
        reading.ask(RULE_BACKUPS)


def _check_cmdlet_names(names: set[str], reading: _Reading) -> None:
    """PowerShell cmdlets that cannot be undone, whichever shell's line names them."""
    if names & _PS_CLEAR:
        reading.ask(RULE_PS_CLEAR)
    elif names & _PS_DISK:
        reading.ask(RULE_DISK)
    elif names & _PS_RECYCLE:
        reading.ask(RULE_RECYCLE_BIN)


def _read_shells_in_arguments(
    words: list[_Word], statement: _Statement, text: str, depth: int, reading: _Reading
) -> None:
    """A shell named among another program's words, or a quoted line that starts with one.

    ``runas /user:x "cmd /c …"``, ``schtasks … /tr "powershell -c …"``,
    ``wsl … cmd.exe /c …``: the program may run it, so it is read.
    """
    for index in range(1, len(words)):
        word = words[index]
        if _shell_of(_names(word.text)[0]) is not None:
            _check_by_name(words[index:], statement, text, depth, reading)
            return
        inner = _unquoted(word.text).strip()
        if " " in inner and _shell_of(_names(inner.split()[0])[0]) is not None:
            _read_cmd(inner, depth + 1, reading)


def _read_cmd_payload(
    words: list[_Word], statement: _Statement, text: str, depth: int, reading: _Reading
) -> None:
    """``cmd /c TEXT`` (``/k``, ``/r``): read TEXT as a ``cmd.exe`` line.

    Claim: the text after the first ``/c``, ``/k`` or ``/r`` switch (glued or
    not: ``cmd/c``, ``/s/c``) to the end of the statement is the line the new
    ``cmd.exe`` runs. When it starts with a quote ``cmd.exe`` may take out
    that quote and the last one in the text, or keep both; both are read.
    Without such a switch, a ``cmd.exe`` fed by a pipe or ``<`` runs that
    input, which the line does not show.
    """
    for position, word in enumerate(words):
        lowered = word.text.lower()
        if position == 0:
            # ``cmd/c …``: a switch glued to the name.
            name = _GLUED_CMD.match(lowered)
            offset = name.end() if name else len(lowered)
        elif "/" in lowered:
            # ``cmd /c``, ``cmd "/c …"``, and ``cmd x/c``: ``cmd.exe`` looks
            # for its switch past other text.
            offset = 0
        else:
            continue
        while True:
            slash = lowered.find("/", offset)
            if slash < 0:
                break
            letter = lowered[slash + 1 : slash + 2]
            if letter in ("c", "k", "r"):
                payload = text[word.start + slash + 2 : statement.end]
                _read_cmd_text(payload, depth, reading)
                if letter == "k" and statement.fed:
                    reading.ask(CANNOT_READ)  # after it, ``cmd /k`` reads that input
                return
            offset = slash + 1
    if statement.fed:
        reading.ask(CANNOT_READ)


def _read_cmd_text(payload: str, depth: int, reading: _Reading) -> None:
    """A line a second ``cmd.exe`` reads; a ``%NAME%`` in it cannot be read."""
    payload = payload.lstrip(" \t")
    if _REREAD_VARIABLE.search(payload):
        reading.ask(CANNOT_READ)
    variants = [payload]
    for quote in "\"'":
        if payload.startswith(quote):
            # ``cmd.exe`` takes out the first quote and the last; a POSIX
            # shell its own single quotes.
            last = payload.rfind(quote)
            variants.append(payload[1:last] + payload[last + 1 :] if last > 0 else payload[1:])
    for variant in variants:
        reading.texts.append(_read_cmd(variant, depth + 1, reading))


# --- PowerShell ---------------------------------------------------------------


def _parameter(word: str) -> str | None:
    """A ``powershell.exe`` parameter's name, lower case, without ``-``, ``/`` or ``:value``."""
    text = _unquoted(word.translate(_PS_SPELLING))
    if not text.startswith(("-", "/")) or len(text) < 2:
        return None
    return text.lstrip("-/").split(":", 1)[0].lower()


def _read_pwsh_invocation(
    words: list[_Word],
    statement: _Statement,
    text: str,
    depth: int,
    reading: _Reading,
    *,
    cmd_line: bool,
) -> None:
    """``powershell``/``pwsh`` and its parameters: read the code it runs.

    Claim: ``-Command`` (any prefix of it, ``-c``) or the first word that is
    not a parameter starts the code, which runs to the end of the statement;
    ``-EncodedCommand`` (``-enc``, ``-e``, ``-ec``) is followed by base64 of
    UTF-16LE code, which is decoded and read; anything it cannot decode
    cannot be read. ``-File`` runs a script file, not read here. A value may
    be glued on with ``:`` (``-Command:TEXT``). Code read from standard input
    (``-Command -``, ``-File -``, a code word ``-``) cannot be read, nor can
    any invocation a pipe or ``<`` feeds, whatever its parameters say.
    """
    if statement.fed:
        reading.ask(CANNOT_READ)
    index = 1
    while index < len(words):
        word = words[index]
        name = _parameter(word.text)
        if name is None:
            if _unquoted(word.text).strip() == "-":
                reading.ask(CANNOT_READ)  # the code is standard input
                return
            _read_pwsh_text(text[word.start : statement.end], depth, reading, cmd_line)
            return
        index += 1
        if name == "":
            reading.ask(CANNOT_READ)
            return
        colon = word.text.find(":")
        # ``-Command:TEXT``: the value glued on, from just after the colon.
        glued = colon > 0 and bool(word.text[colon + 1 :])
        value: _Word | None = None
        if glued:
            value = _Word(word.text[colon + 1 :], word.start + colon + 1, word.end)
        elif index < len(words):
            value = words[index]
        if "command".startswith(name) or name == "c":
            if value is None or _unquoted(value.text).strip() == "-":
                reading.ask(CANNOT_READ)
                return
            _read_pwsh_text(text[value.start : statement.end], depth, reading, cmd_line)
            return
        if "encodedcommand".startswith(name) or name == "ec":
            decoded = None if value is None else _decode(value.text)
            if decoded is None:
                reading.ask(CANNOT_READ)
                return
            _read_pwsh(decoded, depth + 1, reading)
            return
        if name in ("f", "file") or "file".startswith(name) and len(name) > 1:
            if value is not None and _unquoted(value.text).strip() == "-":
                reading.ask(CANNOT_READ)  # ``-File -``: the script is standard input
            return
        if not glued and (
            not any(flag.startswith(name) for flag in _PWSH_FLAGS)
            or any(parameter.startswith(name) for parameter in _PWSH_VALUE_PARAMETERS)
        ):
            # It may take the next word as its value, or that word may start
            # the code: read it both ways.
            if value is not None:
                _read_pwsh_text(text[value.start : statement.end], depth, reading, cmd_line)
            index += 1


def _decode(word: str) -> str | None:
    """The code ``-EncodedCommand`` hands over, or ``None`` if it is not base64 of UTF-16LE."""
    raw = re.sub(r"\s", "", _unquoted(word))
    try:
        data = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
        return data.decode("utf-16-le")
    except (binascii.Error, ValueError):
        return None


def _read_pwsh_text(code: str, depth: int, reading: _Reading, cmd_line: bool) -> None:
    """Code handed on a command line: the quotes the command line uses are taken out."""
    if cmd_line:
        code = code.replace('\\"', "\x00").replace('"', "").replace("\x00", '"')
    _read_pwsh(code, depth + 1, reading)


class _PwshLexer:
    """One PowerShell script, split into statements of words.

    Claim: outside quotes a backtick escapes the next character (one before a
    newline joins the lines), ``#`` at the start of a word and ``<#…#>`` are
    comments, and ``;``, ``|``, ``&&``, ``||``, newlines, ``(``, ``)``, ``{`` and
    ``}`` end a statement, so a sub-expression or a script block is read as
    statements of its own. ``&`` alone is a word (the call operator). A
    double-quoted string with ``$(`` in it runs code: its text is kept
    (:attr:`subexpressions`) to be read as a script too.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.out: list[str] = []
        self.statements: list[_Statement] = []
        self.subexpressions: list[str] = []
        self._current = _Statement()
        self._word_start = -1
        self._skip_target = False

    def read(self) -> str:
        text, n, i = self.text, len(self.text), 0
        while i < n:
            ch = text[i]
            if ch == "`":
                if text[i + 1 : i + 2] == "\n":
                    i += 2
                elif text[i + 1 : i + 3] == "\r\n":
                    i += 3
                elif i + 1 < n:
                    self._char(text[i + 1])
                    i += 2
                else:
                    i += 1
            elif ch in "'\"":
                i = self._string(i)
            elif ch == "#" and self._word_start < 0:
                ends = [end for end in (text.find("\n", i), text.find("\r", i)) if end >= 0]
                i = min(ends) if ends else n
            elif ch == "@" and text[i + 1 : i + 2] in ("'", '"') and text[i + 2 : i + 3] in "\r\n":
                i = self._here_string(i)
            elif ch == "<" and text[i + 1 : i + 2] == "#":
                close = text.find("#>", i + 2)
                i = n if close < 0 else close + 2
            elif ch in ";|\n\r(){}" or (ch == "&" and text[i + 1 : i + 2] == "&"):
                separator = ch * 2 if ch in "&|" and text[i + 1 : i + 2] == ch else ch
                self._end_statement(separator)
                i += len(separator)
            elif ch == "&":
                self._end_word()
                self._char("&")
                self._end_word()
                i += 1
            elif ch in "<>":
                i = self._redirect(i)
            elif ch.isspace():
                self._end_word()
                self.out.append(ch)
                i += 1
            else:
                self._char(ch)
                i += 1
        self._end_statement("")
        return "".join(self.out)

    def _string(self, i: int) -> int:
        text, n = self.text, len(self.text)
        quote = text[i]
        j = i + 1
        while j < n:
            if quote == '"' and text[j] == "`":
                j += 2
                continue
            if text[j] == quote:
                if text[j + 1 : j + 2] == quote:
                    j += 2
                    continue
                break
            j += 1
        body = text[i + 1 : j]
        if quote == '"' and "$(" in body:
            self.subexpressions.append(body)
        for ch in text[i : j + 1]:
            self._char(ch)
        return j + 1

    def _here_string(self, i: int) -> int:
        """``@'…'@`` / ``@"…"@``: to a line that starts with the quote and ``@``."""
        quote = self.text[i + 1]
        close = self.text.find("\n" + quote + "@", i + 2)
        end = len(self.text) if close < 0 else close + 3
        body = self.text[i + 2 : end]
        if quote == '"' and "$(" in body:
            self.subexpressions.append(body)
        for ch in self.text[i:end]:
            self._char(ch)
        return end

    def _char(self, ch: str) -> None:
        if self._word_start < 0:
            self._word_start = len(self.out)
        self.out.append(ch)

    def _end_word(self) -> None:
        if self._word_start < 0:
            return
        start, self._word_start = self._word_start, -1
        if self._skip_target:
            self._skip_target = False
            return
        self._current.words.append(_Word("".join(self.out[start:]), start, len(self.out)))

    def _end_statement(self, separator: str) -> None:
        self._end_word()
        self._current.end = len(self.out)
        self._current.closer = separator
        self.statements.append(self._current)
        self._current = _Statement(fed=separator == "|")
        self._skip_target = False
        self.out.extend(separator)

    def _redirect(self, i: int) -> int:
        text, n = self.text, len(self.text)
        start = self._word_start
        self._end_word()
        words = self._current.words
        if start >= 0 and words and words[-1].start == start and words[-1].text in "123456*":
            words.pop()
        j = i
        while j < n and text[j] in "<>":
            j += 1
        if j < n and text[j] == "&":
            j += 1
            while j < n and text[j].isdigit():
                j += 1
        else:
            self._skip_target = True
        self.out.extend(text[i:j])
        return j


def _pwsh_name(word: str) -> str:
    """The command *word* names in PowerShell: lower case, without its module or ``.exe``."""
    name = _unquoted(word).lower()
    name = re.split(r"[\\/]", name)[-1]
    return re.sub(r"\.(?:exe|com)$", "", name)


def _read_pwsh(code: str, depth: int, reading: _Reading) -> None:
    """Read a PowerShell script (:class:`_PwshLexer`): each statement's command is checked."""
    if reading.rule is not None:
        return  # the line already asks; reading on cannot change why
    if depth > _MAX_DEPTH:
        reading.ask(CANNOT_READ)
        return
    if not reading.spend(code):
        return
    lexer = _PwshLexer(code.translate(_PS_SPELLING))
    normalised = lexer.read()
    reading.texts.append(normalised)
    if _PS_DOTNET_DELETES.search(normalised):
        reading.ask(INLINE_PROGRAM_DELETES)
    if _PS_RUNS_BUILT_TEXT.search(normalised):
        reading.ask(CANNOT_READ)
    for body in lexer.subexpressions:
        _read_pwsh(body, depth + 1, reading)
    for statement in lexer.statements:
        if reading.rule is not None:
            break
        _check_pwsh_statement(statement, normalised, depth, reading)


def _check_pwsh_statement(statement: _Statement, text: str, depth: int, reading: _Reading) -> None:
    words = statement.words
    # ``$x = Remove-Item …``: the command after the assignment.
    while (
        len(words) > 1
        and words[0].text.startswith("$")
        and re.fullmatch(r"[-+*/%]?=", words[1].text)
    ):
        words = words[2:]
    if words and words[0].text.startswith("$") and "=" in words[0].text:
        # ``$x=Remove-Item …`` written without blanks.
        head = words[0]
        rest = head.text.split("=", 1)[1]
        words = [_Word(rest, head.end - len(rest), head.end), *words[1:]] if rest else words[1:]
    if not words:
        return
    first = words[0].text
    if first in ("&", "."):
        if len(words) == 1:
            if statement.closer == "(":
                reading.ask(CANNOT_READ)  # ``& (…)``: a command built at run time
            return
        target = words[1].text
        if target.startswith("$") or ("$" in target and not target.startswith("'")):
            reading.ask(CANNOT_READ)
            return
        words = words[1:]
    name = _pwsh_name(words[0].text)
    args = [word.text for word in words[1:]]
    if name.startswith("$"):
        return  # an expression, not a command
    if _CMD_VARIABLE.search(name) and "%" in name:
        reading.ask(CANNOT_READ)
        return
    shell = _shell_of({name})
    if (shell is not None or name in _PS_START) and (
        statement.closer == "("
        or any("$" in arg or "@(" in arg or _PS_SPLAT.match(arg) for arg in args)
    ):
        # ``cmd /c $s``, ``powershell -c $s``, ``cmd /c ('r'+'d …')``, ``cmd @a``,
        # ``Start-Process cmd -ArgumentList $a``: words made when it runs.
        reading.ask(CANNOT_READ)
        return
    if shell == "cmd":
        _read_cmd_payload(words, statement, text, depth, reading)
        return
    if shell == "powershell":
        _read_pwsh_invocation(words, statement, text, depth, reading, cmd_line=False)
        return
    if name in _PS_REMOVE:
        reading.ask(RULE_PS_REMOVE)
        return
    if name in _PS_RUNS_TEXT or name in _PS_ALIASES:
        reading.ask(CANNOT_READ)  # text run as code, or a name made for a command
        return
    if (name in _PS_ITEM_SETTERS or name in _PS_PATH_TAKERS) and _item_path_is_unknown(
        args, statement
    ):
        reading.ask(CANNOT_READ)  # ``Set-Item ('fun'+'ction:f') '…'``: maybe a function
        return
    if name in _PS_NEW_OBJECT and _new_object_type_is_unknown(args, statement):
        reading.ask(CANNOT_READ)  # ``New-Object $t``, ``New-Object -Strict -Com ('W'+…)``
        return
    if name in _PS_ADD_TYPE and not _loads_assembly_by_name(args):
        reading.ask(CANNOT_READ)  # C# compiled from text, or code loaded from a file
        return
    lowered = [_unquoted(arg).lower() for arg in args]
    if name in _PS_FOREACH and "delete" in lowered:
        reading.ask(INLINE_PROGRAM_DELETES)  # ``… | % Delete``: each item's Delete()
        return
    if name in _PS_FOREACH and _foreach_member_is_unknown(name, args, statement):
        reading.ask(INLINE_PROGRAM_DELETES)  # ``% Del*``, ``% ('De'+'lete')``: any method
        return
    if name in _PS_RUNS_BLOCK and statement.closer != "{":
        if not any(arg.startswith("-file") for arg in lowered):
            reading.ask(CANNOT_READ)  # a script block from a variable
        return
    if name in _PS_START:
        _read_start_process(args, depth, reading)
        return
    switches = _switches(args)
    expands = any("$" in arg or _CMD_VARIABLE.search(arg) for arg in args)
    _check_native({name}, args, switches, expands, reading, depth)
    _check_cmdlet_names({name}, reading)
    if name not in _TEXT_FILTERS:
        _read_shells_in_arguments(words, statement, text, depth, reading)


def _item_path_is_unknown(args: list[str], statement: _Statement) -> bool:
    """Whether ``New-Item``/``Set-Item`` names its item with something not literal.

    Claim: the item is ``-Path``/``-LiteralPath`` (or a prefix of either) or
    the first word that is not a parameter; any other parameter but a switch
    (:data:`_PS_ITEM_SWITCHES`) takes the next word. A path with ``$``, ``@``
    or ``(`` in it is made when it runs, and may be ``function:`` or
    ``alias:``. So is a path not among the words: the statement ends at an
    ``(…)`` expression before one is found, or a pipe feeds it.
    """
    index = 0
    while index < len(args):
        arg = args[index]
        name = _parameter(arg) if arg.startswith(("-", "\u2013")) else None
        if name is None:
            return _not_literal(arg)  # the positional path
        named = bool(name)
        is_path = named and any(value.startswith(name) for value in _PS_ITEM_PATH_PARAMETERS)
        colon = arg.find(":")
        if colon > 0:
            if is_path:
                return _not_literal(arg[colon + 1 :])
            index += 1
        elif named and any(value.startswith(name) for value in _PS_ITEM_SWITCHES):
            index += 1
        elif is_path:
            return index + 1 >= len(args) or _not_literal(args[index + 1])
        else:
            index += 2
    return statement.closer == "(" or statement.fed


def _new_object_type_is_unknown(args: list[str], statement: _Statement) -> bool:
    """Whether ``New-Object`` names its type or COM class with something not literal.

    Claim: the type is ``-TypeName``/``-ComObject`` (or a prefix of either)
    or the first word that is not a parameter; ``-Strict`` takes no value and
    any other parameter takes the next word. A name with ``$``, ``@`` or
    ``(`` in it is made when it runs. So is one not among the words: the
    statement ends at an ``(…)`` expression before one is found. Any COM
    class asks, literal or not (``-ComObject`` or any prefix of it: ``-c`` is
    already unambiguous for ``New-Object``): too many of them start a process.
    """
    for arg in args:
        name = _parameter(arg) if arg.startswith(("-", "\u2013")) else None
        if name and "comobject".startswith(name):
            return True
    index = 0
    while index < len(args):
        arg = args[index]
        name = _parameter(arg) if arg.startswith(("-", "\u2013")) else None
        if name is None:
            return _not_literal(arg)  # the positional type name
        names_type = bool(name) and ("typename".startswith(name) or "comobject".startswith(name))
        colon = arg.find(":")
        if colon > 0:
            if names_type:
                return _not_literal(arg[colon + 1 :])
            index += 1
        elif name and "strict".startswith(name):
            index += 1
        elif names_type:
            return index + 1 >= len(args) or _not_literal(args[index + 1])
        else:
            index += 2
    return statement.closer == "("


def _not_literal(word: str) -> bool:
    """Whether a PowerShell argument *word* holds a value made when it runs."""
    return bool(re.search(r"[$@(]", word))


def _loads_assembly_by_name(args: list[str]) -> bool:
    """Whether ``Add-Type`` *args* name an installed assembly (``-AssemblyName``, ``-an``)."""
    return any(
        (name := _parameter(arg)) is not None
        and (name == "an" or (len(name) >= 2 and "assemblyname".startswith(name)))
        for arg in args
        if arg.startswith(("-", "\u2013"))
    )


def _foreach_member(args: list[str]) -> str | None:
    """The member ``ForEach-Object`` calls: ``-MemberName X`` or its first positional word."""
    index = 0
    while index < len(args):
        name = _parameter(args[index]) if args[index].startswith(("-", "\u2013")) else None
        if name is None:
            return args[index]
        colon = args[index].find(":")
        if name and "membername".startswith(name):
            if colon > 0:
                return args[index][colon + 1 :]
            return args[index + 1] if index + 1 < len(args) else None
        switch = name in ("confirm", "whatif", "usenewrunspace", "asjob")
        index += 1 if colon > 0 or switch else 2
    return None


def _foreach_member_is_unknown(name: str, args: list[str], statement: _Statement) -> bool:
    """``ForEach-Object`` calling a member this does not know by name.

    A wildcard (``% Del*`` calls ``Delete``), a variable, or an expression in
    ``(…)`` (the statement ends at its ``(``; the ``foreach`` keyword's own
    ``(`` is not one unless a pipe feeds it, where ``foreach`` is the alias).
    """
    member = _foreach_member(args)
    if member is None:
        return statement.closer == "(" and (name != "foreach" or statement.fed)
    return bool(re.search(r"[*?\[$(]", _unquoted(member)))


def _read_start_process(args: list[str], depth: int, reading: _Reading) -> None:
    """``Start-Process FILE -ArgumentList …``: the program and its arguments, read as a line."""
    kept: list[str] = []
    index = 0
    while index < len(args):
        name = _parameter(args[index]) if args[index].startswith("-") else None
        index += 1
        if name is None:
            kept.append(_unquoted(args[index - 1]).replace(",", " "))
        elif any(value.startswith(name) for value in _PS_START_VALUE_PARAMETERS):
            index += 1
    if kept:
        _read_cmd(" ".join(kept), depth + 1, reading)


__all__ = [
    "HOST_IS_WINDOWS",
    "TEXT_FILTERS",
    "applies",
    "expand_cmd_variables",
    "invokes_windows_shell",
    "windows_rule",
]
