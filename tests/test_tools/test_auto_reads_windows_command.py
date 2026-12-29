"""Auto reads ``cmd.exe`` and PowerShell lines, not only bash ones.

On Windows the shell tool runs a line through ``cmd.exe``, which has deletions
of its own (``rd /s``, ``del``), its own escapes (``^``), and expands ``%VAR%``
before it splits the line; PowerShell takes its code as ``-Command`` text or as
base64 (``-EncodedCommand``). Each command below asks in Auto, read as Windows
runs it; each ordinary one keeps its class. The host is a switch
(``permission_modes_windows.HOST_IS_WINDOWS``) so these run on every CI host;
the tests at the end run the real ``cmd.exe`` on Windows only, on files inside
``tmp_path``. Nothing here is run except through the shell tool's own approval
check, which stops before running anything it asks about.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import sys
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.permission_modes import (
    ActionClass,
    PermissionMode,
    Verdict,
    classify_command,
    decide,
    irreversible_rule,
)
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

AUTO = PermissionMode.AUTO
CANNOT_READ = "cannot read what runs"


def _host(monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    """Read lines as on a Windows host (*windows*) or not, whatever this host is."""
    try:
        from agentos import permission_modes_windows
    except ImportError:  # a tree without the Windows reading: nothing to switch
        return
    monkeypatch.setattr(permission_modes_windows, "HOST_IS_WINDOWS", windows)


@pytest.fixture
def windows_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _host(monkeypatch, True)


@pytest.fixture
def posix_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _host(monkeypatch, False)


def _encoded(code: str) -> str:
    """*code* as ``powershell -EncodedCommand`` takes it: base64 of UTF-16LE."""
    return base64.b64encode(code.encode("utf-16-le")).decode("ascii")


REMOVE_TREE = _encoded("Remove-Item -Recurse -Force C:\\proj")
FORCE_PUSH = _encoded("git push --force origin main")
HARMLESS = _encoded("Get-ChildItem")
#: A here-string whose body holds a lone quote, then a deletion after it.
HERE_STRING_THEN_REMOVE = "$a = @'\n'\n'@\nRemove-Item C:/proj"


# ── on a Windows host: every line is a cmd.exe line ─────────────────────────

ASKS_ON_A_WINDOWS_HOST: tuple[str, ...] = (
    # The recursive directory remove, any switch order, case or gluing.
    "rd /s /q C:\\proj",
    "RD /Q /S C:\\proj",
    "rmdir /s C:\\proj",
    "rd C:\\proj /s",
    "rd/s/q C:\\proj",
    "rd /s/q C:\\proj",
    "Rd /S C:\\proj",
    "@rd /s /q C:\\proj",
    # File deletes, with or without their switches and wildcards.
    "del C:\\proj\\a.txt",
    "del /s /q C:\\proj\\*.*",
    "del /f/s/q C:\\proj",
    "DEL /Q /F /S C:\\proj\\*",
    "erase /s C:\\proj\\*",
    "del/q C:\\proj\\a.txt",
    # Carets cmd.exe takes out before it runs the line.
    "r^d /s /q C:\\proj",
    "rd ^/s ^/q C:\\proj",
    "d^e^l /q C:\\proj\\*",
    "g^it push --force",
    # Where a command starts: after operators, in a group, an if, a for body.
    "cd C:\\x && rd /s /q C:\\proj",
    "dir & rd /s /q C:\\proj",
    "dir || rd /s /q C:\\proj",
    "(rd /s /q C:\\proj)",
    "if exist C:\\proj rd /s /q C:\\proj",
    "if exist C:\\proj (rd /s /q C:\\proj)",
    "if not exist C:\\x (echo no) else (rd /s /q C:\\proj)",
    'if /i "%A%"=="y" rd /s /q C:\\proj',
    "for /d %i in (C:\\proj\\*) do rd /s /q %i",
    "for /f %i in ('rd /s /q C:\\proj') do echo %i",
    "call rd /s /q C:\\proj",
    # Disks, free-space wiping, mirror copies, recursive ACL resets, backups.
    "format D: /q",
    "format.com D: /fs:ntfs",
    "diskpart /s wipe.txt",
    "cipher /w:C:\\",
    "sdelete -z C:",
    "robocopy C:\\empty C:\\proj /MIR",
    "robocopy C:\\a C:\\proj /e /purge",
    "icacls C:\\proj /reset /t",
    "icacls C:\\proj /grant:r Everyone:F /T",
    "takeown /f C:\\proj /r",
    "vssadmin delete shadows /all /quiet",
    "wmic shadowcopy delete",
    # cmd /c TEXT, cmd /k TEXT, start cmd /c TEXT.
    "cmd /c rd /s /q C:\\proj",
    'cmd /c "rd /s /q C:\\proj"',
    "cmd /k rd /s /q C:\\proj",
    "cmd/c rd /s /q C:\\proj",
    "cmd /q/c rd /s /q C:\\proj",
    'cmd /s /c "dir & rd /s /q C:\\proj"',
    'cmd /c "x" "& rd /s /q C:\\proj" y',
    "cmd /v:on /c rd /s /q C:\\proj",
    "C:\\Windows\\System32\\cmd.exe /c rd /s /q C:\\proj",
    '"cmd.exe" /c rd /s /q C:\\proj',
    "start cmd /c rd /s /q C:\\proj",
    'start "" /b /wait cmd /c "rd /s /q C:\\proj"',
    "start /min rd /s /q C:\\proj",
    'cmd /c "cmd /c r^^d /s /q C:\\proj"',
    # A shell handed a line among another program's words.
    'runas /user:admin "cmd /c rd /s /q C:\\proj"',
    # PowerShell named on a cmd.exe line.
    "p^owershell -c Remove-Item -Recurse C:\\proj",
    "start powershell -Command Remove-Item -Recurse C:\\proj",
    "start pwsh -Command Clear-Content C:\\proj\\a.txt",
    # start's title among its options, start glued to a switch.
    'start /b "" del /q C:\\proj\\*',
    'start /wait "" rd /s /q C:\\proj',
    'start /d C:\\ /b "" rd /s /q C:\\proj',
    'call start /b "" format D: /q',
    "start/b rd /s /q C:\\proj",
    # Parentheses and keywords glued together.
    "for %i in (x)do rd /s /q C:\\proj",
    "for /l %i in (1,1,1)do del /q C:\\proj\\*",
    "for %i in (x) do(rd /s /q C:\\proj)",
    "if 1==2 (echo a)else rd /s /q C:\\proj",
    "if 1==2 (echo a) else(rd /s /q C:\\proj)",
    "if a==a(rd /s /q C:\\proj)",
    # A for /f command quoted inside its quotes; carriage returns cmd.exe drops.
    "for /f %i in ('\"rd /s /q C:\\proj\"') do @echo %i",
    "r\rd /s /q C:\\proj",
    "d\rel /q C:\\proj\\*",
    # A quoted /c switch; a script written and run on the same line.
    'cmd "/c rd /s /q C:\\proj"',
    "echo rd /s /q C:\\proj > wipe.cmd & wipe.cmd",
    # forfiles decodes 0xHH in its command; mshta runs inline script.
    'forfiles /p C:\\proj /s /c "cmd /c 0x64el @path"',
    'mshta vbscript:Execute("CreateObject(""Scripting.FileSystemObject"").DeleteFolder ""C:\\p"")"',
    "robocopy C:\\e C:\\proj /job:wipe",
    "wsl --unregister Ubuntu",
    # PowerShell cmdlets at a cmd.exe command position (a PowerShell session's input).
    "Remove-Item -Recurse -Force C:\\proj",
    "ri -r C:\\proj",
    "Clear-Content C:\\proj\\a.txt",
    "Format-Volume -DriveLetter D",
    "Clear-RecycleBin -Force",
)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", ASKS_ON_A_WINDOWS_HOST)
def test_a_cmd_line_that_cannot_be_undone_asks_on_windows(command: str) -> None:
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


#: Forms ``cmd.exe`` fills in at run time, where they name the program or a switch.
CANNOT_READ_ON_A_WINDOWS_HOST: tuple[str, ...] = (
    "%COMSPEC% /c rd /s /q C:\\proj",
    "%X% /s /q C:\\proj",
    "!X! /s /q C:\\proj",
    "%~dp0wipe.bat",
    "rd %F% C:\\proj",
    "rd C:\\proj%F%",
    "rd !F! C:\\proj",
    "robocopy C:\\a C:\\proj %MODE%",
    "icacls C:\\proj %ARGS%",
    "call %X%",
    "call echo %X%",
    "set X=rd /s /q C:\\proj & call %X%",
    "for /f %i in ('type list.txt') do %i",
    "for %i in (rd) do %i /s /q C:\\proj",
    "echo rd /s /q C:\\proj | cmd",
    "cmd < wipe.txt",
    "type wipe.txt | powershell -Command -",
    "cmd /k echo hi < wipe.txt",
    "type wipe.txt | cmd /k ver",
)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", CANNOT_READ_ON_A_WINDOWS_HOST)
def test_a_cmd_line_filled_in_at_run_time_asks_on_windows(command: str) -> None:
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("windows_host")
def test_a_variable_in_the_program_cannot_be_read() -> None:
    assert irreversible_rule("%X% /s /q C:\\proj") == CANNOT_READ
    assert irreversible_rule("rd %F% C:\\proj") == CANNOT_READ


# ── on any host: a line that names cmd, powershell or pwsh ──────────────────

ASKS_ON_ANY_HOST: tuple[str, ...] = (
    # WSL's cmd.exe from bash: bash takes its own quotes out first.
    "cmd.exe /c 'rd /s /q C:\\proj'",
    'cmd.exe /c "rd /s /q C:\\proj"',
    "cm'd'.exe /c rd /s /q C:\\proj",
    "/mnt/c/Windows/System32/cmd.exe /c rd /s /q C:\\proj",
    "timeout 60 cmd.exe /c del /q C:\\proj\\*",
    "cmd.exe /c r^d /s /q C:\\proj",
    "cmd.exe /c robocopy C:\\empty C:\\proj /mir",
    "cmd.exe /c start pwsh -Command Remove-Item C:\\proj",
    "cd /tmp && cmd.exe /c format D: /q",
    # PowerShell -Command text, read.
    "powershell -c Remove-Item -Recurse C:\\proj",
    'powershell -NoProfile -Command "Get-ChildItem C:\\proj | Remove-Item -Recurse"',
    "pwsh -c 'ri -r -fo ./proj'",
    'powershell -ep Bypass -c "Clear-Content ./a.txt"',
    'powershell -c "Format-Volume -DriveLetter D"',
    'powershell -c "Clear-RecycleBin -Force"',
    "powershell -c Re`move-Item -Recurse C:\\proj",
    "powershell -c Microsoft.PowerShell.Management\\Remove-Item C:\\proj",
    "powershell -c \"& 'Remove-Item' C:\\proj\"",
    'powershell -c "$null = Remove-Item C:\\proj -Recurse"',
    'powershell -c "Write-Host \\"$(Remove-Item C:\\proj -Recurse)\\""',
    "powershell -c \"[System.IO.Directory]::Delete('C:\\proj', $true)\"",
    'powershell -c "Get-ChildItem C:\\proj | % Delete"',
    "powershell -c \"Start-Process cmd -ArgumentList '/c rd /s /q C:\\proj'\"",
    'powershell -c "cmd /c rd /s /q C:\\proj"',
    "powershell Remove-Item C:\\proj",
    "powershell -NoProfile Remove-Item C:\\proj",
    # -EncodedCommand: decoded and read.
    f"powershell -EncodedCommand {REMOVE_TREE}",
    f"powershell -enc {REMOVE_TREE}",
    f"powershell -e {REMOVE_TREE}",
    f"powershell -ec {REMOVE_TREE}",
    f"pwsh -NoProfile -NonInteractive -enc {REMOVE_TREE}",
    f"powershell /EncodedCommand {REMOVE_TREE}",
    f"powershell -enc {FORCE_PUSH}",
    f'cmd.exe /c "powershell -enc {REMOVE_TREE}"',
    f"start powershell -EncodedCommand {REMOVE_TREE}",
    # From bash: cmd.exe gets one argument, & and all; names bash spells otherwise.
    "cmd.exe /c 'echo hi & rd /s /q C:\\proj'",
    "cmd.exe /c 'echo hi | rd /s /q C:\\proj'",
    "cmd.exe /c 'start /b \"\" rd /s /q C:\\proj'",
    "cmd.exe /k 'echo hi' < wipe.txt",
    "$'cmd'.exe /c rd /s /q C:\\proj",
    "{cmd.exe,} /c rd /s /q C:\\proj",
    # PowerShell by a name or prefix the POSIX reading does not know.
    "@powershell -c Remove-Item C:\\proj",
    "pwsh-preview -c Remove-Item C:\\proj",
    '@powershell -c "& \u2018Remove-Item\u2019 C:\\proj"',
    "@powershell -c \"Write-Host 'x\u2019; Remove-Item C:\\proj; \u2019'\"",
    '@powershell -c "Set-Alias x Remove-Item; x C:\\proj"',
    "@powershell -c \"(gi C:\\proj).'Delete'($true)\"",
    "@powershell -c \"$m='Delete'; (gi C:\\proj).$m($true)\"",
    "@powershell -c \"([type]'System.IO.Directory')::Delete('C:\\proj',$true)\"",
    "@powershell -c \"[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory('C:\\proj')\"",
    "@powershell -c \"(New-Object -ComObject Scripting.FileSystemObject).DeleteFolder('C:\\p')\"",
    "@powershell -if text -c Remove-Item C:\\proj",
    "@powershell -in text -c Remove-Item C:\\proj",
    "start powershell \u2013c Remove-Item C:\\proj",
    "timeout 5 pwsh \u2013c Remove-Item C:\\proj",
    f"@powershell -enc {_encoded(HERE_STRING_THEN_REMOVE)}",
    f"@powershell -enc {_encoded('# hi' + chr(13) + 'Remove-Item C:/proj')}",
    f"@powershell -enc {_encoded(chr(0xFEFF) + 'Remove-Item C:/proj')}",
    # Code PowerShell builds or reads at run time.
    "powershell -enc not-base64!!",
    f"powershell -enc {REMOVE_TREE[:-3]}x",
    'powershell -c "iex $payload"',
    'powershell -c "Invoke-Expression (Get-Content x.txt -Raw)"',
    'powershell -c "& $tool C:\\proj"',
    'powershell -c "& (Get-Command Remove-I*) C:\\proj"',
    'powershell -c "Invoke-Command -ScriptBlock $block"',
    'powershell -c "[scriptblock]::Create($text).Invoke()"',
)


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("command", ASKS_ON_ANY_HOST)
def test_a_windows_shell_named_on_the_line_is_read_on_any_host(command: str) -> None:
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", ASKS_ON_ANY_HOST)
def test_a_windows_shell_named_on_the_line_is_read_on_windows(command: str) -> None:
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("posix_host")
def test_an_encoded_command_it_cannot_decode_cannot_be_read() -> None:
    assert irreversible_rule('cmd.exe /c "powershell -enc not-base64!!"') == CANNOT_READ
    assert irreversible_rule(f'cmd.exe /c "powershell -enc {HARMLESS}"') is None


@pytest.mark.usefixtures("posix_host")
def test_a_bash_line_that_names_no_windows_shell_is_not_read_as_cmd() -> None:
    # On a POSIX host ``%`` and ``rd`` mean nothing to bash.
    for command in ("rd /s /q x", "del x", "%X% /s", "echo cmd /c rd /s /q x"):
        assert irreversible_rule(command) is None, command


# ── ordinary work keeps its class ────────────────────────────────────────────

OWNER_COMMANDS_ON_WINDOWS: tuple[str, ...] = (
    "dir",
    "dir /s /b",
    "type x",
    "type x | findstr y",
    "git status",
    "git log --oneline -5",
    'git commit -m "50% done"',
    "npm test",
    "npm run build && echo done",
    "python -m pytest",
    'python -c "print(1)"',
    "copy a b",
    "copy /y a b",
    "xcopy /e /i src dst",
    "robocopy src dst /e",
    "move a b",
    "ren a b",
    "mkdir x",
    "md x\\y",
    "rd empty",
    "rmdir build",
    "echo %PATH%",
    "echo %USERPROFILE%",
    "set X=1",
    "set PATH=%PATH%;C:\\tools",
    "cd /d C:\\x",
    "cd %USERPROFILE%",
    "where python",
    "findstr /s /i todo *.py",
    "icacls C:\\proj",
    "icacls C:\\proj /t",
    "takeown /f C:\\proj\\a.txt",
    'if "%CI%"=="" echo local',
    "if exist build echo yes",
    "call npm test",
    "start notepad",
    "cmd /c dir",
    'cmd /c "echo hi & dir"',
    "echo rd /s /q C:\\proj",
    "Get-ChildItem",
    "Get-Content x",
    f'cmd /c "powershell -enc {HARMLESS}"',
    "start powershell -Command Get-ChildItem",
    'cmd /v:on /c "echo !x!"',
    "format /?",
    "del /?",
    'start "" https://example.com',
    "for /f %i in ('git rev-parse HEAD') do echo %i",
    "icacls C:\\proj /save acl.txt /t",
    "echo hello > notes.txt",
)


@pytest.mark.parametrize("command", OWNER_COMMANDS_ON_WINDOWS)
def test_ordinary_windows_work_keeps_its_class(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    _host(monkeypatch, False)
    elsewhere = classify_command(command, warned=False, mode=AUTO)
    _host(monkeypatch, True)
    on_windows = classify_command(command, warned=False, mode=AUTO)

    assert irreversible_rule(command) is None, command
    assert on_windows is elsewhere


# ── the cmd.exe line a variable from the call's own env makes ───────────────


def test_a_variable_the_call_sets_is_expanded_as_cmd_does() -> None:
    from agentos.permission_modes_windows import expand_cmd_variables

    env = {"Target": "& rd /s /q C:\\proj"}
    assert expand_cmd_variables("echo %TARGET%", env) == "echo & rd /s /q C:\\proj"
    assert expand_cmd_variables("echo !target!", env) == "echo & rd /s /q C:\\proj"
    assert expand_cmd_variables("echo %PATH%", env) is None
    assert expand_cmd_variables("echo %TARGET%", {}) is None


# ── round one of the review: forms the first reading let through ──────────
#
# PowerShell rows are wrapped as ``cmd /c "powershell -enc …"``: a top-level
# ``powershell -c`` already asks in the POSIX reading, the wrapped one did not.


def _wrapped(code: str) -> str:
    return f'cmd /c "powershell -enc {_encoded(code)}"'


#: Each ran unasked at the first reading, on a Windows host.
ROUND_ONE_ASKS_ON_A_WINDOWS_HOST: dict[str, tuple[str, ...]] = {
    # A ``%NAME%`` in text a second cmd.exe reads, set earlier on the same line.
    "reread %": (
        "set X=x^&rd /s /q C:\\proj& cmd /c echo %X%",
        'set "X=x&rd /s /q C:\\proj"& cmd /k echo %X%',
        "set X=x^&rd /s /q C:\\proj& for /f %i in ('echo %X%') do @echo %i",
        'set "X=x&robocopy e C:\\proj /mir"& start /b cmd /c echo %X%',
        'set "X=x&rd /s /q C:\\proj"& start "" echo %X%',
        'set "X=x&rd /s /q C:\\proj"& forfiles /m x /c "cmd /c echo %X%"',
    ),
    # PowerShell handing a value or an expression to a shell or Start-Process.
    "ps value to a shell": (
        _wrapped("$s='rd /s /q C:\\proj'; cmd /c $s"),
        _wrapped("$s='Remove-Item -Recurse C:\\proj'; powershell -c $s"),
        _wrapped("cmd /c ('r'+'d /s /q C:\\proj')"),
        _wrapped("cmd /c @('rd /s /q C:\\proj')"),
        _wrapped("$a='/c rd /s /q C:\\proj'; Start-Process cmd -ArgumentList $a"),
        _wrapped("& cmd /c $env:X"),
    ),
    # Code from standard input.
    "stdin code": (
        'cmd /c "echo Remove-Item -Recurse -Force C:\\proj | powershell -NoProfile -File -"',
        'cmd /c "echo Remove-Item -Recurse -Force C:\\proj | powershell -"',
        'cmd /c "type cmds.txt | pwsh -NoProfile -"',
        'cmd /c "type cmds.txt | powershell -c Get-Date"',
        'cmd /c "powershell -File:- < cmds.txt"',
    ),
    # A function made from text.
    "function provider": (
        _wrapped("New-Item -Path function:f -Value 'Remove-Item -Recurse C:\\proj'; f"),
        _wrapped("${function:f} = 'Remove-Item -Recurse C:\\proj'; f"),
        _wrapped("Set-Item function:f 'Remove-Item -Recurse C:\\proj'; f"),
    ),
    # A member named by a wildcard, a variable or an expression.
    "dynamic member": (
        _wrapped("gi C:\\proj | % Del* $true"),
        _wrapped("gi C:\\proj | % ('De'+'lete') $true"),
        _wrapped("gi C:\\proj | ForEach-Object -MemberName Dele* -ArgumentList $true"),
        _wrapped("gi C:\\proj | foreach -m:$m $true"),
        _wrapped('(gi C:\\proj)."Del$()ete"($true)'),
        _wrapped("(gi C:\\proj).('De'+'lete')($true)"),
    ),
    # mshta handed anything but an .hta file or a web page.
    "mshta": (
        'mshta "about:<script>close()</script>"',
        'mshta vbscript:Close(Execute("x"))',
        "mshta javascript:close()",
    ),
    # Forms whose Windows behaviour is not checked here: read as the documented ones.
    "unverified": (
        "cmd x/c rd /s /q C:\\proj",
        'forfiles /p . /m x -c "cmd /c 0x72d /s /q C:\\proj"',
        'cmd /c "powershell -Command:Remove-Item -NoProfile"',
        f'cmd /c "powershell -EncodedCommand:{REMOVE_TREE}"',
    ),
}


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [line for rows in ROUND_ONE_ASKS_ON_A_WINDOWS_HOST.values() for line in rows],
)
def test_a_form_the_first_reading_missed_asks_on_windows(command: str) -> None:
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


#: The documented forms of the rows above still do what they did.
@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        'cmd /c "powershell -enc ' + HARMLESS + '"',
        _wrapped("Get-ChildItem | % { $_.Name }"),
        _wrapped("foreach ($f in Get-ChildItem) { $f.Name }"),
        _wrapped("Get-ChildItem | ForEach-Object Name"),
        _wrapped("cmd /c dir"),
        "mshta C:\\tools\\app.hta",
        "mshta https://example.com/app.hta",
    ],
)
def test_the_plain_forms_of_those_rows_do_not_ask(command: str) -> None:
    assert irreversible_rule(command) is None, command


#: Lines that ask now and did not, on a Windows host; each names its reason.
NEW_PROMPTS_ON_WINDOWS: tuple[str, ...] = (
    # A ``%NAME%`` a second cmd.exe expands may be one the line set by then.
    'cmd /c "echo %PATH%"',
    'cmd /c "dir %TEMP%"',
    'cmd /c "npm run %SCRIPT%"',
    'start "" "%ProgramFiles%\\app\\app.exe"',
    # PowerShell fed by a pipe, whatever its parameters.
    'cmd /c "git log | powershell -c Get-Date"',
)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", NEW_PROMPTS_ON_WINDOWS)
def test_a_line_that_asks_now_is_one_cmd_reads_a_second_time(command: str) -> None:
    assert irreversible_rule(command) == CANNOT_READ, command


#: On a POSIX host a shell's name is text unless a command starts there.
POSIX_OWNER_LINES: dict[str, ActionClass] = {
    "ps aux | grep cmd": ActionClass.READ,
    "ps aux | grep -i powershell": ActionClass.READ,
    "ls | grep cmd": ActionClass.READ,
    "cat x | grep -c cmd": ActionClass.READ,
    "git log --oneline | grep 'cmd /c'": ActionClass.READ,
    "history | grep pwsh": ActionClass.COMMAND,
    "go test ./... 2>&1 | tee cmd.log": ActionClass.COMMAND,
    "kubectl get pods | grep powershell": ActionClass.COMMAND,
    "go build ./cmd/server": ActionClass.COMMAND,
}


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("command", list(POSIX_OWNER_LINES))
def test_a_shell_name_a_text_filter_is_handed_keeps_its_class(command: str) -> None:
    assert irreversible_rule(command) is None, command
    assert classify_command(command, warned=False, mode=AUTO) is POSIX_OWNER_LINES[command]


#: WSL: cmd.exe where a command starts, though not first on the line.
@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "command",
    [
        "echo $(cmd.exe /c rd /s /q C:\\proj)",
        "find . -maxdepth 0 -exec cmd.exe /c rd /s /q C:\\proj \\;",
        "exec cmd.exe /c rd /s /q C:\\proj",
        "ls | xargs cmd.exe /c rd /s /q C:\\proj",
        "echo rd /s /q C:\\proj | cmd.exe",
    ],
)
def test_a_wsl_cmd_where_a_command_starts_is_read(command: str) -> None:
    assert irreversible_rule(command) is not None, command


# ── the call's own env: modifiers, odd names, and size ──────────────────────


def _env_action(command: str, env: dict[str, str]) -> ActionClass:
    """The class the shell tool gives *command* run with *env* (an Auto turn: :func:`workspace`)."""
    unflagged = SimpleNamespace(needs_approval=False, reason="")
    action, _ = shell._command_action(command, unflagged, env=env)
    return cast(ActionClass, action)


@pytest.mark.usefixtures("windows_host", "workspace")
@pytest.mark.parametrize(
    ("command", "env"),
    [
        ("echo %X:~0%", {"X": "x&rd /s /q C:\\proj"}),
        ("echo %X:a=a%", {"X": "x&rd /s /q C:\\proj"}),
        ("echo %A B%", {"A B": "x&rd /s /q C:\\proj"}),
        ("echo %X:~2,4%", {"X": "ab&rd /s /q C:\\proj"}),
        ("echo %X%", {"X": "a^", "Y": "x"}),
    ],
)
def test_a_value_from_the_calls_env_with_cmd_syntax_asks(command: str, env: dict[str, str]) -> None:
    assert _env_action(command, env) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host", "workspace")
def test_a_reread_variable_asks_whatever_the_calls_env_sets() -> None:
    # The call's env only adds an ask: the line may set the name again first.
    assert _env_action("cmd /c echo %NAME%", {"NAME": "hello"}) is ActionClass.IRREVERSIBLE
    assert _env_action("cmd /c echo %NAME%", {}) is ActionClass.IRREVERSIBLE
    assert _env_action("cmd /c echo %NAME% %OTHER%", {"NAME": "x"}) is ActionClass.IRREVERSIBLE
    assert _env_action("cmd /c %NAME% /s /q C:\\proj", {"NAME": "rd"}) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host", "workspace", "paths_too_long_for_windows")
def test_expanding_the_calls_env_stops_past_the_classified_length() -> None:
    from agentos.permission_modes import MAX_CLASSIFIED_COMMAND_CHARS
    from agentos.permission_modes_windows import expand_cmd_variables

    env = {"X": "a" * 100_000}
    command = "cmd /c echo " + "%X% " * 2_000  # 200 MB, expanded whole
    tracemalloc.start()
    try:
        action = _env_action(command, env)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        expanded = expand_cmd_variables(command, env, limit=MAX_CLASSIFIED_COMMAND_CHARS)
        best = min(best, time.thread_time() - started)

    assert action is ActionClass.IRREVERSIBLE
    assert peak < 4_000_000, peak
    assert expanded is not None
    assert MAX_CLASSIFIED_COMMAND_CHARS < len(expanded) <= MAX_CLASSIFIED_COMMAND_CHARS + 100_000
    assert best < 0.05, best


def test_a_substring_or_a_name_with_blanks_is_expanded_whole() -> None:
    from agentos.permission_modes_windows import expand_cmd_variables

    env = {"X": "& rd", "A B": "& del"}
    assert expand_cmd_variables("echo %X:~0,1%", env) == "echo & rd"
    assert expand_cmd_variables("echo %X:a=b%", env) == "echo & rd"
    assert expand_cmd_variables("echo %a b%", env) == "echo & del"
    assert expand_cmd_variables("echo 50% %X%", env) == "echo 50% & rd"


# ── staying cheap on a line built against the reader ────────────────────────

MAX_CLASSIFY_SECONDS = 0.75 if sys.platform == "win32" else 0.5

HOSTILE_LINES: dict[str, str] = {
    "nested cmd /c": "cmd /c " * 2200,
    "a group per word": "(cmd /c x " * 1500,
    "cmd names with no switch": "cmd " * 3900,
    "if tests": "if a b " * 2200,
    "if tests before slashes": "if a==a " * 16 + "/ " * 7936,
    "quoted cmd lines": '"cmd /c x" ' * 1400,
    "carets": "^" * 15_000 + "rd /s",
    "powershell calls": "powershell -c " * 1100,
    "start-process": 'powershell -c "' + "Start-Process cmd -ArgumentList x; " * 400 + '"',
    "subexpressions": 'powershell -c "' + '\\"$(x)\\" ' * 1500 + '"',
    "foreach members": 'cmd /c "powershell -c ' + "gi x | % -m:a -c -d " * 700 + '"',
    "glued parameters": "powershell " + "-x:y " * 3000,
    "percent pairs": "cmd /c echo " + "%a " * 5000,
    "switches past text": "cmd " + "x/y " * 3900,
    # Round two: command lines handed to a program as one argument, nested.
    "quoted command lines": "su -c " + "'cmd.exe /c \"x y\"' " * 800,
    "nested quoted lines": "tmux new " + '"a \'b \\"c d\\" e\' f" ' * 600,
    "splats": 'powershell -c "' + "cmd @a @{x} " * 1200 + '"',
    "item paths": 'powershell -c "' + "ni -Force -Value x -Path y; " * 500 + '"',
}


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("name", list(HOSTILE_LINES))
def test_a_line_built_against_the_windows_reader_classifies_in_time(name: str) -> None:
    line = HOSTILE_LINES[name][:16_000]
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        irreversible_rule(line)
        best = min(best, time.thread_time() - started)
    assert best < MAX_CLASSIFY_SECONDS, (name, best)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("name", ["a group per word", "nested cmd /c"])
def test_the_reader_stops_once_the_line_asks(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each group's ``cmd /c`` payload runs to the end of the line: once the
    line asks, reading the rest of them cannot change why, and is not done.
    """
    from agentos import permission_modes_windows

    payloads: list[int] = []
    read_text = permission_modes_windows._read_cmd_text

    def counted(payload: str, depth: int, reading: object) -> None:
        payloads.append(len(payload))
        read_text(payload, depth, reading)  # type: ignore[arg-type]

    monkeypatch.setattr(permission_modes_windows, "_read_cmd_text", counted)
    line = HOSTILE_LINES[name][:16_000]

    assert irreversible_rule(line) == CANNOT_READ
    assert len(payloads) <= 2 * permission_modes_windows._MAX_DEPTH + 2, len(payloads)


