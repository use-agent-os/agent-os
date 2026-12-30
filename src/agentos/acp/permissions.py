"""Permission bridge: harness ``session/request_permission`` -> AgentOS policy.

The runtime calls :meth:`ApprovalQueuePermissionBridge.decide` for every
permission prompt a harness raises and answers it with the returned
:data:`~agentos.acp.types.PermissionDecision`. Static modes answer without a
human; ``ask`` puts the prompt on the operator approval queue (namespace
``"acp"``) and waits for the Web UI / desktop / RPC to resolve it. ``auto`` is
``approve-all`` except for what :func:`auto_asks` names (a command that cannot
be taken back, the harness changing its own mode), which is asked like ``ask``.

Semantics follow OpenClaw's ``extensions/acpx/src/harness-attempt.ts``
(MIT, see ``THIRD_PARTY_NOTICES.md``): never widen the operator's grant --
``allow_always`` is only ever returned under ``approve-all`` (and under ``auto``
for a prompt that is not a command) and only when the harness offers no
``allow_once`` -- and fail closed on timeout or error.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import unicodedata
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import structlog

from agentos.acp.policy import AcpConfig, is_unattended_ctx, unattended_fix_hint
from agentos.acp.registry import get_harness, normalize_agent_id
from agentos.acp.types import (
    PermissionDecision,
    PermissionOptionInfo,
    PermissionPromptUnavailableError,
    PermissionRequest,
)
from agentos.application.approval_denial import denial_message
from agentos.application.approval_events import MODE_SWITCH_PARAMS_KEY, NO_MODE_SWITCH_KEY
from agentos.permission_modes import is_irreversible_command
from agentos.util.bounded_registry import BoundedRegistry

if TYPE_CHECKING:
    from agentos.application.approval_queue import ApprovalQueue

log = structlog.get_logger(__name__)

ACP_APPROVAL_NAMESPACE = "acp"

#: Tool kinds ``approve-reads`` answers without asking (ACP ``ToolKind``).
READ_TOOL_KINDS = frozenset({"read", "search", "fetch", "think"})

#: Cap on the serialized ``raw_input`` shown to the operator.
RAW_INPUT_MAX_BYTES = 4096

_VERBS: dict[str, str] = {
    "read": "read",
    "edit": "edit",
    "delete": "delete",
    "move": "move",
    "search": "search",
    "execute": "run",
    "think": "think",
    "fetch": "fetch",
    "switch_mode": "switch mode",
}

_SECRET_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|authorization|auth|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)

#: ``interaction_mode`` resolver: given a session key, return
#: ``"interactive"``, ``"unattended"`` or ``None`` (unknown; fall through to
#: the next source).
SurfaceResolver = Callable[[str], str | None]


def agent_display_name(agent_id: str) -> str:
    harness = get_harness(agent_id)
    return harness.name if harness is not None else (agent_id or "Harness")


def acp_approval_title(agent_id: str, tool_kind: str | None, title: str) -> str:
    """``"<agent> wants to <kind>: <title>"`` -- the line the operator sees.

    *title* is the harness's, shaped by whoever wrote its task: it is kept to one
    line, without control or format characters (no line breaks, no bidi overrides).
    """
    verb = _VERBS.get(str(tool_kind or "").lower(), "use a tool")
    printable = "".join(
        " " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch
        for ch in str(title or "")
    )
    detail = " ".join(printable.split())
    if len(detail) > 200:
        detail = detail[:199] + "…"
    head = f"{agent_display_name(agent_id)} wants to {verb}"
    return f"{head}: {detail}" if detail else head


def _redact_value(value: Any, key: str | None = None) -> Any:
    from agentos.redact import redact_sensitive_text

    if key is not None and _SECRET_KEY.search(key) and isinstance(value, (str, int, float)):
        return "«redacted»"
    if isinstance(value, str):
        return redact_sensitive_text(value, force=True)
    if isinstance(value, dict):
        return {str(k): _redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(v) for v in value]
    return value


def redact_raw_input(raw_input: Any, *, max_bytes: int = RAW_INPUT_MAX_BYTES) -> Any:
    """Mask credentials in a harness tool input and cap its serialized size.

    Over-limit input becomes ``{"_truncated": True, "preview": <first bytes>}``
    so the queue row (and the Web UI) never carries an unbounded blob.
    """
    if raw_input is None:
        return None
    redacted = _redact_value(raw_input)
    try:
        text = json.dumps(redacted, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(redacted)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return redacted
    preview = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return {"_truncated": True, "bytes": len(encoded), "preview": preview}


def command_of(raw_input: Any) -> str:
    """The shell command in a harness ``execute`` input, as one string."""
    if not isinstance(raw_input, dict):
        return ""
    for key in ("command", "cmd", "argv", "commandLine"):
        value = raw_input.get(key)
        if isinstance(value, str) and value.strip():
            extra = raw_input.get("args")
            if isinstance(extra, list) and extra:
                return " ".join([value.strip(), *(str(a) for a in extra)])
            return value.strip()
        if isinstance(value, list) and value:
            return " ".join(str(part) for part in value)
    return ""


_COMMAND_KEYS = ("command", "cmd", "argv", "commandLine")

#: Characters that let a shell chain, pipe, redirect, background, substitute,
#: expand or continue onto another line. A command containing any of them --
#: quoted or not -- is never remembered and never matches a remembered grant.
_UNSAFE_COMMAND_CHARS = frozenset(";&|<>$`(){}\\\n\r") | (
    frozenset("%^!") if os.name == "nt" else frozenset()
)

#: Programs whose job is to run another command (shells, privilege and exec
#: wrappers, state-changing shell builtins). "Always" on one of them would
#: cover any command at all, so they are never remembered.
_COMMAND_RUNNERS = frozenset(
    {
        # shells
        "sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish", "csh", "tcsh",
        "busybox", "cmd", "powershell", "pwsh",
        # builtins that run, source or re-route commands
        ".", "source", "eval", "exec", "command", "builtin", "time", "coproc",
        "alias", "hash", "enable", "trap", "export", "declare", "typeset",
        "readonly", "local", "set", "unset", "shopt", "cd", "pushd", "popd",
        "umask", "ulimit",
        # exec / privilege wrappers
        "env", "sudo", "doas", "su", "runuser", "pkexec", "xargs", "nohup",
        "nice", "ionice", "timeout", "stdbuf", "setsid", "chroot", "unshare",
        "nsenter", "flock", "script", "watch", "strace", "ltrace", "taskset",
        "chrt", "caffeinate", "parallel",
    }
)  # fmt: skip

#: ``<shell> -c '<script>'`` argv that is unwrapped to its one inner command
#: (Codex sends ``["bash", "-lc", "git status"]``).
_WRAPPING_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_SHELL_SCRIPT_FLAGS = frozenset({"-c", "-lc", "-cl"})

#: Programs "Always allow" never covers, whatever their arguments: they
#: delete or overwrite data, or run whatever code they are handed (an
#: interpreter, a shell, a package runner, a build tool reading a file the
#: harness can edit, a container or cluster client, a downloader). Each run
#: goes back to the operator, and a grant remembered for one never matches.
#: Matched on the lower-cased basename with any ``.exe``/``.cmd``/``.bat``/
#: ``.ps1``/``.com`` suffix dropped (see :func:`_program_family`).
_ALWAYS_ASK_PROGRAMS = frozenset(
    {
        # delete or overwrite
        "rm", "rmdir", "unlink", "dd", "shred", "truncate", "wipefs", "mke2fs", "newfs",
        # interpreters
        "python", "py", "pyw", "pythonw", "pypy", "node", "nodejs", "deno", "bun", "bunx",
        "ruby", "irb", "perl", "php", "lua", "luajit", "rscript", "julia", "tclsh", "wish",
        "ts-node", "tsx", "osascript", "cscript", "wscript", "mshta", "wsl",
        # shells
        "sh", "bash", "zsh", "fish", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "nu",
        "elvish", "xonsh", "pwsh", "powershell", "powershell_ise", "cmd",
        # package runners, build tools, containers, clusters, downloaders
        "uvx", "npx", "pnpx", "make", "gmake", "nmake", "just", "docker", "docker-compose",
        "podman", "nerdctl", "kubectl", "curl", "wget",
    }
)  # fmt: skip

#: ``python3``, ``python3.12``, ``pythonw3``, ``pypy3``, ``mkfs.ext4``, ...
_ALWAYS_ASK_PROGRAM_PATTERN = re.compile(r"(?:python|pythonw|pypy)\d[\d.]*w?|mkfs(?:\..*)?")

#: Subcommands (anywhere in the argv, so a global flag in front of one does
#: not hide it) that make an otherwise rememberable program always ask: they
#: run a package, a script named in a file the harness can edit, or discard
#: work. ``git checkout`` always asks because ``git checkout <path>`` (or
#: ``--``, ``.``) discards changes and a path cannot be told from a branch.
_ALWAYS_ASK_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "uv": frozenset({"run"}),  # uv run, uv tool run
    "pipx": frozenset({"run"}),
    "poetry": frozenset({"run"}),
    "pdm": frozenset({"run"}),
    "hatch": frozenset({"run"}),
    "pixi": frozenset({"run"}),
    "conda": frozenset({"run"}),
    "npm": frozenset(
        {
            "exec",
            "x",
            "run",
            "run-script",
            "rum",
            "urn",
            "test",
            "t",
            "tst",
            "start",
            "stop",
            "restart",
            "explore",
            "create",
            "init",
        }
    ),  # fmt: skip
    "pnpm": frozenset({"dlx", "exec", "run", "test", "t", "start", "create"}),
    "yarn": frozenset({"dlx", "exec", "run", "test", "start", "create", "node"}),
    "cargo": frozenset({"run", "r"}),
    "go": frozenset({"run", "generate"}),
    "git": frozenset(
        {"push", "reset", "clean", "checkout", "restore", "rm", "filter-branch", "update-ref"}
    ),
}

#: ``git`` global options that run or redirect to other code (``-c
#: alias.x=!cmd``, ``-c core.sshCommand=...``).
_GIT_CODE_OPTIONS = ("-c", "--config-env", "--exec-path")

#: ``find`` actions that delete, run a command or write a file.
_FIND_ACTIONS = frozenset(
    {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
)

_RECURSIVE_OWNERSHIP = frozenset({"chmod", "chown", "chgrp"})
_SHORT_RECURSIVE_FLAG = re.compile(r"-[A-Za-z]*R[A-Za-z]*")

#: Executable suffixes dropped before matching a program family, on every OS
#: (a Windows ``python.exe`` and a POSIX ``python`` are the same family).
_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".ps1", ".com")

_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SUBCOMMAND = re.compile(r"[A-Za-z][\w.:-]*")


def _is_safe_command_text(text: str) -> bool:
    return not any(
        ch in _UNSAFE_COMMAND_CHARS or (ch != "\t" and (ord(ch) < 0x20 or ord(ch) == 0x7F))
        for ch in text
    )


def _split_simple_command(text: str) -> list[str] | None:
    """argv of one simple shell command, or ``None`` (fail closed).

    ``None`` for anything a shell could turn into more than one program run:
    control operators, pipes, redirections, substitutions, expansions, line
    continuations, unbalanced quotes.
    """
    text = text.strip()
    if not text or not _is_safe_command_text(text):
        return None
    try:
        tokens = shlex.split(text, posix=True)
    except ValueError:
        return None
    return tokens or None


def _program_name(path: str) -> str:
    name = os.path.basename(path).lower()
    if os.name == "nt":
        stem, ext = os.path.splitext(name)
        if ext in {e.lower() for e in os.environ.get("PATHEXT", ".EXE").split(os.pathsep) if e}:
            return stem
    return name


def _is_executable_file(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _resolve_program(token: str) -> str | None:
    """Absolute path of the program a shell would run for ``token``.

    Absolute paths are taken as given; bare names are looked up on the
    absolute ``PATH`` entries only (an empty or ``.`` entry would search the
    current directory). Relative paths and unresolvable names give ``None``.

    The path is ``os.path.normcase``-d: on Windows, ``git`` (found as
    ``git`` + a ``PATHEXT`` entry such as ``.EXE``) and ``C:/bin/git.exe``
    name the same file and must give the same remembered key. On POSIX
    ``normcase`` is the identity.
    """
    if not token or any(ch.isspace() or ch in "*?[]~" for ch in token):
        return None
    has_sep = "/" in token or os.sep in token or bool(os.altsep and os.altsep in token)
    if has_sep:
        if not os.path.isabs(token):
            return None
        candidate = os.path.normpath(token)
        return os.path.normcase(candidate) if _is_executable_file(candidate) else None
    names = [token]
    if os.name == "nt":
        names += [token + ext for ext in os.environ.get("PATHEXT", ".EXE").split(os.pathsep) if ext]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        for name in names:
            candidate = os.path.normpath(os.path.join(entry, name))
            if _is_executable_file(candidate):
                return os.path.normcase(candidate)
    return None


def _program_family(path: str) -> str:
    """Lower-cased basename of ``path`` without an executable suffix."""
    name = os.path.normcase(os.path.basename(path)).lower()
    for suffix in _PROGRAM_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def _always_asks(program: str, args: list[str]) -> bool:
    """Whether "Always allow" may never cover running ``program`` with ``args``.

    ``program`` is the resolved path. Its own name and the name of the file
    it links to are both checked, so a ``python3`` symlink named ``ls`` is
    still Python. (``busybox`` is not in the list: its applets are links to
    it and act as the name they are called by; the bare ``busybox`` is a
    command runner.)
    """
    names = {_program_family(program), _program_family(os.path.realpath(program))}
    for name in names:
        if name in _ALWAYS_ASK_PROGRAMS or _ALWAYS_ASK_PROGRAM_PATTERN.fullmatch(name):
            return True
        if not _ALWAYS_ASK_SUBCOMMANDS.get(name, frozenset()).isdisjoint(args):
            return True
        if name in _RECURSIVE_OWNERSHIP and any(
            a == "--recursive" or _SHORT_RECURSIVE_FLAG.fullmatch(a) for a in args
        ):
            return True
        if name == "find" and not _FIND_ACTIONS.isdisjoint(args):
            return True
        if name == "git" and _git_always_asks(args):
            return True
    return False


def _git_always_asks(args: list[str]) -> bool:
    if any(a == opt or a.startswith(f"{opt}=") for a in args for opt in _GIT_CODE_OPTIONS):
        return True
    if "switch" in args and not {"-f", "--force", "--discard-changes"}.isdisjoint(args):
        return True
    return "stash" in args and not {"drop", "clear"}.isdisjoint(args)


def _argv_prefix(argv: list[str], *, unwrap_shell: bool = True) -> str | None:
    """``"<resolved program> [<subcommand>]"`` for one argv, or ``None``."""
    if not argv or not all(isinstance(a, str) and _is_safe_command_text(a) for a in argv):
        return None
    if _ENV_ASSIGNMENT.match(argv[0]):
        return None
    program = _resolve_program(argv[0])
    if program is None:
        return None
    name = _program_name(program)
    if (
        unwrap_shell
        and name in _WRAPPING_SHELLS
        and len(argv) == 3
        and argv[1] in _SHELL_SCRIPT_FLAGS
    ):
        inner = _split_simple_command(argv[2])
        inner_prefix = _argv_prefix(inner, unwrap_shell=False) if inner else None
        return f"{program} {argv[1]} {inner_prefix}" if inner_prefix else None
    if name in _COMMAND_RUNNERS or _always_asks(program, argv[1:]):
        return None
    if len(argv) > 1 and _SUBCOMMAND.fullmatch(argv[1]):
        return f"{program} {argv[1]}"
    return program


def command_prefix(command: str) -> str | None:
    """Resolved program plus subcommand, the unit an "always" covers.

    ``git status --short`` remembers ``/usr/bin/git status``; ``ls -la``
    remembers ``/bin/ls``. The second token is kept only when it looks like a
    subcommand (no flag, no path).

    ``None`` -- never remember, never match -- unless ``command`` is one
    simple command whose program resolves to an absolute path: no control
    operator, pipe, redirection, substitution, newline or ``VAR=`` prefix, no
    relative program path, no shell or exec wrapper, it parses, and it is not
    a program (or subcommand) that always asks: ``rm``, ``dd``, an
    interpreter, ``npx``/``uvx``/``uv run``, ``make``, ``docker``, ``curl``,
    ``git push``/``reset``/``clean``/``checkout``/``restore``, ``chmod -R``,
    ... (``_ALWAYS_ASK_PROGRAMS``, ``_ALWAYS_ASK_SUBCOMMANDS``).
    """
    argv = _split_simple_command(command)
    return _argv_prefix(argv) if argv else None


def _execute_argv(raw_input: Any, title: str) -> list[str] | None:
    """argv of the command a harness ``execute`` prompt will run, or ``None``.

    Read from ``raw_input`` (what the harness executes); the display title is
    used only when the harness sent no input at all. Ambiguous input (two
    command keys, non-string parts) gives ``None``.
    """
    if raw_input is None or raw_input == {}:
        return _split_simple_command(title or "")
    if not isinstance(raw_input, dict):
        return None
    present = [raw_input[k] for k in _COMMAND_KEYS if k in raw_input]
    if len(present) != 1:
        return None
    value = present[0]
    if isinstance(value, str):
        argv = _split_simple_command(value)
    elif isinstance(value, list) and value and all(isinstance(p, str) for p in value):
        argv = list(value)
    else:
        return None
    if argv is None:
        return None
    extra = raw_input.get("args")
    if extra is not None and extra != []:
        if not isinstance(extra, list) or not all(isinstance(a, str) for a in extra):
            return None
        argv += extra
    return argv


def _has_command(raw_input: Any) -> bool:
    return isinstance(raw_input, dict) and any(k in raw_input for k in _COMMAND_KEYS)


def _strings_of(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings_of(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings_of(item)]
    return []


def auto_asks(request: PermissionRequest) -> str | None:
    """Why ``auto`` asks a person about *request*, or ``None`` when it answers it.

    ``auto`` is what a turn's own tools do in Auto: edits, reads and ordinary
    commands run, and a command that cannot be taken back is asked about
    (``agentos.permission_modes.is_irreversible_command``: ``rm``, a force push,
    ``git reset --hard``, ``curl ... | sh``, SQL that drops data, a command too
    long to read, ...). The command is read from the harness's input, in whatever
    shape it came, and from the title it shows; an ``execute`` prompt with neither
    is asked about. A harness changing its own session mode is asked about too:
    a mode that stops it asking would take every later command past this check.
    """
    kind = str(request.tool_kind or "other").lower()
    if kind == "switch_mode":
        return "switch_mode"
    if kind != "execute" and not _has_command(request.raw_input):
        return None
    texts = [command_of(request.raw_input), str(request.title or "")]
    if not texts[0]:
        # No command under a key we know: read every string the harness sent.
        texts += _strings_of(request.raw_input)
    texts = [text for text in texts if text.strip()]
    if not texts:
        return "unreadable_command"
    return "irreversible_command" if any(map(is_irreversible_command, texts)) else None


def remember_key(request: PermissionRequest) -> tuple[str, str] | None:
    """``(tool_kind, prefix)`` for the per-session "always" memory.

    ``execute`` prompts (and ``other`` prompts that carry a shell command) are
    remembered per :func:`command_prefix`; any other kind is remembered for
    the whole kind (the harness's own "allow edits this session"
    granularity) -- except an ``other`` prompt with no command input whose
    title names a program that always asks. ``None`` means the prompt can be
    neither remembered nor answered from memory.
    """
    kind = str(request.tool_kind or "other").lower()
    if kind == "execute" or (kind == "other" and _has_command(request.raw_input)):
        argv = _execute_argv(request.raw_input, request.title)
        prefix = _argv_prefix(argv) if argv else None
        return (kind, prefix) if prefix else None
    if kind == "other" and _title_always_asks(request.title):
        return None
    return kind, ""


def _title_always_asks(title: str) -> bool:
    """Whether a display title reads as a command that always asks.

    Split on whitespace, not parsed: a title that chains or pipes more
    commands is still caught by the program it starts with.
    """
    words = str(title or "").split()
    program = _resolve_program(words[0]) if words else None
    return program is not None and (
        _program_name(program) in _COMMAND_RUNNERS or _always_asks(program, words[1:])
    )


def _pick(options: list[PermissionOptionInfo], *kinds: str) -> PermissionDecision | None:
    offered = {o.kind for o in options}
    if not options:
        # The harness listed no options; let the runtime map the bare kind.
        return kinds[0]  # type: ignore[return-value]
    for kind in kinds:
        if kind in offered:
            return kind  # type: ignore[return-value]
    return None


def allow_decision(
    options: list[PermissionOptionInfo], *, allow_always_fallback: bool = False
) -> PermissionDecision:
    """``allow_once``; ``allow_always`` only as an explicit fallback; else reject.

    OpenClaw rule: never widen a once-grant into an always-grant. Without a
    usable allow option the prompt is rejected rather than over-granted.
    """
    kinds = ("allow_once", "allow_always") if allow_always_fallback else ("allow_once",)
    picked = _pick(options, *kinds)
    return picked if picked is not None else reject_decision(options)


def reject_decision(options: list[PermissionOptionInfo]) -> PermissionDecision:
    picked = _pick(options, "reject_once", "reject_always")
    return picked if picked is not None else "cancel"


#: Modes that ask a person about ordinary edits and commands: the ones your
#: answer "Allow and switch to Auto" loosens for the rest of a harness turn.
_SWITCHABLE_MODES = frozenset({"ask", "approve-reads"})


class ApprovalQueuePermissionBridge:
    """:class:`~agentos.acp.types.PermissionBridge` over ``ApprovalQueue``.

    ``permission_mode`` (default: ``config.permission_mode``) is the mode for
    every session this bridge serves; :meth:`bind_session` overrides it per
    session (the spawn's effective mode) and records whether an operator can
    answer prompts for that session. The runtime holds one bridge and calls
    :meth:`decide` from its ACP client callback.
    """

    def __init__(
        self,
        config: AcpConfig,
        *,
        queue: ApprovalQueue | Callable[[], ApprovalQueue] | None = None,
        permission_mode: str | None = None,
        surface: SurfaceResolver | None = None,
    ) -> None:
        self._config = config
        self._queue_source = queue
        self._mode = permission_mode
        self._surface = surface
        self._session_modes: BoundedRegistry[str, str] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._session_modes",
            session_of=lambda key, _value: key,
        )
        self._session_surfaces: BoundedRegistry[str, str] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._session_surfaces",
            session_of=lambda key, _value: key,
        )
        self._remembered: BoundedRegistry[str, set[tuple[str, str]]] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._remembered",
            session_of=lambda key, _value: key,
        )
        #: harness sessions whose unanswerable prompts are rejected, whatever
        #: ``non_interactive_permissions`` says (a scheduled job's harness).
        self._reject_unanswered: BoundedRegistry[str, bool] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._reject_unanswered",
            session_of=lambda key, _value: key,
        )
        #: harness session -> (the AgentOS agent that spawned it, its session).
        self._requesters: BoundedRegistry[str, tuple[str, str]] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._requesters",
            session_of=lambda key, _value: key,
        )
        #: harness sessions whose running turn you answered "Allow and switch to
        #: Auto" in: an asking mode reads as ``auto`` (:meth:`mode_for`) until
        #: the next turn binds the session.
        self._auto_switched: BoundedRegistry[str, bool] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._auto_switched",
            session_of=lambda key, _value: key,
        )
        #: harness sessions whose turn an answer may not switch to ``auto`` (a
        #: capped turn, a scheduled job's fixed mode): their prompts say so.
        self._no_mode_switch: BoundedRegistry[str, bool] = BoundedRegistry(
            name="ApprovalQueuePermissionBridge._no_mode_switch",
            session_of=lambda key, _value: key,
        )

    # ------------------------------------------------------------------
    # session bookkeeping
    # ------------------------------------------------------------------

    def bind_session(
        self,
        session_key: str,
        *,
        permission_mode: str | None = None,
        interactive: bool | None = None,
        requester_ctx: Any = None,
        requested_by: tuple[str, str] | None = None,
        reject_unanswered: bool = False,
        mode_switch: bool = True,
    ) -> None:
        """Record a session's effective mode and whether a human can answer.

        Pass the spawning turn's ``ToolContext`` as ``requester_ctx``: an
        ``UNATTENDED`` interaction mode (cron, channel automation) marks the
        session as having no operator, exactly as ``tools/builtin/shell.py``
        decides it for exec approvals. ``interactive`` overrides that (a
        subagent in a chain you started yourself). ``requested_by`` is the
        ``(agent id, session key)`` that spawned it, named in its prompts; each
        bind sets it anew, so a turn without one names nobody.
        ``reject_unanswered`` is for a scheduled job's harness: a prompt its
        fixed mode does not approve is rejected (the harness goes on without
        that edit or command) instead of failing the turn. Each bind sets it
        anew, so a later turn outside the job's run does not keep it.
        ``mode_switch`` is whether your answer "Allow and switch to Auto" may
        run the rest of this turn under ``auto`` (:meth:`switch_to_auto`):
        ``False`` for a turn whose mode something other than the config holds
        down (a locked browser chat's cap, a scheduled job's fixed mode). A
        switch made in an earlier turn ends here: every turn is bound by its
        own route.
        """
        if reject_unanswered:
            self._reject_unanswered[session_key] = True
        else:
            self._reject_unanswered.pop(session_key, None)
        self._auto_switched.pop(session_key, None)
        if mode_switch and not reject_unanswered:
            self._no_mode_switch.pop(session_key, None)
        else:
            self._no_mode_switch[session_key] = True
        if permission_mode:
            self._session_modes[session_key] = permission_mode
        if requested_by is not None:
            self._requesters[session_key] = requested_by
        else:
            self._requesters.pop(session_key, None)
        if interactive is None and requester_ctx is not None:
            interactive = not is_unattended_ctx(requester_ctx)
        if interactive is not None:
            self._session_surfaces[session_key] = "interactive" if interactive else "unattended"

    def forget_session(self, session_key: str) -> None:
        """Drop everything held for a closed session (mode, surface, grants)."""
        self._session_modes.pop(session_key, None)
        self._session_surfaces.pop(session_key, None)
        self._remembered.pop(session_key, None)
        self._requesters.pop(session_key, None)
        self._reject_unanswered.pop(session_key, None)
        self._auto_switched.pop(session_key, None)
        self._no_mode_switch.pop(session_key, None)

    def remembered(self, session_key: str) -> set[tuple[str, str]]:
        return set(self._remembered.get(session_key) or ())

    def remember(self, request: PermissionRequest) -> None:
        key = remember_key(request)
        if key is None:
            log.info(
                "acp.permission.not_remembered",
                session_key=request.session_key,
                agent_id=request.agent_id,
                tool_kind=request.tool_kind,
                tool_call_id=request.tool_call_id,
            )
            return
        grants = set(self._remembered.get(request.session_key) or ())
        grants.add(key)
        self._remembered[request.session_key] = grants

    def mode_for(self, session_key: str) -> str:
        mode = self._session_modes.get(session_key) or self._mode or self._config.permission_mode
        if mode in _SWITCHABLE_MODES and self._auto_switched.get(session_key):
            return "auto"
        return mode

    def can_switch_to_auto(self, session_key: str) -> bool:
        """Whether "Allow and switch to Auto" would change this session's turn.

        Only a mode that asks about ordinary work can be switched (``ask``,
        ``approve-reads``): ``auto`` already asks only about what cannot be
        taken back, and nothing else asks. Never a turn bound with
        ``mode_switch=False`` (:meth:`bind_session`).
        """
        if self._no_mode_switch.get(session_key):
            return False
        return self.mode_for(session_key) in _SWITCHABLE_MODES

    def switch_to_auto(self, request: PermissionRequest) -> bool:
        """Run the rest of the session's turn under ``auto``; ``False`` when it may not.

        Your answer "Allow and switch to Auto" to one of its prompts. From the
        next prompt on, the bridge answers as ``auto`` does: ordinary edits and
        commands are allowed, a command that cannot be taken back still asks.
        Only this harness session, and only until its next turn is bound.
        """
        if not self.can_switch_to_auto(request.session_key):
            return False
        self._auto_switched[request.session_key] = True
        log.info(
            "acp.permission.switched_to_auto",
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_call_id=request.tool_call_id,
        )
        return True

    def _queue(self) -> ApprovalQueue:
        source = self._queue_source
        if source is None:
            from agentos.application.approval_queue import get_approval_queue

            return get_approval_queue()
        if callable(source) and not hasattr(source, "request"):
            return source()
        return source  # type: ignore[return-value]

    def is_unattended(self, session_key: str) -> bool:
        """Whether no operator can answer prompts for ``session_key``.

        Order: the surface recorded by :meth:`bind_session`, then the injected
        resolver. Unknown means interactive: the gateway always has the Web UI.
        """
        bound = self._session_surfaces.get(session_key)
        if bound is not None:
            return bound == "unattended"
        if self._surface is not None:
            value = self._surface(session_key)
            if value:
                return str(value).lower() == "unattended"
        # The gateway always has the Web UI / desktop approval surface.
        return False

    # ------------------------------------------------------------------
    # PermissionBridge
    # ------------------------------------------------------------------

    async def decide(self, request: PermissionRequest) -> PermissionDecision:
        mode = self.mode_for(request.session_key)
        kind = str(request.tool_kind or "other").lower()
        options = list(request.options or [])
        if mode == "approve-all":
            return self._log(request, mode, allow_decision(options, allow_always_fallback=True))
        if mode == "deny-all":
            return self._log(request, mode, reject_decision(options))
        if mode == "auto":
            return await self._decide_auto(request, kind, options)
        if mode == "approve-reads" and kind in READ_TOOL_KINDS:
            return self._log(request, mode, allow_decision(options))
        # ask (and approve-reads for anything that is not a read)
        key = remember_key(request)
        if key is not None and key in self.remembered(request.session_key):
            return self._log(request, mode, allow_decision(options), source="remembered")
        if self.is_unattended(request.session_key):
            return self._no_surface(request, mode, options, reason="unattended")
        return await self._ask_operator(request, mode, options)

    async def _decide_auto(
        self, request: PermissionRequest, kind: str, options: list[PermissionOptionInfo]
    ) -> PermissionDecision:
        """``auto``: answer the prompt, unless :func:`auto_asks` sends it to a person.

        A command is only ever allowed once: an "always" would stop the harness
        asking about that kind, and the next command would not be read here.
        With nobody to ask, the one call is rejected and the harness goes on.
        """
        mode = "auto"
        reason = auto_asks(request)
        if reason is None:
            is_command = kind == "execute" or _has_command(request.raw_input)
            decision = allow_decision(options, allow_always_fallback=not is_command)
            return self._log(request, mode, decision)
        key = remember_key(request)
        if key is not None and key in self.remembered(request.session_key):
            return self._log(request, mode, allow_decision(options), source="remembered")
        if self.is_unattended(request.session_key):
            return self._log(
                request, mode, reject_decision(options), source=f"no_surface:auto:{reason}"
            )
        log.info(
            "acp.permission.auto_asks",
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_kind=request.tool_kind,
            tool_call_id=request.tool_call_id,
            reason=reason,
        )
        return await self._ask_operator(request, mode, options)

    def _no_surface(
        self,
        request: PermissionRequest,
        mode: str,
        options: list[PermissionOptionInfo],
        *,
        reason: str,
    ) -> PermissionDecision:
        if self._reject_unanswered.get(request.session_key):
            return self._log(request, mode, reject_decision(options), source="no_surface:job")
        if self._config.non_interactive_permissions == "deny":
            return self._log(request, mode, reject_decision(options), source=f"no_surface:{reason}")
        log.warning(
            "acp.permission.unavailable",
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_kind=request.tool_kind,
            reason=reason,
        )
        asked = (
            f"{agent_display_name(request.agent_id)} asked for permission "
            f"({request.tool_kind or 'tool'}: {request.title}) but the gateway owner cannot answer "
            f"({reason})."
        )
        if reason == "unattended":
            detail = (
                f" This harness session is unattended (you did not start its work yourself at "
                f"the console or in your own direct message) and its permission mode {mode!r} "
                "asks for this. " + unattended_fix_hint(self._config, self._owner_agent(request))
            )
        else:
            detail = (
                " Set [acp].permission_mode or non_interactive_permissions = 'deny' "
                "for unattended runs."
            )
        raise PermissionPromptUnavailableError(
            asked + detail,
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_call_id=request.tool_call_id,
            reason=reason,
        )

    def _owner_agent(self, request: PermissionRequest) -> str | None:
        """The AgentOS agent whose harness asked: who spawned it, else the key's owner."""
        requested = self._requesters.get(request.session_key)
        if requested is not None:
            return requested[0]
        parts = str(request.session_key or "").split(":")
        return parts[1] if len(parts) >= 3 and parts[0] == "agent" and parts[1] else None

    def build_params(self, request: PermissionRequest) -> dict[str, Any]:
        """Queue-row params: the brief's contract keys plus the display keys
        the existing Web UI renders (``toolName``, ``command``, ``warning``).

        A harness a subagent spawned names that agent and both sessions, so
        the person answering knows which part of the team is asking.
        """
        raw_input = redact_raw_input(request.raw_input)
        command = command_of(raw_input) if str(request.tool_kind) == "execute" else ""
        title = acp_approval_title(request.agent_id, request.tool_kind, request.title)
        requested = self._requesters.get(request.session_key)
        extra: dict[str, Any] = {}
        if requested is not None:
            agent, requester_key = requested
            # The gateway's own attribution first: the harness's title after it is
            # text a model shaped and could dress up as an attribution.
            title = (
                f"[asked for agent {agent} in {requester_key}; "
                f"harness session {request.session_key}] {title}"
            )
            extra = {"requested_by_agent": agent, "requested_by_session": requester_key}
        if not self.can_switch_to_auto(request.session_key):
            # "Allow and switch to Auto" would change nothing here (the turn is
            # already ``auto``, or its mode is held down): do not offer it.
            extra[NO_MODE_SWITCH_KEY] = True
        return {
            **extra,
            "session_key": request.session_key,
            "agent_id": normalize_agent_id(request.agent_id),
            "acp_session_id": request.acp_session_id,
            "tool_call_id": request.tool_call_id,
            "title": request.title,
            "tool_kind": request.tool_kind,
            "raw_input": raw_input,
            "cwd": request.cwd,
            "options": [
                {"option_id": o.option_id, "name": o.name, "kind": o.kind} for o in request.options
            ],
            # display aliases (Web UI / desktop approval modal)
            "displayTitle": title,
            "toolName": title,
            "sessionKey": request.session_key,
            "agent": agent_display_name(request.agent_id),
            "command": command,
            "warning": f"{title}\ncwd: {request.cwd}" if request.cwd else title,
        }

    async def _ask_operator(
        self,
        request: PermissionRequest,
        mode: str,
        options: list[PermissionOptionInfo],
    ) -> PermissionDecision:
        from agentos.application.approval_queue import ApprovalQueueOwnedByGatewayError

        queue = self._queue()
        timeout = float(self._config.approval_timeout_s)
        try:
            approval_id = queue.request(
                namespace=ACP_APPROVAL_NAMESPACE,
                params=self.build_params(request),
                ttl=timeout,
            )
        except ApprovalQueueOwnedByGatewayError:
            return self._no_surface(request, mode, options, reason="queue_owned_by_gateway")
        log.info(
            "acp.permission.requested",
            approval_id=approval_id,
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_kind=request.tool_kind,
        )
        try:
            approved = await queue.wait(approval_id, timeout=timeout)
        except asyncio.CancelledError:
            _deny_quietly(queue, approval_id)
            raise
        except Exception as exc:  # fail closed
            log.warning("acp.permission.wait_failed", approval_id=approval_id, error=str(exc))
            _deny_quietly(queue, approval_id)
            return self._log(request, mode, reject_decision(options), source="error")
        try:
            entry = queue.get(approval_id)
        except KeyError:
            entry = None
        if entry is not None and not entry.resolved:
            _deny_quietly(queue, approval_id)
            approved = False
        if not approved:
            source = "timeout" if entry is not None and not entry.resolved else "operator"
            if entry is not None:
                said = denial_message(entry.params, "")
                request.denial = said or None
            return self._log(request, mode, reject_decision(options), source=source)
        if entry is not None and entry.params.get(MODE_SWITCH_PARAMS_KEY) is True:
            # "Allow and switch to Auto": the turn's later prompts are answered
            # as ``auto`` answers them, whether or not this one can be remembered.
            self.switch_to_auto(request)
        if entry is not None and entry.params.get("rememberDecision"):
            self.remember(request)
        return self._log(request, mode, allow_decision(options), source="operator")

    @staticmethod
    def _log(
        request: PermissionRequest,
        mode: str,
        decision: PermissionDecision,
        *,
        source: str = "policy",
    ) -> PermissionDecision:
        log.info(
            "acp.permission.decided",
            session_key=request.session_key,
            agent_id=request.agent_id,
            tool_kind=request.tool_kind,
            tool_call_id=request.tool_call_id,
            mode=mode,
            decision=decision,
            source=source,
        )
        return decision


def _deny_quietly(queue: ApprovalQueue, approval_id: str) -> None:
    """Resolve a still-pending row as denied so no stale prompt lingers."""
    try:
        if not queue.get(approval_id).resolved:
            queue.resolve(approval_id, False, resolved_by="system")
    except (KeyError, ValueError):
        pass
    except Exception as exc:  # pragma: no cover - best effort
        log.debug("acp.permission.deny_failed", approval_id=approval_id, error=str(exc))


__all__ = [
    "ACP_APPROVAL_NAMESPACE",
    "READ_TOOL_KINDS",
    "ApprovalQueuePermissionBridge",
    "acp_approval_title",
    "agent_display_name",
    "allow_decision",
    "auto_asks",
    "command_of",
    "command_prefix",
    "redact_raw_input",
    "reject_decision",
    "remember_key",
]