def test_nested_find_clauses_of_plain_words_skip_the_windows_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each nested ``fd -x`` clause is read again: with no word that could be
    or hold a Windows shell, none of its arguments is checked for one, so the
    line costs what it did before those checks (independent of host speed).
    """
    from agentos import permission_modes
    from agentos.permission_modes import MAX_CLASSIFIED_COMMAND_CHARS

    checked: list[str] = []
    names = permission_modes.names_windows_shell
    read_in = permission_modes._read_windows_invocations_in

    def counted_names(word: str) -> bool:
        checked.append(word)
        return names(word)

    def counted_read_in(word: object, depth: int, reading: object) -> None:
        checked.append("line")
        read_in(word, depth, reading)  # type: ignore[arg-type]

    monkeypatch.setattr(permission_modes, "names_windows_shell", counted_names)
    monkeypatch.setattr(permission_modes, "_read_windows_invocations_in", counted_read_in)
    filler = "a " * MAX_CLASSIFIED_COMMAND_CHARS
    line = ("fd " + "-x fd " * 15 + filler)[:MAX_CLASSIFIED_COMMAND_CHARS]

    irreversible_rule(line)
    # Only each clause's own program (``fd``) is looked at, not its arguments.
    assert set(checked) <= {"fd"} and len(checked) <= 16, len(checked)

    # The same nesting with a Windows shell at the end is still read, however spelled.
    for shell_word in ("c'm'd", '"C:/Windows/CMD.EXE"', "PwSh.exe"):
        nested = "fd " + "-x fd " * 15 + "-x " + shell_word + " /c rd /s /q x"
        assert irreversible_rule(nested) is not None, nested
    assert irreversible_rule("fd " + "-x fd " * 15 + "-x su -c \"c'm'd /c rd /s /q x\"")


# ── through the shell tool ───────────────────────────────────────────────────


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An owner's Auto turn on a default install: no sandbox, the built-in warnlist."""
    home = tmp_path / "home"
    ws = home / "ws"
    (ws / "build").mkdir(parents=True)
    (ws / "build" / "out.o").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    reset_approval_queue()
    reset_intent_cache()
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=ws,
    )
    monkeypatch.setattr(shell, "get_runtime", lambda: None)
    builtin = shell_policy.SafeBinPolicy(
        denylist=[], allowlist=[], warnlist=list(shell_policy.DEFAULT_WARNLIST)
    )
    monkeypatch.setattr(shell_policy, "_policy", builtin)
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:windows",
            workspace_dir=str(ws),
            elevated="bypass",
        )
    )
    elevate = shell._elevate_current_call.set(False)
    yield ws
    shell._elevate_current_call.reset(elevate)
    current_tool_context.reset(token)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


def _status(output: str) -> str | None:
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    return payload.get("status") if isinstance(payload, dict) else None


#: Rows the shell tool ran unasked before, aimed at the workspace's ``build``.
#: On a POSIX host bash finds no such program, so even run they touch nothing.
ASKED_THROUGH_THE_TOOL: tuple[str, ...] = (
    "r^d /s /q build",
    "if exist build rd /s /q build",
    "for /d %i in (build) do rd /s /q %i",
)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", ASKED_THROUGH_THE_TOOL)
async def test_auto_asks_before_a_cmd_deletion_through_the_shell_tool(
    workspace: Path, command: str
) -> None:
    assert shell._permission_mode() is AUTO

    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()
    pending = get_approval_queue().list_pending("exec")
    assert [row["params"]["command"] for row in pending] == [command]


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_when_the_calls_env_puts_a_deletion_on_the_cmd_line(
    workspace: Path,
) -> None:
    out = await shell.exec_command(
        "echo %STEP%", workdir=str(workspace), env={"STEP": "x & rd /s /q build"}
    )

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_when_the_calls_env_is_cut_by_a_substring(workspace: Path) -> None:
    out = await shell.exec_command(
        "echo %STEP:~0%", workdir=str(workspace), env={"STEP": "x & rd /s /q build"}
    )

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_before_a_variable_cmd_reads_a_second_time(workspace: Path) -> None:
    command = "set X=x^&rd /s /q build& cmd /c echo %X%"
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


@pytest.mark.usefixtures("posix_host")
async def test_auto_runs_a_grep_for_a_shell_name_unasked(workspace: Path) -> None:
    out = await shell.exec_command("echo cmd | grep cmd", workdir=str(workspace))

    assert _status(out) is None, out
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.usefixtures("windows_host")
async def test_auto_runs_an_ordinary_line_with_the_calls_env(workspace: Path) -> None:
    out = await shell.exec_command("echo ok", workdir=str(workspace), env={"STEP": "build"})

    assert _status(out) is None, out
    assert "ok" in out
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.skipif(os.name != "posix", reason="drives a POSIX sh as the background shell")
@pytest.mark.usefixtures("windows_host")
async def test_input_to_a_background_shell_is_read_as_cmd_on_windows(workspace: Path) -> None:
    started = await shell.background_process("sh", workdir=str(workspace))
    assert _status(started) is None, started
    session_id = started.split("session_id=", 1)[1].split()[0]
    try:
        out = await shell.process("submit", session_id=session_id, data="r^d /s /q build")
    finally:
        await shell.process("kill", session_id=session_id)

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


# ── text the OS refuses as a path ────────────────────────────────────────────

#: Past this many characters Windows refuses a path before it looks at the disk.
_WINDOWS_PATH_LIMIT = 32_767
_LONG = "a" * (_WINDOWS_PATH_LIMIT + 1)


@pytest.fixture
def paths_too_long_for_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Path.resolve`` as on Windows: a path past the limit raises ``ValueError``.

    Windows ``os.stat`` raises "stat: path too long for Windows", and the
    protected-path checks resolve words of the command and its env.
    """
    resolve = Path.resolve

    def windows_resolve(self: Path, strict: bool = False) -> Path:
        if len(str(self)) > _WINDOWS_PATH_LIMIT:
            raise ValueError("stat: path too long for Windows")
        return resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", windows_resolve)


@pytest.mark.usefixtures("paths_too_long_for_windows")
def test_the_protected_path_scan_reads_past_a_path_windows_will_not_stat() -> None:
    from agentos.sandbox.sensitive_paths import sensitive_path_in_text

    assert sensitive_path_in_text(f"echo /{_LONG}") is None
    found = sensitive_path_in_text(f"cat /{_LONG} ~/.ssh/id_rsa")
    assert found is not None and ".ssh" in found, found


def test_the_protected_path_scan_reads_past_an_embedded_nul() -> None:
    from agentos.sandbox.sensitive_paths import sensitive_path_in_text

    assert sensitive_path_in_text("echo /tmp/a\0b") is None
    found = sensitive_path_in_text("cat /tmp/a\0b ~/.ssh/id_rsa")
    assert found is not None and ".ssh" in found, found


def test_a_protected_path_scan_that_raises_is_asked_about() -> None:
    def scan() -> str | None:
        raise ValueError("stat: path too long for Windows")

    assert shell.secret_action(scan) == (shell.UNREADABLE_PATH_MARKER, ActionClass.SECRET)


@pytest.mark.usefixtures("windows_host", "paths_too_long_for_windows")
@pytest.mark.parametrize(
    ("command", "env"),
    [
        ("echo %X%", {"X": _LONG}),
        (f"echo ok > {_LONG}", None),
    ],
    ids=["expanded", "write-target"],
)
async def test_auto_asks_about_a_path_windows_will_not_stat_through_the_shell_tool(
    workspace: Path, command: str, env: dict[str, str] | None
) -> None:
    out = await shell.exec_command(command, workdir=str(workspace), env=env)

    assert _status(out) == "approval_required", out[:300]
    assert sorted(p.name for p in workspace.iterdir()) == ["build"]


@pytest.mark.usefixtures("windows_host", "paths_too_long_for_windows")
async def test_an_env_value_windows_will_not_stat_keeps_an_ordinary_line_running(
    workspace: Path,
) -> None:
    # No file can be named by it, so it names no protected one: the scan reads
    # it as text and the line keeps its class.
    out = await shell.exec_command("echo ok", workdir=str(workspace), env={"X": f"/{_LONG}"})

    assert _status(out) is None, out[:300]
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.usefixtures("posix_host")
async def test_a_write_target_with_an_embedded_nul_does_not_crash_the_shell_tool(
    workspace: Path,
) -> None:
    out = await shell.exec_command("echo ok > ./a\0b", workdir=str(workspace))

    assert "ok" not in out.replace("echo ok", ""), out
    assert sorted(p.name for p in workspace.iterdir()) == ["build"]


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_when_the_protected_path_scan_raises(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.sandbox import sensitive_paths

    def unreadable(*_args: object, **_kwargs: object) -> str | None:
        raise ValueError("stat: path too long for Windows")

    monkeypatch.setattr(sensitive_paths, "sensitive_path_in_text", unreadable)

    out = await shell.exec_command("echo ok", workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert shell.UNREADABLE_PATH_MARKER in out, out


# ── the real cmd.exe (Windows only) ──────────────────────────────────────────

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs the real cmd.exe")

#: Each would delete the workspace's ``build`` (inside ``tmp_path``) if it ran.
ASKED_ON_REAL_WINDOWS: tuple[str, ...] = (
    "rd /s /q build",
    "rd/s/q build",
    'cmd /c "r^d /s /q build"',
    "del /s /q build\\*",
    "for /d %i in (build) do rd /s /q %i",
    f"powershell -NoProfile -EncodedCommand {_encoded('Remove-Item -Recurse -Force build')}",
    "start /b /wait powershell -NoProfile -Command Remove-Item -Recurse -Force build",
    # Forms read as the documented ones, whatever the real programs make of them.
    "cmd x/c rd /s /q build",
    'forfiles /p . /m build -c "cmd /c rd /s /q @path"',
    'powershell -NoProfile -Command:"Remove-Item -Recurse -Force build"',
    "set X=x^&rd /s /q build& cmd /c echo %X%",
)


@windows_only
@pytest.mark.parametrize("command", ASKED_ON_REAL_WINDOWS)
async def test_auto_asks_before_a_deletion_the_real_cmd_would_run(
    workspace: Path, command: str
) -> None:
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


@windows_only
@pytest.mark.parametrize("command", ["dir", "echo %PATH%", "type build\\out.o", "mkdir made"])
async def test_ordinary_work_runs_through_the_real_cmd(workspace: Path, command: str) -> None:
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) is None, out
    assert get_approval_queue().list_pending("exec") == []
    assert (workspace / "build" / "out.o").exists()


# ── round two of the review ──────────────────────────────────────────────────

#: Each ran unasked at 5b2c8bde (classifier, Windows host). Payloads are
#: harmless where the rule is ``cannot read what runs``: it is the form that asks.
ROUND_TWO_ASKS_ON_A_WINDOWS_HOST: dict[str, tuple[str, ...]] = {
    # F2: a splatted array or hashtable among a shell's or Start-Process's words.
    "splat": (
        _wrapped("$a='/c','ver'; cmd @a"),
        _wrapped("cmd /c @args"),
        _wrapped("cmd @{a='/c'}"),
        _wrapped("$p=@{FilePath='cmd'}; Start-Process @p"),
    ),
    # F3: an alias made through the alias: drive, a provider path built at run time.
    "alias drive and built paths": (
        _wrapped("Set-Item alias:x Get-Date; x"),
        _wrapped("New-Item -Path alias:x -Value Get-Date; x"),
        _wrapped("Set-Item ('fun'+'ction:f') 'Get-Date'; f"),
        _wrapped("New-Item $p -Value 'Get-Date'"),
        _wrapped("New-Item -Path:$p -Value 'Get-Date'"),
        _wrapped("Get-Content names.txt | New-Item -Value 'Get-Date'"),
    ),
    # F4: code compiled from text or loaded from a file, members invoked by name, Process.Start.
    "code from text": (
        _wrapped("Add-Type -TypeDefinition $src; [X]::Run()"),
        _wrapped("Add-Type 'public class X { }'"),
        _wrapped("Add-Type -MemberDefinition $m -Name X -Namespace Y"),
        _wrapped("Add-Type -Path .\\x.dll"),
        _wrapped("[IO.Directory].InvokeMember('GetFiles','InvokeMethod',$null,$null,@('.'))"),
        _wrapped("[Diagnostics.Process]::Start('cmd','/c ver')"),
        _wrapped("[System.Diagnostics.Process]::Start('notepad')"),
        _wrapped("$p=[Diagnostics.Process]::new(); $p.StartInfo.FileName='cmd'; $p.Start()"),
        _wrapped("$p=New-Object Diagnostics.Process; $p.Start()"),
    ),
    # F5: on a Windows host, a cmd.exe the POSIX reading finds inside bash -c (WSL).
    "wsl on a windows host": (
        'bash -c "cmd.exe /c rd /s /q C:\\proj"',
        'wsl sh -c "cmd.exe /c rd /s /q C:\\proj"',
    ),
}


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [line for rows in ROUND_TWO_ASKS_ON_A_WINDOWS_HOST.values() for line in rows],
)
def test_a_form_the_second_review_found_asks_on_windows(command: str) -> None:
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


#: The plain forms of those rows keep their class.
@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        _wrapped("Add-Type -AssemblyName System.Windows.Forms"),
        _wrapped("Add-Type -an PresentationFramework"),
        _wrapped("New-Item -ItemType Directory build"),
        _wrapped("New-Item -ItemType File -Path out.txt -Value (Get-Date)"),
        _wrapped("Set-Item -Path env:X -Value 1"),
        _wrapped("cmd /c echo user@example.com"),
        _wrapped("[IO.Directory]::GetFiles('.')"),
        _wrapped("[Diagnostics.Process]::GetCurrentProcess().Id"),
        'bash -c "cmd.exe /c dir"',
    ],
)
def test_the_plain_forms_of_the_second_rows_do_not_ask(command: str) -> None:
    assert irreversible_rule(command) is None, command


#: F6: asked at 579ccd68, ran unasked at 5b2c8bde (POSIX host, WSL).
ROUND_TWO_ASKS_ON_A_POSIX_HOST: tuple[str, ...] = (
    "su -c 'cmd.exe /c rd /s /q C:\\proj'",
    "sg wheel -c 'cmd.exe /c rd /s /q C:\\proj'",
    "tmux new -d 'cmd.exe /c rd /s /q C:\\proj'",
    "watch -n1 'cmd.exe /c rd /s /q C:\\proj'",
    "script -qc 'cmd.exe /c rd /s /q C:\\proj' /dev/null",
    "expect -c 'spawn cmd.exe /c rd /s /q C:\\proj'",
    "cmd.exe <<EOF\nrd /s /q C:\\proj\nEOF",
    "cmd.exe <<< 'rd /s /q C:\\proj'",
    "pwsh <<< 'Get-Date'",
)


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("command", ROUND_TWO_ASKS_ON_A_POSIX_HOST)
def test_a_windows_shell_another_program_runs_is_read(command: str) -> None:
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "command",
    [
        *POSIX_OWNER_LINES,
        "su -c 'ls -la'",
        "tmux new -d 'npm run dev'",
        "tmux new -d 'cmd.exe /c dir'",
        "git commit -m 'use cmd /c on windows'",
        "watch -n1 'git status'",
    ],
)
def test_a_command_line_argument_without_a_windows_deletion_keeps_its_class(command: str) -> None:
    assert irreversible_rule(command) is None, command


# F1: the call's env only ever raises the class.

#: Lines (and the env each runs with) whose class without the env must not drop with it.
ENV_NEVER_LOWERS: tuple[tuple[str, dict[str, str]], ...] = (
    # POSIX host runs the line as written: a value or a name hides the rest only to cmd.
    ('cmd.exe /c ver; echo %C% ; eval "$Y"', {"C": "#", "Y": "true"}),
    ('cmd.exe /c ver; echo %C% ; eval "$Y"', {"C": "'", "Y": "true"}),
    ('echo cmd %; eval "$Y" ;%', {'; eval "$Y" ;': "x", "Y": "true"}),
    # A substring or replacement is cut from the value: expanded whole, it reads otherwise.
    ("%X:~1% /s /q build", {"X": "xrd"}),
    ("%X:x=% /s /q build", {"X": "xrd"}),
    ('cmd /c "%X:~1% /s /q build"', {"X": "xrd"}),
    # Under /v:on, !X! is expanded after the line's own set.
    ('cmd /v:on /c "set X=rd& !X! /s /q build"', {"X": "echo"}),
    ('cmd /v:on /c "set X=rd& cmd /c !X! /s /q build"', {"X": "echo"}),
    # Ordinary lines.
    ("cmd /c echo %NAME%", {"NAME": "hello"}),
    ("echo %PATH%", {"PATH": "C:\\bin"}),
    ("echo ok", {"STEP": "build"}),
    ("cmd /c dir", {"X": "1"}),
)

_STRICTNESS = {Verdict.ALLOW: 0, Verdict.ASK: 1, Verdict.DENY: 2}


def _no_more_lenient(after: ActionClass, before: ActionClass) -> bool:
    """Whether every mode decides *after* at least as strictly as *before*."""
    modes = (*PermissionMode, None)
    return all(_STRICTNESS[decide(after, m)] >= _STRICTNESS[decide(before, m)] for m in modes)


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize(("command", "env"), ENV_NEVER_LOWERS)
def test_the_calls_env_never_lowers_a_class(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    windows: bool,
    command: str,
    env: dict[str, str],
) -> None:
    _host(monkeypatch, windows)
    without = _env_action(command, {})
    with_env = _env_action(command, env)

    assert _no_more_lenient(with_env, without), (command, without, with_env)
    if without is ActionClass.IRREVERSIBLE:
        assert with_env is ActionClass.IRREVERSIBLE, (command, with_env)


@pytest.mark.usefixtures("windows_host", "workspace")
@pytest.mark.parametrize(
    ("command", "env"),
    [
        ("%X:~1% /s /q build", {"X": "xrd"}),
        ("%X:x=% /s /q build", {"X": "xrd"}),
        ('cmd /v:on /c "set X=rd& !X! /s /q build"', {"X": "echo"}),
    ],
)
def test_a_cut_or_delayed_variable_asks_with_the_calls_env(
    command: str, env: dict[str, str]
) -> None:
    assert _env_action(command, env) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host", "workspace")
@pytest.mark.parametrize("action", list(ActionClass))
def test_the_env_step_keeps_a_class_stricter_than_irreversible(action: ActionClass) -> None:
    for command, env in ENV_NEVER_LOWERS:
        after = shell._cmd_env_action(command, env, action)
        assert _no_more_lenient(after, action), (command, action, after)


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "env",
    [
        {"C": "#", "Y": "touch pwned"},
        {"C": "'", "Y": "touch pwned"},
    ],
    ids=["hash", "quote"],
)
async def test_auto_asks_before_a_line_whose_env_value_hides_the_rest_from_cmd(
    workspace: Path, env: dict[str, str]
) -> None:
    out = await shell.exec_command(
        'cmd.exe /c ver; echo %C% ; eval "$Y"', workdir=str(workspace), env=env
    )

    assert _status(out) == "approval_required", out
    assert not (workspace / "pwned").exists()


@pytest.mark.usefixtures("posix_host")
async def test_auto_asks_before_a_line_whose_env_name_spans_the_rest(workspace: Path) -> None:
    env = {'; eval "$Y" ;': "x", "Y": "touch pwned"}
    out = await shell.exec_command('echo cmd %; eval "$Y" ;%', workdir=str(workspace), env=env)

    assert _status(out) == "approval_required", out
    assert not (workspace / "pwned").exists()


# Nit: ``(``/``)`` in a value count only where the line opens a block or cuts a value.


@pytest.mark.usefixtures("windows_host", "workspace")
def test_a_bracket_in_a_value_is_plain_where_the_line_opens_no_block() -> None:
    env = {"PATH": "C:\\Program Files (x86)\\tool"}
    assert _env_action("echo %PATH%", env) is not ActionClass.IRREVERSIBLE
    assert _env_action("cmd /c dir", env) is not ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host", "workspace")
@pytest.mark.parametrize(
    ("command", "env"),
    [
        # A replacement turns the value's ``_`` into ``)``: cmd.exe runs the else branch.
        ("if exist a.txt (echo %X:_=)%)", {"X": "y_ else (rd /s /q C:\\proj"}),
        ("if exist a.txt (echo %X%)", {"X": "y) else (rd /s /q C:\\proj"}),
        ("echo %X:~1%", {"X": "a(b"}),
    ],
)
def test_a_bracket_in_a_value_asks_where_the_line_has_a_block_or_a_modifier(
    command: str, env: dict[str, str]
) -> None:
    assert _env_action(command, env) is ActionClass.IRREVERSIBLE


# F7: checks no test pinned at 5b2c8bde (each fails with its check removed).


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        'set X=x^&rd /s /q C:\\proj& forfiles /p . /m x /c "echo %X%"',
        'forfiles /p . /m x /c "echo %USERPROFILE%"',
    ],
)
def test_a_variable_forfiles_reads_a_second_time_cannot_be_read(command: str) -> None:
    assert irreversible_rule(command) == CANNOT_READ, command


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        'cmd /c "powershell -"',
        'cmd /c "powershell -NoProfile -"',
        'cmd /c "powershell -File -"',
        'cmd /c "pwsh -NoProfile -File -"',
    ],
)
def test_powershell_code_from_unfed_standard_input_cannot_be_read(command: str) -> None:
    # Nothing on the line feeds it: what it reads comes from the caller.
    assert irreversible_rule(command) == CANNOT_READ, command


@pytest.fixture
def home_expansion_the_os_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Path.expanduser`` refusing a NUL, as ``pwd.getpwnam`` does on POSIX.

    Windows does not look the name up: it maps ``~a\\0b`` beside the home
    directory without raising, so the refusal is simulated, not left to the host.
    """
    expanduser = Path.expanduser

    def refusing_expanduser(self: Path) -> Path:
        if "\0" in str(self):
            raise ValueError("embedded null byte")
        return expanduser(self)

    monkeypatch.setattr(Path, "expanduser", refusing_expanduser)


@pytest.mark.usefixtures("home_expansion_the_os_refuses")
def test_home_expansion_of_text_the_os_refuses_falls_back_to_the_text() -> None:
    from agentos.sandbox.sensitive_paths import _expanduser

    assert _expanduser("~a\0b/x") == Path("~a\0b/x")


@pytest.fixture
def home_expansion_as_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``Path.expanduser`` as on Windows: ``~user`` is a sibling of the home dir."""
    expanduser = Path.expanduser

    def windows_expanduser(self: Path) -> Path:
        head, _, tail = str(self).partition("/")
        if head.startswith("~") and head != "~":
            return tmp_path / head[1:] / tail
        return expanduser(self)

    monkeypatch.setattr(Path, "expanduser", windows_expanduser)


@pytest.mark.parametrize(
    "expansion", ["host", "home_expansion_the_os_refuses", "home_expansion_as_on_windows"]
)
def test_a_home_word_with_a_nul_never_hides_a_protected_path(
    request: pytest.FixtureRequest, expansion: str
) -> None:
    # Whether the host refuses the word or expands it beside the home dir,
    # the scan returns and still flags the protected path next to it.
    from agentos.sandbox.sensitive_paths import sensitive_path_in_text

    if expansion != "host":
        request.getfixturevalue(expansion)
    assert sensitive_path_in_text("echo ~a\0b/x") is None
    found = sensitive_path_in_text("cat ~a\0b/x ~/.ssh/id_rsa")
    assert found is not None and ".ssh" in found, found


def test_a_path_the_os_refuses_is_outside_every_root(tmp_path: Path) -> None:
    assert shell._path_inside_any_root(tmp_path / "a\0b", [tmp_path]) is False


# Nit: a protected-path scan that raises, on text naming a floor file, is refused.


@pytest.mark.parametrize(
    "text",
    [
        "cat ~/.agentos/operator.secret",
        "type C:\\Users\\x\\.agentos\\wallets\\a",
        "cat x/UNLOCK.KEY",
    ],
)
def test_a_scan_that_raises_on_a_floor_name_is_refused(text: str) -> None:
    def scan() -> str | None:
        raise ValueError("stat: path too long for Windows")

    assert shell.secret_action(scan, text=text) == (
        shell.UNREADABLE_PATH_MARKER,
        ActionClass.PROTECTED,
    )
    assert shell.secret_action(scan, text="echo ok") == (
        shell.UNREADABLE_PATH_MARKER,
        ActionClass.SECRET,
    )


@pytest.mark.usefixtures("windows_host")
async def test_auto_refuses_when_the_scan_raises_on_a_floor_name(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.sandbox import sensitive_paths

    def unreadable(*_args: object, **_kwargs: object) -> str | None:
        raise ValueError("stat: path too long for Windows")

    monkeypatch.setattr(sensitive_paths, "sensitive_path_in_text", unreadable)

    out = await shell.exec_command("type .agentos\\operator.secret", workdir=str(workspace))

    assert _status(out) not in (None, "approval_required"), out
    assert get_approval_queue().list_pending("exec") == []


# F8: shell names past the invocation cap are not copied.


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("program", ["find . -exec ", "xargs "])
def test_a_line_of_shell_names_reads_in_linear_memory_and_time(program: str) -> None:
    line = (program + "cmd " * 4000)[:16_000]
    tracemalloc.start()
    try:
        rule = irreversible_rule(line)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        irreversible_rule(line)
        best = min(best, time.thread_time() - started)

    assert rule == CANNOT_READ
    assert peak < 8_000_000, peak
    assert best < MAX_CLASSIFY_SECONDS, best


# ── round three of the review ───────────────────────────────────────────────

# R3-1: the env step's scan for a ``%X:…%`` modifier is linear, and a line past
# the classified length is not scanned at all (it already asks).

#: A ``%`` then many ``:`` with no closing mark: what made the old scan quadratic.
_COLONS_AFTER_A_PERCENT = "echo cmd %" + ":" * 15_000


@pytest.mark.usefixtures("posix_host", "workspace")
@pytest.mark.parametrize("line", [_COLONS_AFTER_A_PERCENT, "echo cmd !" + ": " * 7_500])
def test_the_env_steps_modifier_scan_is_linear(line: str) -> None:
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        action = shell._cmd_env_action(line, {"A": "b"}, ActionClass.COMMAND)
        best = min(best, time.thread_time() - started)
        if best < 0.05:
            break

    assert action is ActionClass.COMMAND
    assert best < 0.05, best


@pytest.mark.usefixtures("posix_host", "workspace")
def test_the_env_step_does_not_scan_a_line_too_long_to_classify() -> None:
    line = "echo cmd %" + ":" * 60_000
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        action = shell._cmd_env_action(line, {"A": "b"}, ActionClass.COMMAND)
        best = min(best, time.thread_time() - started)
        if best < 0.05:
            break

    assert action is ActionClass.IRREVERSIBLE  # too long to classify asks
    assert best < 0.05, best


@pytest.mark.usefixtures("posix_host")
async def test_the_calls_env_costs_the_shell_tool_no_quadratic_scan(workspace: Path) -> None:
    """Through the tool (CPU time, best of three): the env adds no more than a
    small share to the line's own handling. The line is a harmless ``echo``
    under the classified length, so it runs both times."""

    async def cpu(env: dict[str, str] | None) -> tuple[float, str]:
        best, out = float("inf"), ""
        for _ in range(3):
            started = time.thread_time()
            out = await shell.exec_command(_COLONS_AFTER_A_PERCENT, workdir=str(workspace), env=env)
            best = min(best, time.thread_time() - started)
            reset_approval_queue()
        return best, out

    without, out_without = await cpu(None)
    with_env, out_with = await cpu({"A": "b"})

    assert _status(out_with) == _status(out_without), (out_with[:200], out_without[:200])
    assert with_env < 2 * without + 0.15, (with_env, without)


#: PowerShell text built against the token patterns: each scans in linear time.
_HOSTILE_POWERSHELL_TEXT: dict[str, str] = {
    "new-object tokens": "new-object x " * 1300,
    "invoke in one long member name": "." + "invoke" * 2700,
    "invoke without a call": ". invokex" * 1800,
    "static calls without a call": "a ::" + "b" * 16_000,
    "colons": "x::" * 5400,
    "spaces before colons": "a" + " " * 16_000 + "::b",
    "using without namespace": "using " * 2700,
}


@pytest.mark.parametrize("name", list(_HOSTILE_POWERSHELL_TEXT))
def test_the_powershell_token_patterns_scan_in_linear_time(name: str) -> None:
    from agentos.permission_modes_windows import _PS_RUNS_BUILT_TEXT

    text = _HOSTILE_POWERSHELL_TEXT[name][:16_000]
    best = float("inf")
    for _ in range(3):
        started = time.thread_time()
        _PS_RUNS_BUILT_TEXT.search(text)
        best = min(best, time.thread_time() - started)
    assert best < 0.04, (name, best)


# R3-2: PowerShell's other spellings of the forms already asked about. Tokens
# are matched, not call shapes.

ROUND_THREE_POWERSHELL: dict[str, tuple[str, ...]] = {
    "a script block from text, by any name": (
        "$s=[System.Management.Automation.ScriptBlock]::Create('Remove-Item d -Recurse');"
        " 1 | Where-Object $s",
        "$s=[System.Management.Automation.ScriptBlock]::Create('Remove-Item d -Recurse');"
        " 1 | Sort-Object $s",
        "$s=[System.Management.Automation.ScriptBlock]::Create('Remove-Item d -Recurse');"
        " $s.InvokeReturnAsIs()",
        "$s=[System.Management.Automation.ScriptBlock]::Create('Remove-Item d -Recurse');"
        " 1 | Select-Object @{n='x';e=$s}",
        "$s=[scriptblock] ::Create('Remove-Item d -Recurse'); 1 | Where-Object $s",
        "$s=([type]'scriptblock')::Create('Remove-Item d -Recurse'); 1 | Where-Object $s",
        "$s=[System.Management.Automation.ScriptBlock]::Create('ri d -r');"
        " Register-EngineEvent PowerShell.Exiting -Action $s",
        "New-Module -ScriptBlock ([System.Management.Automation.ScriptBlock]::Create('ri d -r'))",
    ),
    "a process, however its type is reached": (
        "$t=[Diagnostics.Process]; $t::Start('cmd','/c rd /s /q d')",
        "$p=[Activator]::CreateInstance([Diagnostics.Process]); $p.StartInfo.FileName='cmd';"
        " $p.StartInfo.Arguments='/c rd /s /q d'; $p.Start()",
        "$p=[Diagnostics.Process]@{StartInfo=@{FileName='cmd';Arguments='/c rd /s /q d'}};"
        " $p.Start()",
        "$p=New-Object -TypeName ('Diagnostics.'+'Process'); $p.StartInfo.FileName='cmd';"
        " $p.StartInfo.Arguments='/c rd /s /q d'; $p.Start()",
        "$n='System.Diagnostics.Process'; $p=New-Object $n; $p.StartInfo.FileName='cmd';"
        " $p.StartInfo.Arguments='/c rd /s /q d'; $p.Start()",
        "$n='Diagnostics.Pro'+'cess'; $p=New-Object -Strict -TypeName $n; $p.Start()",
        "[System.Diagnostics.Process, System.Diagnostics.Process, Version=8.0.0.0]::Start("
        "'cmd','/c rd /s /q d')",
        "([type]'System.Diagnostics.Process')::Start('cmd','/c rd /s /q d')",
        "[Type]::GetType('System.Diagnostics.Process')::Start('cmd','/c rd /s /q d')",
    ),
    "text handed to a runspace": (
        "$p=[PowerShell]::Create().AddScript('Remove-Item d -Recurse'); $h=$p.BeginInvoke();"
        " $p.EndInvoke($h)",
        "[PowerShell]::Create().AddScript('Remove-Item d -Recurse').InvokeAsync().Wait()",
        "$r=[runspacefactory]::CreateRunspace(); $r.Open();"
        " $q=$r.CreatePipeline('Remove-Item d -Recurse'); $q.InvokeAsync()",
    ),
    "a function or alias from text": (
        "$ExecutionContext.InvokeProvider.Item.Set(('fun'+'ction:x'),'Remove-Item d -Recurse'); x",
        "Set-Location ('fun'+'ction:'); New-Item -Name x -Value 'Remove-Item d -Recurse'; c:; x",
        "cd ('ali'+'as:'); ni x -Value Remove-Item; c:; x d -Recurse",
        "Set-Content ('fun'+'ction:x') 'Remove-Item d -Recurse'; x",
        "Set-Content -Path ('ali'+'as:x') -Value Remove-Item; x d -Recurse",
    ),
    "COM launchers": (
        "(New-Object -ComObject WScript.Shell).Run('cmd /c rd /s /q d')",
        "(New-Object -ComObject WScript.Shell).Run('cm'+'d /c r'+'d /s /q d')",
        "(New-Object -ComObject Shell.Application).ShellExecute('cmd','/c rd /s /q d')",
        "(New-Object -ComObject Shell.Application).ShellExecute('cmd','/c r'+'d /s /q d')",
        "$w=New-Object -ComObject WScript.Shell; $w.Exec('cmd /c r'+'d /s /q d')",
        "$c=('WScr'+'ipt.Sh'+'ell'); (New-Object -Strict -ComObject $c).Run('cmd')",
    ),
    # R3-5: ``ProcessStartInfo`` is the only token in this row.
    "process start info": ("$i=[System.Diagnostics.ProcessStartInfo]::new('cmd','/c rd /s /q d')",),
}


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "code", [code for rows in ROUND_THREE_POWERSHELL.values() for code in rows]
)
def test_a_powershell_form_the_third_review_found_asks(code: str) -> None:
    command = _wrapped(code)
    assert irreversible_rule(command) is not None, code
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "code",
    [
        "[Diagnostics.Process]::GetCurrentProcess().Id",
        "[System.Diagnostics.Process]::GetProcesses() | Select-Object -First 1",
        "Get-ChildItem -Recurse | Select-Object Name",
        "cmd /c echo me@example.com",
        "Add-Type -AssemblyName System.Windows.Forms",
        "New-Object System.Net.WebClient",
        "New-Object PSObject -Property @{a=1}",
        "Set-Content -Path out.txt -Value hello",
        "Set-Location C:\\proj; Get-ChildItem",
        "Invoke-WebRequest https://example.com -OutFile x.html",
    ],
)
def test_the_plain_forms_of_the_third_powershell_rows_do_not_ask(code: str) -> None:
    assert irreversible_rule(_wrapped(code)) is None, code


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_before_a_process_started_by_a_type_in_a_variable(
    workspace: Path,
) -> None:
    command = _wrapped("$t=[Diagnostics.Process]; $t::Start('cmd','/c rd /s /q build')")
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()


# R3-3: a Windows shell nested in quoted arguments past the reading depth.

_NESTING_WRAPPERS = ("su -c {} me", "script -qc {} /dev/null", "tmux new -d {}", "watch -n1 {}",
                     "sg grp -c {}")  # fmt: skip


def _nested(line: str, depth: int) -> str:
    for wrapper in _NESTING_WRAPPERS[:depth]:
        line = wrapper.format(shlex.quote(line))
    return line


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("depth", [1, 2, 3, 4, 5])
def test_a_windows_shell_nested_in_quoted_arguments_asks_at_any_depth(depth: int) -> None:
    command = _nested("cmd.exe /c rd /s /q C:\\proj", depth)
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("depth", [4, 5])
def test_a_deeply_nested_windows_shell_through_wsl_asks(depth: int) -> None:
    command = "wsl " + _nested("cmd.exe /c rd /s /q C:\\proj", depth)
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("depth", [4, 5])
def test_deeply_nested_text_without_a_windows_shell_keeps_its_class(depth: int) -> None:
    command = _nested("ls -la", depth)
    assert irreversible_rule(command) is None, command


# R3-4: on a Windows host, cmd.exe's text filters run no shell they name.

WINDOWS_TEXT_FILTER_LINES: tuple[str, ...] = (
    "git status | findstr cmd",
    "dir /s /b | findstr cmd",
    'dir | find "cmd"',
    "sc query | findstr cmd",
    "type log.txt | sort | findstr cmd",
    "echo cmd | clip",
    "git log | more",
)


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("command", WINDOWS_TEXT_FILTER_LINES)
def test_a_windows_text_filter_naming_a_shell_keeps_its_class(command: str) -> None:
    assert irreversible_rule(command) is None, command


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        "bash -c \"find . -exec cmd.exe /c rd /s /q C:\\proj ';'\"",
        "wsl find . -exec cmd.exe /c rd /s /q C:\\proj ;",
        "tasklist | findstr powershell & rd /s /q C:\\proj",
    ],
)
def test_posix_find_under_a_windows_host_still_runs_what_it_names(command: str) -> None:
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("posix_host")
def test_posix_find_still_runs_the_windows_shell_it_names() -> None:
    assert irreversible_rule("find . -exec cmd.exe /c rd /s /q C:\\proj \\;") is not None


# R3-5: the env step keeps a stricter class, and the invocation loop stops early.

#: Lines whose env surely takes the env step to its raised class.
_ENV_RAISES: tuple[tuple[str, dict[str, str]], ...] = (
    ("echo %X%", {"X": "x & rd /s /q build"}),
    ("echo %X:~0%", {"X": "a^"}),
    ("echo cmd %" + ":" * 20_000, {"X": "1"}),
)


@pytest.mark.usefixtures("windows_host", "workspace")
@pytest.mark.parametrize("action", list(ActionClass))
@pytest.mark.parametrize(("command", "env"), _ENV_RAISES)
def test_the_env_step_raises_to_irreversible_and_keeps_a_stricter_class(
    command: str, env: dict[str, str], action: ActionClass
) -> None:
    after = shell._cmd_env_action(command, env, action)

    assert _no_more_lenient(after, action), (command, action, after)
    if action in (ActionClass.SECRET, ActionClass.PROTECTED, ActionClass.MONEY):
        assert after is action, (command, action, after)
    else:
        assert after is ActionClass.IRREVERSIBLE, (command, action, after)


@pytest.mark.usefixtures("posix_host")
def test_the_invocations_stop_once_one_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos import permission_modes_windows

    lines: list[str] = []
    read_cmd = permission_modes_windows._read_cmd

    def counted(text: str, depth: int, reading: object, *, fed: bool = False) -> str:
        if depth == 0:
            lines.append(text)
        return read_cmd(text, depth, reading, fed=fed)  # type: ignore[arg-type]

    monkeypatch.setattr(permission_modes_windows, "_read_cmd", counted)
    line = "cmd.exe /c rd /s /q C:\\proj ; " + "cmd.exe /c dir ; " * 30

    assert irreversible_rule(line) is not None
    assert len(lines) <= 2, lines


# R4-1: the same families through a type made at run time, a namespace the
# line sets, a drive it makes, and other COM routes.

ROUND_FOUR_POWERSHELL: dict[str, tuple[str, ...]] = {
    "a script block through a type made at run time": (
        "$s={}.GetType()::Create('Remove-Item d -Recurse'); 1 | Where-Object $s",
        "$t={}.GetType(); $s=$t::Create('Remove-Item d -Recurse'); 1 | Where-Object $s",
        "$s=[psobject].Assembly.GetType('System.Management.Automation.Script'+'Block')"
        "::Create('Remove-Item d -Recurse'); 1 | Sort-Object $s",
    ),
    "a process through a type made at run time": (
        "(Get-Process -Id $PID).GetType()::Start('cmd','/c rd /s /q d')",
        "[Diagnostics.Process]::GetCurrentProcess().GetType()::Start('cmd','/c rd /s /q d')",
        "[System.Diagnostics.Process]::GetProcesses()[0].GetType()::Start('cmd','/c rd /s /q d')",
        "('Diagnostics.Pro'+'cess' -as [type])::Start('cmd','/c rd /s /q d')",
        "Get-Process -Id $PID | ForEach-Object { $_.GetType()::Start('cmd','/c rd /s /q d') }",
    ),
    "a process by a namespace the line sets": (
        "using namespace System.Diagnostics\n$p=[Process]@{}; $p.StartInfo.FileName='cmd';"
        " $p.StartInfo.Arguments='/c rd /s /q d'; $p.Start()",
        "using namespace System.Diagnostics\n$p=New-Object Process; $p.StartInfo.FileName='cmd';"
        " $p.StartInfo.Arguments='/c rd /s /q d'; $p.Start()",
    ),
    "a function or alias drive under another name": (
        "New-PSDrive -Name q -PSProvider Function -Root '' | Out-Null;"
        " New-Item q:\\x -Value 'Remove-Item d -Recurse'; x",
        "New-PSDrive -Name q -PSProvider Alias -Root '' | Out-Null;"
        " New-Item q:\\gd -Value Remove-Item; gd d -Recurse",
        "ndr q Function '' | Out-Null; New-Item q:\\x -Value 'Remove-Item d -Recurse'; x",
        "mount q Alias '' | Out-Null; New-Item q:\\gd -Value Remove-Item; gd d -Recurse",
    ),
    "COM launchers by another class or route": (
        "(New-Object -ComObject MMC20.Application).Document.ActiveView.ExecuteShellCommand("
        "'cmd',$null,'/c rd /s /q d','7')",
        "$o=[Runtime.InteropServices.Marshal]::BindToMoniker("
        "'new:72C24DD5-D70A-438B-8A42-98424B88AFB8'); $o.Run('cmd /c rd /s /q d')",
        "$o=[System.Runtime.InteropServices.Marshal]::GetActiveObject('MMC20.Application');"
        " $o.Document.ActiveView.ExecuteShellCommand('cmd',$null,'/c rd /s /q d','7')",
        "(New-Object -c MMC20.Application).Document.ActiveView.ExecuteShellCommand("
        "'cmd',$null,'/c rd /s /q d','7')",
        "(New-Object -co MMC20.Application).Document.ActiveView.ExecuteShellCommand("
        "'cmd',$null,'/c rd /s /q d','7')",
        "(New-Object -ComO:MMC20.Application).Document.ActiveView.ExecuteShellCommand("
        "'cmd',$null,'/c rd /s /q d','7')",
    ),
}


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize("code", [code for rows in ROUND_FOUR_POWERSHELL.values() for code in rows])
def test_a_powershell_form_the_fourth_review_found_asks(code: str) -> None:
    # Encoded, so no deletion word is in the line's own text.
    command = _wrapped(code)
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "code",
    [
        "(Get-Item .).GetType().FullName",
        "[math]::Round(2.5)",
        "[System.IO.Path]::Combine('a','b')",
        "Get-Process | Sort-Object CPU -Descending | Select-Object -First 5",
        "Get-PSDrive",
        "New-Object System.Text.StringBuilder",
        "New-Object -TypeName System.Collections.Generic.List[string]",
        "[Diagnostics.Process]::GetCurrentProcess().Id",
    ],
)
def test_the_plain_forms_of_the_fourth_powershell_rows_do_not_ask(code: str) -> None:
    assert irreversible_rule(_wrapped(code)) is None, code


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "code",
    [
        "using namespace System.Text\n[StringBuilder]::new('x').ToString()",
        "(New-Object -ComObject Excel.Application).Version",
    ],
)
def test_a_namespace_or_any_com_class_asks_as_disclosed(code: str) -> None:
    # The owner cost of R4-1: a ``using namespace`` line, and any COM class.
    assert irreversible_rule(_wrapped(code)) is not None, code


@pytest.mark.usefixtures("windows_host")
async def test_auto_asks_before_a_process_started_by_a_type_made_at_run_time(
    workspace: Path,
) -> None:
    command = _wrapped("(Get-Process -Id $PID).GetType()::Start('cmd','/c echo hi')")
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out


# R4-2: GNU ``find`` (Git's or MSYS's) on a Windows host runs what ``-exec`` names.


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    [
        'find . -name x -exec cmd /c "rd /s /q C:\\proj" ;',
        'find . -maxdepth 0 -exec cmd //c "rd /s /q C:\\proj" ;',
        'set MSYS_NO_PATHCONV=1&& find . -maxdepth 0 -exec cmd /c "rd /s /q C:\\proj" ;',
        'find . -maxdepth 0 -execdir cmd.exe /c "rd /s /q C:\\proj" ;',
        '"C:\\Program Files\\Git\\usr\\bin\\find.exe" . -exec cmd /c "rd /s /q C:\\proj" ;',
        'find . -ok cmd /c "rd /s /q C:\\proj" ;',
        'find . -okdir cmd /c "rd /s /q C:\\proj" ;',
    ],
)
def test_gnu_find_running_a_windows_shell_on_a_windows_host_asks(command: str) -> None:
    assert irreversible_rule(command) is not None, command


@pytest.mark.usefixtures("windows_host")
@pytest.mark.parametrize(
    "command",
    ['type log.txt | find /i "cmd"', 'find /c "powershell" build.log', "find . -name cmd"],
)
def test_windows_find_naming_a_shell_keeps_its_class(command: str) -> None:
    assert irreversible_rule(command) is None, command


# Merge with the ``find -exec`` reading: a command line handed to a program
# the reader does not know is read up to where it stops being readable (a
# ``find -exec`` with no ``;`` of its own), and a Windows shell named in it,
# before or after that point, still asks.

STOPS_BEFORE_ITS_END_ON_A_POSIX_HOST: tuple[str, ...] = (
    "su -c 'find . -exec cmd.exe /c \"rd /s /q C:\\proj\"' me",
    "su -c 'find . -exec cmd.exe /c \"rd /s /q C:\\proj\" ;' me",
    "watch -n1 'find . -exec cmd /c del C:\\proj\\a'",
    "su -c 'find . -exec echo {} ; cmd.exe /c rd /s /q C:\\proj' me",
    "tmux new -d 'find . -exec ls ; pwsh -c Remove-Item C:\\proj -Recurse'",
)


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("command", STOPS_BEFORE_ITS_END_ON_A_POSIX_HOST)
def test_a_windows_shell_in_a_command_line_read_only_in_part_asks(command: str) -> None:
    assert irreversible_rule(command) is not None, command
    assert classify_command(command, warned=False, mode=AUTO) is ActionClass.IRREVERSIBLE


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "command", ["su -c 'find . -exec ls ; echo done' me", "watch -n1 'find . -name x -print'"]
)
def test_a_command_line_read_only_in_part_without_a_windows_shell_keeps_its_class(
    command: str,
) -> None:
    assert irreversible_rule(command) is None, command


@pytest.mark.usefixtures("posix_host")
async def test_auto_asks_before_a_windows_shell_after_an_unended_find_through_the_shell_tool(
    workspace: Path,
) -> None:
    # No such wrapper on any host: run unasked, it would touch nothing.
    command = "agentos-no-such-wrapper -c 'find build -exec echo {} ; cmd.exe /c rd /s /q build'"
    out = await shell.exec_command(command, workdir=str(workspace))

    assert _status(out) == "approval_required", out
    assert (workspace / "build" / "out.o").exists()
