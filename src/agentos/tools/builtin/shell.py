"""Shell built-in tools: exec_command, background_process, process."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import contextvars
import functools
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, cast

import structlog

from agentos.display_text import quoted
from agentos.gateway.agent_surface import AGENT_TOKEN_ENV, get_agent_surface
from agentos.gateway.approval_queue import (
    REPOSITORY_COMMAND_SOURCE,
    approval_gate_refusal,
    denial_message,
    get_approval_queue,
)
from agentos.permission_modes import (
    ActionClass,
    CommentRule,
    PermissionMode,
    Verdict,
    cannot_read_command,
    classify_command,
    decide,
    irreversible_rule,
    leaves_shell_waiting,
    mode_for_elevation,
    shells_started,
    unread_program,
)
from agentos.redact import redact_terminal_output
from agentos.sandbox.backend.bubblewrap import BubblewrapBackend
from agentos.sandbox.backend.noop import NoopBackend
from agentos.sandbox.backend.noop import child_env as noop_child_env
from agentos.sandbox.backend.seatbelt import (
    SeatbeltBackend,
    _env_for_policy,
    build_seatbelt_argv,
    render_seatbelt_profile,
)
from agentos.sandbox.governance import action_fingerprint
from agentos.sandbox.integration import (
    SandboxWorkdirError,
    build_request,
    confine_sandbox_cwd,
    escalate_backend_denial,
    gate_action,
    get_runtime,
    run_under_backend,
    sandbox_workspace_root,
)
from agentos.sandbox.policy import build_policy, select_level
from agentos.sandbox.procio import OutputFile, read_file_capped, truncation_marker
from agentos.sandbox.sensitive_paths import is_benign_device_path
from agentos.sandbox.types import DenialReason, DenialResult, SandboxPolicy, SandboxRequest
from agentos.skill_stdio import INLINE_ARTIFACT_NONCE_ENV
from agentos.tools.authority import (
    api_ceiling,
    approval_reaches_owner,
    cap_elevated,
    elevation_rank,
    mark_answer_offers,
    mark_owner_turn,
    sandbox_required,
    sandbox_requirement_unmet,
    unlocked_elevation,
)
from agentos.tools.batch_slot import wait_for_batch_turn, wait_outside_tool_slot
from agentos.tools.builtin.artifacts import new_inline_artifact_nonce, publish_inline_artifacts
from agentos.tools.builtin.shell_policy import check_safe_bin, get_policy
from agentos.tools.env_passthrough import build_subprocess_env
from agentos.tools.path_policy import reject_foreign_host_path
from agentos.tools.registry import tool
from agentos.tools.skill_signing import (
    SigningInvocation,
    SigningRefusedError,
)
from agentos.tools.skill_signing import classify_command as classify_signing_command
from agentos.tools.skill_signing import finish_invocation as signing_finish_invocation
from agentos.tools.skill_signing import invocation_env as signing_invocation_env
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    ToolError,
    UnsupportedSurfaceError,
    current_tool_context,
)
from agentos.util.bounded_registry import BoundedRegistry

log = structlog.get_logger(__name__)

_DEFAULT_EXEC_TIMEOUT = 60.0
_MAX_EXEC_TIMEOUT = 600.0
_APPROVAL_RETRY_WAIT_SECONDS = 180.0
_EXEC_TOOL_TIMEOUT_PADDING = _APPROVAL_RETRY_WAIT_SECONDS + 5.0
_DEFAULT_BACKGROUND_TIMEOUT = 1800.0
_MAX_BACKGROUND_TIMEOUT = 3600.0
_BACKGROUND_TERMINATE_TIMEOUT = 1.0
_BACKGROUND_KILL_TIMEOUT = 1.0
_MAX_BACKGROUND_OUTPUT_CHARS = 1_000_000
# What exec_command reads back of a host command's output; the rest is counted.
_MAX_EXEC_OUTPUT_BYTES = 1_048_576
# Read past the cap and masked with it, so a secret straddling the cut is
# masked whole (a PEM private key fits); then dropped.
_EXEC_MASK_MARGIN_BYTES = 8192
_EXEC_TERMINATE_TIMEOUT = 0.25
_EXEC_KILL_TIMEOUT = 0.25
# ``taskkill /T /F`` is a process launch plus a tree walk. On a loaded Windows
# host that takes well over the quarter second a signal gets, and killing it
# halfway leaves the caller with the bare ``proc.kill()`` fallback, which
# reaches only ``cmd.exe`` and orphans everything below it.
_WINDOWS_TREE_KILL_TIMEOUT = 5.0
_COMMAND_AUDIT_MAX_CHARS = 4096
_SANDBOX_NETWORK_HINT = (
    "Hint: sandboxed shell/code has no network. Use http_request or web_fetch, "
    "or run trusted benchmark work with --permissions bypass."
)
_SANDBOX_NETWORK_FAILURE_MARKERS: tuple[str, ...] = (
    "could not resolve host",
    "could not resolve proxy",
    "temporary failure in name resolution",
    "name or service not known",
    "getaddrinfo failed",
    "network is unreachable",
    "nodename nor servname provided",
    "name resolution failed",
    "failed to resolve",
    "curl: (6)",
)
#: Windows' null device. The POSIX device nodes that read and write nothing
#: are ``sensitive_paths.is_benign_device_path``'s, one list for every check.
_WINDOWS_NULL_SINK = "nul"
PROCESS_ACTIONS: frozenset[str] = frozenset(
    {"eof", "kill", "list", "log", "poll", "remove", "submit", "write"}
)

# Background process session store. Time-scoped: a finished session is only
# read back for a window after it ends, and a `process remove` is optional, so
# without a ceiling one entry per background command survives for the life of
# the process. A session whose process is still running is never evicted.
_bg_sessions: BoundedRegistry[str, _BgSession] = BoundedRegistry(
    shape="cache",
    name="shell._bg_sessions",
    session_of=lambda _key, session: session.session_key or "",
    evictable=lambda session: session.done,
)


@dataclass
class _BgSession:
    session_id: str
    command: str
    process: asyncio.subprocess.Process
    session_key: str | None = None
    agent_id: str | None = None
    local_urls: list[str] = field(default_factory=list)
    output_lines: list[str] = field(default_factory=list)
    output_chars: int = 0
    output_truncated: bool = False
    done: bool = False
    timed_out: bool = False
    killed: bool = False
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    returncode: int | None = None
    collector_task: asyncio.Task[None] | None = None
    cleanup_callbacks: list[Callable[[], None]] = field(default_factory=list)
    # How its sandbox ends it with everything in there, where it has a way of its own.
    stop: Callable[[asyncio.subprocess.Process], Awaitable[None]] | None = None
    # Who started it (``_starter_standing``), the elevation it started at and
    # what its command was to the permission table: input to it later is held
    # to all three (``_input_refusal``).
    starter: tuple[ToolAuthority | None, bool] = (None, False)
    elevated: str | None = None
    action: ActionClass = ActionClass.COMMAND
    # Input the shell has not run yet: what follows the last newline, or all
    # of a command still open across lines (``_unrun_input``). The next input
    # completes it and is decided with it (``_input_refusal``).
    pending: str = ""
    # Input to it so far may have turned history expansion on (``_expands_history``).
    history: bool = False
    # It is, or input to it started, a zsh that may read its input interactively,
    # where ``#`` is text unless ``interactive_comments`` is set (``_comment_rule``).
    zsh: bool = False
    # It is, or input to it started, any zsh: ``histchars`` may change what
    # starts a comment there (``_comment_rule``).
    any_zsh: bool = False
    # Input to it set ``interactive_comments`` in such a zsh (``_comment_rule``).
    zsh_comments: bool = False


@dataclass(frozen=True)
class _SpawnedBackgroundProcess:
    process: asyncio.subprocess.Process
    cleanup_callbacks: list[Callable[[], None]] = field(default_factory=list)
    stop: Callable[[asyncio.subprocess.Process], Awaitable[None]] | None = None


# Task-local flag: set inside _check_exec_approval when the user actually
# approved (once / always / auto-approve / intent-cache). Implies
# "permission to run this specific call on the host", bypassing the sandbox
# backend for the current tool invocation. Does NOT leak to subsequent
# tool calls — contextvars are async-task scoped.
_elevate_current_call: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_elevate_current_call", default=False
)


def _audit_command(command: str) -> str:
    if len(command) <= _COMMAND_AUDIT_MAX_CHARS:
        return command
    return command[:_COMMAND_AUDIT_MAX_CHARS] + "...[truncated]"


def _looks_like_sandbox_network_failure(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _SANDBOX_NETWORK_FAILURE_MARKERS)


def _append_sandbox_network_hint(text: str, *, force: bool = False) -> str:
    if _SANDBOX_NETWORK_HINT in text:
        return text
    if not force and not _looks_like_sandbox_network_failure(text):
        return text
    return text.rstrip() + "\n" + _SANDBOX_NETWORK_HINT + "\n"


def _sandbox_effectively_off() -> bool:
    runtime = get_runtime()
    effective = getattr(runtime, "effective", None) if runtime is not None else None
    return runtime is None or not bool(getattr(effective, "sandbox_enabled", False))


def _add_session_env(env: dict[str, str]) -> None:
    """Tell a child process which agent session is running it.

    ``agentos trade swap`` reads ``AGENTOS_SESSION_KEY`` / ``AGENTOS_AGENT`` to
    mark the order as agent-initiated and to link it to the chat that asked,
    so the desktop can dock the approval card in that conversation. Explicit
    overrides passed by the caller win.
    """
    ctx = current_tool_context.get()
    if ctx is None:
        return
    if ctx.session_key and not env.get("AGENTOS_SESSION_KEY"):
        env["AGENTOS_SESSION_KEY"] = ctx.session_key
    if ctx.agent_id and not env.get("AGENTOS_AGENT"):
        env["AGENTOS_AGENT"] = ctx.agent_id
    # The gateway-minted token is what makes the marking binding: the CLI
    # presents it at the handshake and the gateway, not the client, decides
    # the connection is an agent's. Never overridable by the caller.
    env[AGENT_TOKEN_ENV] = get_agent_surface().mint_token(
        ctx.session_key, ctx.agent_id, api_ceiling=api_ceiling(ctx)
    )


def _window_session_key() -> str | None:
    ctx = current_tool_context.get()
    return ctx.session_key if ctx is not None else None


def _context_elevated_mode() -> str | None:
    ctx = current_tool_context.get()
    if ctx is None:
        return None
    if sandbox_required(ctx):
        # Started by a sandboxed turn: no elevation routes around the sandbox.
        return None
    if ctx.elevated in ("on", "bypass", "full"):
        # Capped again: an approval can set ctx.elevated mid-turn. A browser
        # chat's unlock is looked up now, at this call, and never kept.
        return unlocked_elevation(ctx, cap_elevated(ctx.elevated, ctx.authority_ceiling))
    if ctx.session_key and not ctx.owner_dm:
        # Your own direct message runs at exactly the elevation its route set
        # (permissions.owner_dm_mode, capped at the console's default).
        with contextlib.suppress(Exception):
            # The session's own /elevated mode does not lift work another,
            # lower-authority context queued on it (sessions_send, subagent).
            mode = cap_elevated(
                get_approval_queue().get_elevated_mode(ctx.session_key),
                ctx.authority_ceiling,
            )
            if mode in ("on", "bypass", "full"):
                ctx.elevated = mode
                return unlocked_elevation(ctx, mode)
    return None


def _elevated_mode() -> str | None:
    """Return the active elevation, preferring the per-call approval grant.

    Precedence (highest first):
    1. Approval-granted elevation (per-call contextvar)
    2. ``ToolContext.elevated`` (``/elevated on|full`` slash command)
    """
    if _elevate_current_call.get():
        _elevate_current_call.set(False)
        # An approval lets the call run, but work a sandboxed turn started
        # still runs it under the sandbox.
        if not sandbox_required(current_tool_context.get()):
            return "on"
    return _context_elevated_mode()


def _permission_mode() -> PermissionMode | None:
    """The owner's permission mode this call runs under; ``None`` when the owner
    did not start the turn (``agentos.permission_modes``)."""
    return mode_for_elevation(_context_elevated_mode())


def _workdir_is_configured_workspace(workdir: str | None) -> bool:
    if not workdir:
        return False
    ctx = current_tool_context.get()
    workspace_dir = getattr(ctx, "workspace_dir", None) if ctx is not None else None
    if not workspace_dir:
        return False
    try:
        cwd = Path(workdir).expanduser().resolve(strict=False)
        workspace = Path(workspace_dir).expanduser().resolve(strict=False)
        return cwd == workspace or workspace in cwd.parents
    except (OSError, RuntimeError):
        return False


#: Binaries and URL schemes that move bytes off the machine. A command with
#: none of these cannot exfiltrate whatever the payload scan would have found,
#: so the scan is skipped and its false positives with it.
_NETWORK_EGRESS_TOKENS: tuple[str, ...] = (
    "curl",
    "wget",
    "http://",
    "https://",
    "httpie",
    " nc ",
    "netcat",
    "ncat",
    "telnet",
    "socat",
    "ssh",
    "scp",
    "sftp",
    "rsync",
    "ftp",
    "git push",
    "git remote",
    "aws ",
    "gcloud ",
    "az ",
    "gh api",
    "invoke-webrequest",
    "invoke-restmethod",
    "start-bitstransfer",
    # Interpreters. A one-liner can open a socket without naming any of the
    # binaries above, and the destination may come from a variable rather than
    # a URL literal the scan would otherwise see.
    "python",
    "python3",
    "node",
    "deno",
    "bun",
    "ruby",
    "perl",
    "php",
)


def _has_network_egress(command: str) -> bool:
    """Return whether *command* can send data off the machine."""
    lowered = f" {command.lower()} "
    return any(token in lowered for token in _NETWORK_EGRESS_TOKENS)


def secret_action(scan: Callable[[], str | None]) -> tuple[str | None, ActionClass | None]:
    """Run a ``sandbox.sensitive_paths`` marker *scan* and class what it found.

    ``(marker, ActionClass.PROTECTED)`` for AgentOS's own vault, operator proof
    and config (refused in every mode), ``(marker, ActionClass.SECRET)`` for any
    other protected path, ``(None, None)`` for none.
    """
    from agentos.sandbox.sensitive_paths import scan_tiers

    marker, on_floor = scan_tiers(scan)
    if marker is None:
        return None, None
    return marker, ActionClass.PROTECTED if on_floor else ActionClass.SECRET


def _shell_secret_marker(
    command: str,
    *,
    workdir: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[str, str | None, ActionClass | None]:
    """The text checked, the protected path it names (if any) and its class."""
    from agentos.sandbox.sensitive_paths import sensitive_path_in_text

    include_workdir = bool(workdir) and not _workdir_is_configured_workspace(workdir)
    checked_text = f"{workdir} {command}" if include_workdir else command
    ctx = current_tool_context.get()
    workspace = ctx.workspace_dir if ctx is not None else None

    def scan() -> str | None:
        marker = sensitive_path_in_text(checked_text, workspace=workspace, cwd=workdir)
        if marker is None and env:
            # ``cat "$F"`` with ``env={"F": "~/.ssh/id_rsa"}``: the path is in a
            # value the model chose, not in the command text.
            values = " ".join(str(value) for value in env.values())
            marker = sensitive_path_in_text(values, workspace=workspace, cwd=workdir)
        return marker

    marker, action = secret_action(scan)
    return checked_text, marker, action


def _shell_secret_path(
    command: str,
    *,
    workdir: str | None = None,
    env: dict[str, str] | None = None,
) -> str | None:
    """The protected path *command* names, when the owner's mode asks about it.

    ``None`` when the mode runs it (Bypass) and when it is refused outright
    (:func:`_sensitive_shell_block`).
    """
    _, marker, action = _shell_secret_marker(command, workdir=workdir, env=env)
    if action is None or decide(action, _permission_mode()) is not Verdict.ASK:
        return None
    return marker


def _floor_target(command: str, workdir: str | None) -> str | None:
    """The floor path *command* would delete or overwrite, if any (refused in every mode)."""
    from agentos.sandbox.sensitive_paths import floor_only, sensitive_target_in_command

    ctx = current_tool_context.get()
    with floor_only():
        return sensitive_target_in_command(
            command,
            workspace=ctx.workspace_dir if ctx is not None else None,
            cwd=workdir,
        )


def _sensitive_shell_block(
    tool_name: str,
    command: str,
    *,
    workdir: str | None = None,
    env: dict[str, str] | None = None,
) -> str | None:
    """A refusal for a command that names a protected path or uploads a secret.

    AgentOS's own vault, operator proof and config are refused in every mode.
    Any other protected path is asked about under Ask and Auto
    (:func:`_shell_secret_path`), runs under Bypass, and is refused for a turn
    the owner did not start. An upload that carries a secret in its body or
    URL is refused in every mode but Bypass.
    """
    from agentos.sandbox.sensitive_paths import build_block_envelope

    mode = _permission_mode()
    checked_text, marker, action = _shell_secret_marker(command, workdir=workdir, env=env)
    if marker is not None and action is not None and decide(action, mode) is Verdict.DENY:
        return json.dumps(
            build_block_envelope(checked_text, marker, tool_name=tool_name),
            ensure_ascii=False,
        )
    # The floor as the *target* of a destructive command (``rm -rf /`` names
    # no protected path in its text). ``_check_exec_approval`` scans targets
    # too, but a mode that allows the command (Bypass) never reaches it.
    floor_target = _floor_target(command, workdir)
    if floor_target is not None:
        return json.dumps(
            build_block_envelope(command, floor_target, tool_name=tool_name),
            ensure_ascii=False,
        )
    if mode is PermissionMode.BYPASS:
        return None

    from agentos.tools.builtin.web import (
        _sensitive_body_block,
        _sensitive_body_marker,
        _sensitive_url_marker,
    )

    # Only commands that can actually put bytes on the network get the payload
    # scan, mirroring the gate ``code_exec`` already applies. Without it the
    # check reads every command as if it were an upload, and ``grep "token: "``
    # or a commit message mentioning a token is refused for no gain.
    if not _has_network_egress(command):
        return None

    for token in checked_text.split():
        stripped = token.strip("'\"")
        if stripped.startswith(("http://", "https://")):
            marker = _sensitive_url_marker(stripped)
            if marker is not None:
                return _sensitive_body_block(tool_name, marker)
    marker = _sensitive_body_marker(checked_text)
    if marker is not None:
        return _sensitive_body_block(tool_name, marker)
    return None


def _workspace_lockdown_roots() -> list[Path]:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_lockdown:
        return []
    roots: list[Path] = []
    if ctx.workspace_dir:
        roots.append(Path(ctx.workspace_dir).expanduser().resolve(strict=False))
    if ctx.scratch_dir:
        roots.append(Path(ctx.scratch_dir).expanduser().resolve(strict=False))
    return roots


def _path_inside_any_root(path: Path, roots: list[Path]) -> bool:
    candidate = path.expanduser().resolve(strict=False)
    for root in roots:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _resolve_shell_write_target(raw_target: str, workdir: str | None) -> Path:
    cleaned = raw_target.strip().strip("'\"")
    path = Path(cleaned).expanduser()
    if not path.is_absolute():
        base = Path(workdir).expanduser() if workdir else Path.cwd()
        path = base / path
    return path.resolve(strict=False)


# ``2>&1``, ``>&2`` and ``>&-`` duplicate or close a descriptor: what follows the
# operator is a descriptor number, not a path. Blank those out before scanning so
# they are never mistaken for a write target.
_FD_DUP_PATTERN = re.compile(r"\d*>&\s*(?:\d+-?|-)(?=$|[\s|&;<>)])")

# Redirection operators that create or truncate a file: ``>``, ``>>``, ``n>``,
# ``n>>``, ``&>``, ``&>>``, ``>&file`` and the noclobber override ``>|``. The
# operator is deliberately *not* anchored to a word boundary — ``echo x>file`` is
# valid shell and must be caught just like ``echo x > file``.
#
# The target is a three-way alternation because a quoted target and a bare one
# need different bodies. Inside quotes only the *matching* quote ends the path,
# so ``"/tmp/John's Notes/out.txt"`` is captured whole; outside them a space is a
# real argument boundary and the original restrictive class still applies. The
# previous single class excluded whitespace even inside the quotes, so a quoted
# path containing a space matched nothing at all — the lockdown checks below then
# iterated an empty target list and returned ``None``, allowing a write outside
# the workspace (#1230).
_REDIRECTION_PATTERN = re.compile(
    r"""(?:&>{1,2}|\d*>{1,2}&?)\|?\s*(?:"([^"]+)"|'([^']+)'|([^'"\s|&;<>()]+))"""
)

# ``tee`` is the other write primitive this parser covers, and it needs the same
# treatment as the redirection operators: ``echo x|tee /etc/passwd`` is valid
# shell, so a preceding ``|``, ``;``, ``&`` or ``(`` has to count just like a
# space. The lookbehind keeps ``mytee``/``notee`` out while still matching a
# fully qualified ``/usr/bin/tee``. Options may be short (``-a``), long
# (``--append``) or long with a value (``--output-error=warn``); all of them are
# skipped so the first non-option word is the real target. The target alternation
# is the same three-way split as ``_REDIRECTION_PATTERN``; see there for why.
_TEE_PATTERN = re.compile(
    r"(?<![\w-])tee(?:\s+-{1,2}[A-Za-z][\w-]*(?:=[^\s|&;]+)?)*\s+"
    r"""(?:"([^"]+)"|'([^']+)'|([^'"\s|&;]+))"""
)

# ``find … -fprint FILE`` (``-fprint0``, ``-fprintf``, ``-fls``) truncates and writes
# FILE as ``>`` does, so it is a write target like one. Only on a line that runs find.
_FIND_OUTPUT_PATTERN = re.compile(
    r"""(?<=\s)-(?:fprint[0f]?|fls)\s+(?:"([^"]+)"|'([^']+)'|([^'"\s|&;<>()]+))"""
)
_RUNS_FIND = re.compile(r"\b(?:g?find|bfs)\s")


def _shell_write_targets(command: str) -> list[str]:
    # Discarding output is not a write, so a null sink or a standard stream
    # must not read as a write target -- otherwise ``> /dev/null`` or
    # ``tee /dev/stderr`` alone blocks the command under workspace lockdown.
    # Which device nodes count is the protected-path scan's own list.
    scanned = _FD_DUP_PATTERN.sub(" ", command)
    targets: list[str] = []
    patterns = [_REDIRECTION_PATTERN, _TEE_PATTERN]
    if _RUNS_FIND.search(command):
        patterns.append(_FIND_OUTPUT_PATTERN)
    for pattern in patterns:
        for match in pattern.finditer(scanned):
            # Exactly one of the double-quoted / single-quoted / bare groups
            # took part in the match; the other two are None.
            targets.append(next(group for group in match.groups() if group is not None))
    return [
        target
        for target in targets
        if not is_benign_device_path(target) and target.strip("'\"").lower() != _WINDOWS_NULL_SINK
    ]


def _sandbox_requirement_block(tool_name: str, command: str) -> str | None:
    """Refuse a process a sandboxed turn's work would run off the sandbox."""
    reason = sandbox_requirement_unmet(current_tool_context.get())
    if reason is None:
        return None
    return json.dumps(
        {
            "status": "blocked",
            "reason": "sandbox_required",
            "tool": tool_name,
            "command": command,
            "message": f"{tool_name} blocked: {reason}",
        },
        ensure_ascii=False,
    )


def _workspace_lockdown_shell_block(
    tool_name: str,
    command: str,
    workdir: str | None,
) -> dict[str, object] | None:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.workspace_lockdown:
        return None
    # Locked down with no workspace (a turn that inherited lockdown, say)
    # leaves nowhere to write: every target is outside.
    roots = _workspace_lockdown_roots()
    for target in _shell_write_targets(command):
        resolved = _resolve_shell_write_target(target, workdir)
        if _path_inside_any_root(resolved, roots):
            continue
        return {
            "status": "blocked",
            "reason": "workspace_lockdown",
            "tool": tool_name,
            "command": command,
            "target": target,
            "resolved_path": str(resolved),
            "allowed_roots": [str(root) for root in roots],
            "message": (
                f"{tool_name} blocked by workspace lockdown: shell write target "
                f"{resolved} is outside allowed roots."
            ),
            "retryable": False,
        }
    return None


def _workspace_write_deny_shell_block(
    tool_name: str,
    command: str,
    workdir: str | None,
) -> dict[str, object] | None:
    from agentos.tools.write_policy import (
        match_workspace_write_deny,
        workspace_write_deny_block,
    )

    ctx = current_tool_context.get()
    workspace = (
        Path(ctx.workspace_dir).expanduser().resolve(strict=False)
        if ctx is not None and ctx.workspace_dir
        else None
    )
    for target in _shell_write_targets(command):
        resolved = _resolve_shell_write_target(target, workdir)
        deny_match = match_workspace_write_deny(
            resolved,
            original_path=target,
            workspace=workspace,
            ctx=ctx,
        )
        if deny_match is not None:
            return workspace_write_deny_block(tool_name, deny_match, command=command)
    return None


def _approval_elevation_state() -> bool:
    return _elevate_current_call.get()


def _restore_approval_elevation(value: bool) -> None:
    _elevate_current_call.set(value)


def _resolve_exec_timeout(timeout: float | int | None) -> float:
    if timeout is None:
        return _DEFAULT_EXEC_TIMEOUT
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return _DEFAULT_EXEC_TIMEOUT
    return max(0.01, min(value, _MAX_EXEC_TIMEOUT))


def _resolve_background_timeout(timeout: float | int | None) -> float:
    if timeout is None:
        return _DEFAULT_BACKGROUND_TIMEOUT
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return _DEFAULT_BACKGROUND_TIMEOUT
    return max(0.01, min(value, _MAX_BACKGROUND_TIMEOUT))


def _effective_workdir(workdir: str | None) -> str | None:
    ctx = current_tool_context.get()
    if workdir:
        reject_foreign_host_path(workdir, platform=os.name)
        raw = Path(workdir).expanduser()
        if not raw.is_absolute() and ctx and ctx.workspace_dir:
            return str((Path(ctx.workspace_dir).expanduser().resolve() / raw).resolve())
        return str(raw.resolve())
    if ctx and ctx.workspace_dir:
        return str(Path(ctx.workspace_dir).expanduser().resolve())
    return None


def _bg_status(session: _BgSession) -> str:
    if session.killed:
        return "killed"
    if session.timed_out:
        return "timed_out"
    if session.done:
        return "done"
    return "running"


def _bg_session_payload(session: _BgSession) -> dict[str, object]:
    payload: dict[str, object] = {
        "session_id": session.session_id,
        "command": session.command,
        "status": _bg_status(session),
        "returncode": session.returncode,
        "started_at": session.started_at,
        "ended_at": session.ended_at,
        "killed": session.killed,
        "timed_out": session.timed_out,
        "output_chars": session.output_chars,
        "output_truncated": session.output_truncated,
    }
    if session.local_urls:
        payload["local_urls"] = list(session.local_urls)
    return payload


def _local_server_urls_from_command(command: str) -> list[str]:
    urls: list[str] = []
    url_pattern = r"https?://(?:127\.0\.0\.1|localhost):\d{2,5}(?:/[^\s\"']*)?"
    for match in re.finditer(url_pattern, command):
        urls.append(match.group(0).rstrip(".,;)"))

    http_server = re.search(
        r"(?:^|[\s;&|])python(?:3(?:\.\d+)?)?\s+-m\s+http\.server(?:\s+(?P<port>\d{2,5}))?",
        command,
    )
    if http_server is not None:
        port = http_server.group("port") or "8000"
        urls.append(f"http://127.0.0.1:{port}/")

    seen: set[str] = set()
    unique: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def _background_process_result(session: _BgSession) -> str:
    lines = [
        f"session_id={session.session_id}",
        f"command: {session.command}",
        "status: running",
    ]
    if session.local_urls:
        lines.append("local_urls:")
        lines.extend(f"- {url}" for url in session.local_urls)
        lines.append(
            "note: If the user asked to view this in a browser, include the local URL "
            "in your reply."
        )
    return "\n".join(lines)


def _current_bg_context_has_global_access() -> bool:
    ctx = current_tool_context.get()
    if ctx is None:
        return False
    # A console or CLI turn under a ceiling (a browser's chat, work another turn
    # queued) is not the operator's own: it sees its own chat's processes only.
    return ctx.caller_kind in {CallerKind.CLI, CallerKind.WEB} and ctx.authority_ceiling is None


def _starter_standing(ctx: ToolContext | None) -> tuple[ToolAuthority | None, bool]:
    """Who a turn is, for the processes it starts: its ceiling and agent-connection mark.

    Every turn of one browser session in one chat has the same ceiling, locked or
    not (``gateway.chat_unlock``); the operator's own turns have none.
    """
    if ctx is None:
        return (None, False)
    return (ctx.authority_ceiling, ctx.agent_connection)


def _stands_for(session: _BgSession) -> bool:
    """Whether this call's turn stands where *session*'s starter did, or above it.

    The same standing, or the operator's own turn (which may manage whatever runs
    in its chats). A turn of another standing in the same chat (a browser's, an
    agent connection's, under any other ceiling) neither reads a process it did not
    start nor gives it input: its output may hold what that caller may not see, and
    input runs at the starter's authority.
    """
    ctx = current_tool_context.get()
    if _starter_standing(ctx) == session.starter:
        return True
    return (
        ctx is not None
        and ctx.operator_origin is not None
        and ctx.authority_ceiling is None
        and not ctx.agent_connection
    )


def _current_bg_context_allows(session: _BgSession) -> bool:
    if _current_bg_context_has_global_access():
        return True
    ctx = current_tool_context.get()
    if ctx is None or not ctx.session_key:
        return False
    return session.session_key is not None and session.session_key == ctx.session_key


def _iter_visible_bg_sessions() -> list[_BgSession]:
    visible: list[_BgSession] = []
    for session in _bg_sessions.values():
        if session.session_key is None:
            log.warning("shell.bg_session_untagged", session_id=session.session_id)
        if _current_bg_context_allows(session) and _stands_for(session):
            visible.append(session)
    return visible


def _require_bg_session(session_id: str | None, *, standing: bool = True) -> _BgSession:
    """The process *session_id* names, if this call may reach it.

    ``standing=False`` is for ``kill`` and ``remove``: ending a process is the
    safe direction, so the chat check alone applies.
    """
    if not session_id:
        raise ToolError("'session_id' required")
    session = _bg_sessions.get(session_id)
    if session is None:
        raise ToolError(f"Unknown process session: {session_id}")
    if not _current_bg_context_allows(session) or (standing and not _stands_for(session)):
        raise ToolError(f"Process session not accessible: {session_id}")
    return session


#: The most input to a background process not yet run (``_BgSession.pending``)
#: may grow to: it is classed again at every write, and more is refused.
_MAX_PENDING_INPUT = 64 * 1024
#: Text that can start a shell which expands history (``!!``, ``^a^b``), or turn
#: that on in one: a shell (csh, tcsh and rbash too) given an option cluster
#: holding ``i`` or ``H`` anywhere before the next separator (``bash -i``,
#: ``bash -O extglob -i``, ``bash --rcfile f -i``), ``set`` given ``-H``, ``-o
#: history`` or ``-o histexpand`` among its words (``set -o errexit -o
#: histexpand``), or a program that gives what it runs a terminal (or is zsh).
#: Case-sensitive: ``-h`` and ``-I`` are other options, and ``grep -i`` or
#: ``df -h`` starts no shell. A match only makes later input with a designator
#: ask, so an operand taken for an option (``bash x.sh -i``) only asks more.
#: Words before the option may hold redirections (``bash 2>&1 -i``, ``bash
#: &>log -i``). They are bounded, which keeps the search linear. The text as
#: written; the shell's own words, quotes taken out, are read by
#: :func:`_may_expand_history`.
_HISTORY_ON = re.compile(
    r"(?:^|[\s;&|(`'\"=/])(?:r?ba|da|k|mk|pdk|y|z|t?c|)sh(?:[0-9][0-9.]*)?"
    r"\s(?:(?:[^;&|\n<>]|[<>]&?|&>){0,256}?\s)?-[A-Za-z]*[iH]"
    r"|\bset\s(?:[^;&|\n]{0,256}?\s)?(?:-[A-Za-z]*H|-o\s+(?:history|histexpand)\b)"
    r"|(?:^|[\s;&|(`'\"=/])(?:script|unbuffer|expect|screen|tmux|ssh|socat|zsh)(?=[\s;&|)]|$)"
)
#: History the shell expands before it reads the line: a ``^`` that starts a
#: line, any ``!`` but one before a blank, ``=`` or ``(`` or ending the line
#: (``$!`` is a variable), and a change of the characters that do it.
_HISTORY_DESIGNATOR = re.compile(r"(?m)^\^|(?<!\$)!(?![\s=(]|$)|histchars", re.IGNORECASE)
#: Characters a terminal, or the shell's line editor, acts on instead of passing
#: on: erase, kill line, word erase, cursor movement, a carriage return taken
#: for Enter, an interrupt. Every C0 control character but tab and newline, and
#: DEL. The line that runs is then not the line written.
_CONTROL_CHARACTER = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_CTRL_C = "\x03"


#: Text that can start a zsh that reads its input interactively, where a ``#``
#: at the start of a word is text, not a comment (``setopt
#: interactive_comments`` turns comments on): zsh (or ``$SHELL``) with an option
#: cluster holding ``i`` before the next separator, or one it cannot see past
#: (``-o``/``+o``, a long option, a ``$``). The text as written, a net under
#: :func:`_may_start_interactive_zsh`, which reads the shell's own words.
#: Case-sensitive and bounded, as :data:`_HISTORY_ON`.
_ZSH_INTERACTIVE = re.compile(
    r"(?:^|[\s;&|(`'\"=/])(?:r?zsh(?:[0-9][0-9.]*)?|\$\{?SHELL\}?\"?)"
    r"\s(?:(?:[^;&|\n<>]|[<>]&?|&>){0,256}?\s)?(?:-[A-Za-z]*[io]|\+[A-Za-z]*o|--[A-Za-z]|\$)"
)
#: Text that turns ``interactive_comments`` on in zsh: ``setopt
#: interactive_comments`` (zsh ignores case and ``_`` in option names), ``-o``
#: or ``--`` with that name, or ``set``/zsh given ``-k``. Only ever makes input
#: read both ways (``_comment_rule``), never trusted alone.
_ZSH_COMMENTS_ON = re.compile(
    r"(?:\bsetopt\s(?:[^;&|\n]{0,256}?\s)?|\s-o\s*|\s--)"
    r"(?i:interactive_?comments)\b"
    r"|(?:\bset|\bzsh)\s(?:[^;&|\n]{0,256}?\s)?-[A-Za-z]*k"
)


def _may_start_interactive_zsh(text: str) -> bool:
    """Whether *text* may start a zsh that reads its input interactively.

    Claim: the shell's own words say so (:func:`shells_started`: zsh, or a
    program filled in at run time, with ``i``, ``-o`` or a long option among
    its options, or a terminal program such as ``tmux`` or ``ssh``, as the
    program or among the arguments of a program that may run them; text it
    cannot read), or the text as written does (:data:`_ZSH_INTERACTIVE`).
    """
    return shells_started(text).zsh_interactive or bool(_ZSH_INTERACTIVE.search(text))


def _may_expand_history(text: str) -> bool:
    """Whether *text* may start a shell that expands history, or turn it on.

    Claim: the shell's own words say so (:func:`shells_started`), or the text
    as written does (:data:`_HISTORY_ON`).
    """
    return shells_started(text).history or bool(_HISTORY_ON.search(text))


def _zsh_in(session: _BgSession, text: str) -> tuple[bool, bool]:
    """Whether *session* may be a zsh once it read *text*, and an interactive one."""
    texts = (session.command, text)
    interactive = session.zsh or any(_may_start_interactive_zsh(t) for t in texts)
    zsh = interactive or session.any_zsh or any(shells_started(t).zsh for t in texts)
    return zsh, interactive


def _comment_rule(session: _BgSession, text: str) -> CommentRule:
    """How the shell in *session* reads a ``#`` at the start of a word in *text*.

    Claim: in a zsh that may be interactive (``session.zsh``, or *text* or its
    command starting one: :func:`_may_start_interactive_zsh`) comments are
    off, and a line the reader would read with one cannot be read
    (``"never"``). Once its command or earlier input turned
    ``interactive_comments`` on (:data:`_ZSH_COMMENTS_ON`), the line is read
    both ways (``"either"``): that input may have gone to a program other than
    zsh. Any other zsh (``session.any_zsh``, or *text* or its command starting
    one) reads it both ways too: ``histchars`` may have made another character
    its comment character, and ``#`` text. Any other shell that may be
    interactive (:func:`_expands_history` covers those) reads it both ways as a
    bash (``"bash"``), where ``shopt -u interactive_comments`` or its startup
    file makes ``#`` text. The rest read comments as ``sh`` does (``"always"``).
    """
    zsh, interactive = _zsh_in(session, text)
    if not zsh:
        return "bash" if _expands_history(session, text) else "always"
    if interactive and not (session.zsh_comments or _ZSH_COMMENTS_ON.search(session.command)):
        return "never"
    return "either"


def _input_readings(text: str) -> list[str]:
    """*text*, input to a process, as each line the process may take it for.

    Claim: a pipe hands over ``\\r\\n`` as it is, a terminal makes two newlines
    of it, and some shells drop the ``\\r``. A pipe hands over a Ctrl-C too, a
    terminal drops the line before it, and one that ignores it may drop only
    the character. Without either there is one reading, *text* itself.
    """
    readings = [text]
    if "\r\n" in text:
        readings += [text.replace("\r\n", "\n\n"), text.replace("\r\n", "\n")]
    if _CTRL_C in text:
        readings += [
            other
            for reading in readings
            for other in (reading.replace(_CTRL_C, ""), reading.rpartition(_CTRL_C)[2])
        ]
    return list(dict.fromkeys(readings))


def _rewrites_the_line(pending: str, data: str) -> bool:
    """Whether a control character in *data*, which starts with *pending*, hides the line.

    Claim: all do (``_CONTROL_CHARACTER``) but the ``\\r`` of a ``\\r\\n`` and a
    Ctrl-C written alone, whose effects ``_input_readings`` spells out.
    """
    written = data.removeprefix(pending)
    if _CTRL_C in written and written.rstrip("\r\n") != _CTRL_C:
        return True
    rest = data.replace("\r\n", "\n").replace(_CTRL_C, "")
    return _CONTROL_CHARACTER.search(rest) is not None


def _unrun_input(text: str, comments: CommentRule = "always") -> str:
    """What of *text*, written to a shell, it has not run yet.

    The shell runs a line once it ends, unless the command on it is still open
    (:func:`~agentos.permission_modes.leaves_shell_waiting`: a quote, a heredoc,
    ``$(``, a backslash continuation): then it waits, and all of it is decided
    again with the input that closes it. *comments*: how the shell reads a
    word-initial ``#`` (``_comment_rule``). It is open if any reading of it
    (``_input_readings``) is.
    """
    head, newline, tail = text.rpartition("\n")
    if not newline or any(
        leaves_shell_waiting(reading, comments=comments)
        for reading in _input_readings(head + newline)
    ):
        return text
    return tail


def _expands_history(session: _BgSession, text: str) -> bool:
    """Whether *session* may expand history in *text*: started or switched so."""
    return session.history or any(_may_expand_history(t) for t in (session.command, text))


async def _input_refusal(
    session: _BgSession,
    shown: str,
    approval_id: str | None,
    *,
    data: str | None = None,
    kind: str,
) -> dict[str, object] | None:
    """Why input to *session* may not go in now, or ``None`` when it may.

    Input makes the process run something at the authority it was started with,
    so it runs without asking only when a fresh ``background_process`` of the
    same command would, for this turn, now: the starter's standing
    (:func:`_stands_for`) and a mode, looked up at this call, that allows the
    command's action (a lapsed or locked browser chat unlock included), at an
    elevation no lower than the one it started at. The input is also classed
    as a command itself (*data*, whole: what was written earlier and not run
    yet is part of it, ``_unrun_input``), so a shell does not run unasked what
    ``exec_command`` would ask about. In a shell that may expand history
    (``_expands_history``) input with a history designator cannot be read, so
    it asks. So does input with a control character that may change the line
    (``_rewrites_the_line``), in any session: whether the process has a terminal
    is not known here. A ``\\r\\n`` and a lone Ctrl-C do not ask by themselves;
    the input is then classed in each way it may be read (``_input_readings``).
    In a zsh that may be interactive, a ``#`` may not start a
    comment (``_comment_rule``). Otherwise it asks like a
    command, showing *shown* and the process; with nobody to answer it is
    refused (``_check_exec_approval``). The approval is bound to the process and
    to *kind* (``write``, ``submit`` or ``eof``, with the pending line for
    ``eof``).
    """
    mode = _permission_mode()
    action = session.action
    if data and decide(action, mode) is Verdict.ALLOW and _rewrites_the_line(session.pending, data):
        action = ActionClass.IRREVERSIBLE
    for reading in _input_readings(data) if data else ():
        if decide(action, mode) is not Verdict.ALLOW:
            break
        # Until end of input, a heredoc left open waits for its delimiter.
        unfinished = kind != "eof"
        action = classify_command(
            reading,
            warned=False,
            mode=mode,
            unfinished=unfinished,
            comments=_comment_rule(session, reading),
        )
        # A designator, or ``r`` and ``print -s``, which run and store history without one.
        if _expands_history(session, reading) and (
            _HISTORY_DESIGNATOR.search(reading) or shells_started(reading).replays_history
        ):
            action = ActionClass.IRREVERSIBLE
    started_higher = elevation_rank(_context_elevated_mode()) < elevation_rank(session.elevated)
    if decide(action, mode) is Verdict.ALLOW and not started_higher:
        return None
    prior = _approval_elevation_state()
    try:
        return await _check_exec_approval(
            tool_name="process",
            command=shown,
            workdir=None,
            warning=(
                f"input to the background process {session.session_id}"
                + (
                    ", with input written before it that the process has not run yet "
                    "(killing and restarting the process resets it)"
                    if session.pending
                    else ""
                )
                + (
                    ", with control characters, which a terminal may act on before the "
                    "process reads the line"
                    if _CONTROL_CHARACTER.search(shown)
                    else ""
                )
                + f". The process: {quoted(session.command, _COMMAND_AUDIT_MAX_CHARS)}"
            ),
            approval_id=approval_id,
            background=False,
            action=action,
            asks=started_higher,
            target={
                "sessionId": session.session_id,
                "command": _audit_command(session.command),
                "action": kind,
                **({"input": data or ""} if kind == "eof" else {}),
            },
        )
    finally:
        # An approval lets this input in; it elevates nothing after it.
        _restore_approval_elevation(prior)


async def _read_bg_output(session: _BgSession) -> None:
    stdout = session.process.stdout
    if stdout is None:
        return
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := await stdout.read(4096):
        if decoded := decoder.decode(chunk):
            _append_bg_output(session, decoded)
    if final_decoded := decoder.decode(b"", final=True):
        _append_bg_output(session, final_decoded)


def _append_bg_output(session: _BgSession, output: str) -> None:
    """Retain the bounded output tail while continuing to drain stdout."""
    if not output:
        return

    session.output_lines.append(output)
    session.output_chars += len(output)
    truncated_now = session.output_chars > _MAX_BACKGROUND_OUTPUT_CHARS
    while session.output_chars > _MAX_BACKGROUND_OUTPUT_CHARS:
        overflow = session.output_chars - _MAX_BACKGROUND_OUTPUT_CHARS
        first = session.output_lines[0]
        if len(first) <= overflow:
            session.output_lines.pop(0)
            session.output_chars -= len(first)
        else:
            session.output_lines[0] = first[overflow:]
            session.output_chars -= overflow

    if truncated_now and not session.output_truncated:
        session.output_truncated = True
        log.warning(
            "shell.bg_output_truncated",
            session_id=session.session_id,
            max_chars=_MAX_BACKGROUND_OUTPUT_CHARS,
        )


def _open_bg_window(session: _BgSession) -> None:
    """A background process keeps the agent's exec window open until it ends."""
    handle = get_agent_surface().begin_window(session.session_key)
    session.cleanup_callbacks.append(lambda: get_agent_surface().end_window(handle))


def _finalize_bg_session(session: _BgSession) -> None:
    session.returncode = session.process.returncode
    if session.ended_at is None:
        session.ended_at = time.time()
    session.done = True
    callbacks = list(session.cleanup_callbacks)
    session.cleanup_callbacks.clear()
    for callback in callbacks:
        with contextlib.suppress(Exception):
            callback()


def _signal_bg_process(session: _BgSession, sig: signal.Signals) -> None:
    proc = session.process
    if proc.returncode is not None:
        return
    if os.name == "posix":
        os_mod = cast(Any, os)
        try:
            os_mod.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    if sig == signal.SIGTERM:
        proc.terminate()
    else:
        proc.kill()


async def _wait_bg_process(session: _BgSession, timeout: float) -> bool:
    try:
        await asyncio.wait_for(session.process.wait(), timeout=timeout)
    except TimeoutError:
        return False
    return True


async def _terminate_bg_session(session: _BgSession) -> None:
    if session.process.returncode is not None:
        return
    if session.stop is not None:
        await session.stop(session.process)
        return
    _signal_bg_process(session, signal.SIGTERM)
    if await _wait_bg_process(session, _BACKGROUND_TERMINATE_TIMEOUT):
        return
    kill_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
    _signal_bg_process(session, kill_signal)
    if not await _wait_bg_process(session, _BACKGROUND_KILL_TIMEOUT):
        log.warning("background_process_termination_timeout", session_id=session.session_id)


async def _wait_exec_process(proc: Any, timeout: float) -> bool:
    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
    while proc.returncode is None:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return proc.returncode is not None
        await asyncio.sleep(min(0.01, remaining))
    return True


def _windows_tree_kill_argv(pid: int) -> list[str]:
    """``taskkill /T /F``: the process and every descendant, forcefully.

    ``proc.kill()`` on Windows is ``TerminateProcess`` on the one process
    asyncio tracks -- the ``cmd.exe`` that ``create_subprocess_shell`` launches
    through -- and reaches nothing ``cmd.exe`` spawned. The command itself,
    and anything it started, survive orphaned for the life of the gateway.
    ``taskkill /T`` walks the tree from that PID; the same fix
    ``cli/upgrade_cmd.py`` applied for ``agentos upgrade`` (#536, #541).
    """
    return ["taskkill", "/T", "/F", "/PID", str(pid)]


async def _kill_windows_process_tree(proc: Any) -> bool:
    """Run ``taskkill /T /F`` against *proc*; return whether it ran to completion.

    ``False`` -- ``taskkill`` missing, refusing, or hanging -- leaves the
    caller to fall back to a bare ``proc.kill()``: an incomplete kill is
    still better than none.
    """
    try:
        killer = await asyncio.create_subprocess_exec(
            *_windows_tree_kill_argv(proc.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        await asyncio.wait_for(killer.wait(), timeout=_WINDOWS_TREE_KILL_TIMEOUT)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            killer.kill()
        return False
    return True


def _signal_exec_process_tree(proc: Any, sig: signal.Signals) -> bool:
    """POSIX: signal the session ``start_new_session`` made, so the whole tree.

    On Windows this reaches only the one process asyncio tracks -- it is the
    fallback for when ``taskkill`` itself cannot run, never the primary path;
    :func:`_terminate_exec_process_tree` goes through the tree kill first.
    """
    if os.name == "posix":
        os_mod = cast(Any, os)
        try:
            os_mod.killpg(proc.pid, sig)
            return True
        except ProcessLookupError:
            return True
        except OSError:
            pass
    if proc.returncode is not None:
        return False
    if sig == signal.SIGTERM:
        proc.terminate()
    else:
        proc.kill()
    return True


async def _reap_exec_process_tree(proc: Any) -> None:
    """After the command exited: kill what it left in its process group.

    The exec window closes when this function's caller returns, and a
    detached child (``setsid``, ``nohup … &``, a double fork) that connected
    to the gateway afterwards would otherwise be an unmarked connection.
    SIGTERM first, then SIGKILL half a second later for whatever ignored it.
    A group that is already empty is the common case and costs nothing.
    """
    if os.name != "posix":
        return
    os_mod = cast(Any, os)
    try:
        os_mod.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    await asyncio.sleep(0.5)
    with contextlib.suppress(ProcessLookupError, OSError):
        os_mod.killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))


async def _terminate_exec_process_tree(proc: Any) -> None:
    """Stop *proc* and everything it spawned.

    POSIX escalates ``SIGTERM`` to ``SIGKILL`` on the process group. Windows
    goes straight to ``taskkill /T /F``: it walks the tree from the root PID,
    so the root has to still be alive when it runs -- a gentler first signal
    that let ``cmd.exe`` exit ahead of its grandchildren would make the tree
    unreachable, which is the orphan this exists to prevent.
    """
    if os.name != "posix":
        if proc.returncode is None and not await _kill_windows_process_tree(proc):
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if not await _wait_exec_process(proc, _EXEC_KILL_TIMEOUT):
            log.warning("exec_command_termination_timeout", pid=proc.pid)
        return
    _signal_exec_process_tree(proc, signal.SIGTERM)
    if await _wait_exec_process(proc, _EXEC_TERMINATE_TIMEOUT):
        return
    _signal_exec_process_tree(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    if not await _wait_exec_process(proc, _EXEC_KILL_TIMEOUT):
        log.warning("exec_command_termination_timeout", pid=proc.pid)


async def _cleanup_after_cancellation(proc: Any) -> None:
    """Kill *proc*'s tree from a ``CancelledError`` handler, to completion.

    The kill runs as its own task under :func:`asyncio.shield`, so if the
    cancelling party cancels again while it is in flight, only this await is
    interrupted -- the tree kill carries on in the loop and finishes.
    """
    cleanup = asyncio.ensure_future(_terminate_exec_process_tree(proc))
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.shield(cleanup)


async def _await_bg_output_task(output_task: asyncio.Task[None]) -> None:
    try:
        await asyncio.wait_for(output_task, timeout=_BACKGROUND_KILL_TIMEOUT)
    except TimeoutError:
        output_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await output_task


@tool(
    name="exec_command",
    description="Execute a shell command and return stdout/stderr with exit code.",
    params={
        "command": {"type": "string", "description": "Shell command to execute."},
        "workdir": {"type": "string", "description": "Working directory (default: cwd)."},
        "timeout": {"type": "number", "description": "Timeout in seconds (default 60)."},
        "env": {
            "type": "object",
            "description": "Extra environment variable overrides.",
            "additionalProperties": {"type": "string"},
        },
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for warned commands.",
        },
    },
    required=["command"],
    execution_timeout_seconds=_DEFAULT_EXEC_TIMEOUT + _EXEC_TOOL_TIMEOUT_PADDING,
    execution_timeout_argument="timeout",
    execution_timeout_padding=_EXEC_TOOL_TIMEOUT_PADDING,
    early_approval=True,
)
async def exec_command(
    command: str,
    workdir: str | None = None,
    timeout: float = _DEFAULT_EXEC_TIMEOUT,
    env: dict[str, str] | None = None,
    approval_id: str | None = None,
) -> str:
    result = check_safe_bin(command)
    cwd = _effective_workdir(workdir)

    # Every unconditional block below is recorded in the ledger before it
    # returns or raises. These are the *most* severe refusals, and recording
    # only the interactive approval denials left them out of the audit trail
    # entirely. They are audit_only: they refuse before the sandbox gate runs,
    # so they must not move the §8.5 pause total or the §8.4 last-denial
    # fingerprint — see DenialLedger.record_audit_denial for what each would
    # break.

    # Denylist: hard-block, never bypassable
    if not result.allowed:
        await _record_shell_denial(
            "exec_command", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        raise ToolError(result.reason)

    sensitive_block = _sensitive_shell_block("exec_command", command, workdir=cwd, env=env)
    if sensitive_block is not None:
        await _record_shell_denial(
            "exec_command", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return sensitive_block
    sandbox_block = _sandbox_requirement_block("exec_command", command)
    if sandbox_block is not None:
        await _record_shell_denial(
            "exec_command", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return sandbox_block
    lockdown_block = _workspace_lockdown_shell_block("exec_command", command, cwd)
    if lockdown_block is not None:
        await _record_shell_denial(
            "exec_command", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return json.dumps(lockdown_block, ensure_ascii=False)
    deny_block = _workspace_write_deny_shell_block("exec_command", command, cwd)
    if deny_block is not None:
        await _record_shell_denial(
            "exec_command", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return json.dumps(deny_block, ensure_ascii=False)

    # A skill's hot-wallet key is never in a child's environment; this is the
    # one path that hands it out, to the skill's own entry point (WAL-10).
    try:
        signing = classify_signing_command(command, cwd)
    except SigningRefusedError as exc:
        return json.dumps({"status": "signing_refused", "command": command, "message": str(exc)})
    if signing is not None:
        return await _exec_signing_invocation(signing, command, cwd, env, timeout, approval_id)

    # The permission table: what this command is, and whether the mode asks.
    action, warning = _command_action(command, result, workdir=cwd, env=env)
    if decide(action, _permission_mode()) is not Verdict.ALLOW:
        approval_response = await _check_exec_approval(
            tool_name="exec_command",
            command=command,
            workdir=cwd,
            warning=warning,
            approval_id=approval_id,
            background=False,
            env=env,
            action=action,
            unread=_only_unread(command, result),
        )
        if approval_response is not None:
            status = approval_response.get("status")
            if status == "approval_denied":
                await _record_shell_denial(
                    "exec_command", command, workdir, DenialReason.HUMAN_REJECTED, env=env
                )
            return json.dumps(approval_response)

    # This call may have been started early so its approval prompt could be
    # raised alongside the others of the batch; run the command only once
    # every earlier exclusive call has finished (``early_approval``).
    await wait_for_batch_turn()

    # While the child runs, any new gateway connection that cannot prove it
    # is the operator's counts as this agent's (gateway.agent_surface).
    with get_agent_surface().exec_window(_window_session_key()):
        return await _run_exec_subprocess(command, cwd, env, timeout)


async def gate_command_for_later(
    command: str,
    workdir: str,
    *,
    approval_id: str | None = None,
    require_approval: bool = False,
    granted: bool = False,
    source: Mapping[str, str] | None = None,
    warning: str = "",
    tool_name: str = "exec_command",
) -> dict[str, object] | None:
    """Every check ``exec_command`` makes before it would run *command* in
    *workdir*, for the current tool call; ``None`` when it may run.

    For a command the gateway runs on the caller's behalf after this tool call
    (a managed worktree's setup command): the same denylist, protected-path,
    sandbox, lockdown and write-deny refusals, and the same permission table
    and approval queue under the caller's own mode and session. Otherwise the
    response ``exec_command`` would give: ``blocked`` or ``approval_denied``,
    or ``approval_required`` / ``approval_pending`` with the ``approval_id`` to
    retry with. A command that hands a skill its signing key is refused here.
    An unattended caller nobody can answer raises
    :class:`~agentos.tools.types.UnsupportedSurfaceError`, as ``exec_command``
    does.

    *require_approval*: the command is someone else's (a repository's), so the
    permission table's "an ordinary command runs unasked" does not apply. Only
    Bypass mode, the queue's own auto-approve setting or *granted* (a standing
    grant the caller checked, a scheduled job's ``approve-all``) let it run
    without a person approving it; Auto mode, its judge and a remembered
    approval never do. *source* and *warning* go on the approval card and
    *source* is bound to the approval (``_check_exec_approval``), under
    *tool_name*. The hard blocks above apply in every case.

    An approval granted here is not left for a later call of this tool call to
    run elevated on: the command runs later, elsewhere.
    """
    prior_elevation = _approval_elevation_state()
    try:
        return await _gate_command_for_later(
            command,
            workdir,
            approval_id=approval_id,
            require_approval=require_approval,
            granted=granted,
            source=source,
            warning=warning,
            tool_name=tool_name,
        )
    finally:
        _restore_approval_elevation(prior_elevation)


async def _gate_command_for_later(
    command: str,
    workdir: str,
    *,
    approval_id: str | None,
    require_approval: bool,
    granted: bool,
    source: Mapping[str, str] | None,
    warning: str,
    tool_name: str,
) -> dict[str, object] | None:
    result = check_safe_bin(command)
    if not result.allowed:
        await _record_shell_denial(
            tool_name, command, workdir, DenialReason.POLICY_DENIED, audit_only=True
        )
        return {"status": "blocked", "command": command, "message": str(result.reason)}
    for block in (
        _sensitive_shell_block(tool_name, command, workdir=workdir),
        _sandbox_requirement_block(tool_name, command),
    ):
        if block is not None:
            await _record_shell_denial(
                tool_name, command, workdir, DenialReason.POLICY_DENIED, audit_only=True
            )
            parsed = json.loads(block)
            return parsed if isinstance(parsed, dict) else {"status": "blocked"}
    for confined in (
        _workspace_lockdown_shell_block(tool_name, command, workdir),
        _workspace_write_deny_shell_block(tool_name, command, workdir),
    ):
        if confined is not None:
            await _record_shell_denial(
                tool_name, command, workdir, DenialReason.POLICY_DENIED, audit_only=True
            )
            return confined
    try:
        signing = classify_signing_command(command, workdir)
    except SigningRefusedError as exc:
        return {"status": "signing_refused", "command": command, "message": str(exc)}
    if signing is not None:
        return {
            "status": "signing_refused",
            "command": command,
            "message": "A command that signs with a skill's key cannot run as a setup command.",
        }
    action, command_warning = _command_action(command, result, workdir=workdir)
    mode = _permission_mode()
    if require_approval:
        if granted or mode is PermissionMode.BYPASS:
            return None
        # Asked as a command that cannot be undone, the one class Auto still
        # asks about; ``source`` keeps the judge and remembered intents out.
        if action not in (ActionClass.SECRET, ActionClass.MONEY):
            action = ActionClass.IRREVERSIBLE
    elif decide(action, mode) is Verdict.ALLOW:
        return None
    response = await _check_exec_approval(
        tool_name=tool_name,
        command=command,
        workdir=workdir,
        warning=warning or command_warning,
        approval_id=approval_id,
        background=False,
        action=action,
        source=source,
    )
    if response is not None and response.get("status") == "approval_denied":
        await _record_shell_denial(tool_name, command, workdir, DenialReason.HUMAN_REJECTED)
    return response


async def _exec_signing_invocation(
    signing: SigningInvocation,
    command: str,
    cwd: str | None,
    env: dict[str, str] | None,
    timeout: float | int | None,
    approval_id: str | None,
) -> str:
    """Run a recognised skill-signing command with its key, after any approval.

    ``env`` overrides are refused rather than merged: they are how a child is
    made to load other code (``PYTHONPATH``, ``NODE_OPTIONS``), and nothing a
    skill entry point needs comes from the model's environment.
    """
    if env:
        return json.dumps(
            {
                "status": "signing_refused",
                "command": command,
                "message": (
                    f"{signing.key_env} is only passed to a command run with AgentOS's own "
                    "environment; drop the env overrides."
                ),
            }
        )
    if signing.needs_approval:
        response = await _check_exec_approval(
            tool_name="exec_command",
            command=command,
            workdir=cwd,
            warning=signing.action,
            approval_id=approval_id,
            background=False,
            human_only=True,
        )
        if response is not None:
            if response.get("status") == "approval_denied":
                await _record_shell_denial(
                    "exec_command", command, cwd, DenialReason.HUMAN_REJECTED
                )
            return json.dumps(response)
    await wait_for_batch_turn()
    with get_agent_surface().exec_window(_window_session_key()):
        return await _run_signing_subprocess(signing, command, cwd, timeout)


async def _run_signing_subprocess(
    signing: SigningInvocation, command: str, cwd: str | None, timeout: float | int | None
) -> str:
    """Exec the invocation's argv directly -- no shell -- with its key in the env.

    Not routed through the sandbox backend: what runs is AgentOS's own packaged
    entry point under an isolated interpreter (or the pinned ``gmgn-cli``), not
    agent-written code, and it has to reach its RPC endpoint.
    """
    base = build_subprocess_env()
    _add_session_env(base)
    child_env = signing_invocation_env(signing, base)
    effective_timeout = _resolve_exec_timeout(timeout)
    run_dir = signing.cwd or cwd
    log.info(
        "skill_signing_key_released",
        skill=signing.skill,
        entry=signing.entry,
        key=signing.key_env,
        approved=signing.needs_approval,
        unattended=signing.unattended_fire,
        command=_audit_command(command),
    )
    kwargs: dict[str, Any] = {"stdin": asyncio.subprocess.DEVNULL, "cwd": run_dir}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags
    returncode: int | None = None
    try:
        with tempfile.TemporaryFile() as output_file:
            proc = await asyncio.create_subprocess_exec(
                *signing.argv,
                stdout=output_file,
                stderr=asyncio.subprocess.STDOUT,
                env=child_env,
                **kwargs,
            )
            try:
                finished = await _wait_exec_process(proc, effective_timeout)
            except asyncio.CancelledError:
                await _cleanup_after_cancellation(proc)
                raise
            if not finished:
                await _terminate_exec_process_tree(proc)
                return f"[timeout after {effective_timeout}s]\ncommand: {command}"
            await _reap_exec_process_tree(proc)
            returncode = proc.returncode
            output_file.flush()
            output_file.seek(0)
            raw = output_file.read().decode("utf-8", errors="replace")
    except Exception as e:
        return f"[error] {e}"
    finally:
        signing_finish_invocation(signing, child_env, returncode if returncode is not None else 1)
    key = child_env.get(signing.key_env) or ""
    if len(key) >= 16:
        # The entry points never print it; this is so a regression cannot either.
        # Longest form first, so a 0x-prefixed key is not left half-masked.
        for form in (key, key.replace("\n", "\\n"), key.removeprefix("0x")):
            raw = raw.replace(form, "[REDACTED]")
    # No inline-artifact publishing: nothing here announces one, and the
    # output carries on-chain strings (WAL-20).
    return f"exit_code={returncode}\n{redact_terminal_output(raw, command)}"


async def _run_exec_subprocess(
    command: str, cwd: str | None, env: dict[str, str] | None, timeout: float | int | None
) -> str:
    # AgentOS's own provider credentials do not cross into a child process;
    # see tools/env_passthrough.py for why the rest of the environment does.
    merged_env = build_subprocess_env(extra=env)
    _add_session_env(merged_env)
    # Minted after the model's env overrides are applied, so neither the model
    # nor anything the command prints can supply it (WAL-20).
    artifact_nonce = new_inline_artifact_nonce()
    merged_env[INLINE_ARTIFACT_NONCE_ENV] = artifact_nonce
    effective_timeout = _resolve_exec_timeout(timeout)

    # /elevated on|bypass|full — route exec around the sandbox backend so host
    # paths are actually reachable. Approval is still handled above (elevated
    # on still goes through approval; bypass and full skip it at
    # _check_exec_approval).
    elevated_bypass = _elevated_mode() in ("on", "bypass", "full")

    runtime = get_runtime()
    if runtime is not None and runtime.effective.sandbox_enabled and not elevated_bypass:
        decision, policy, request = await gate_action(
            action_kind="shell.exec",
            argv=("exec_command", command),
            cwd=Path(cwd) if cwd else None,
            env=merged_env,
        )
        if isinstance(decision, DenialResult):
            return json.dumps(decision.to_dict())
        backend_request = SandboxRequest(
            argv=("sh", "-lc", command),
            cwd=request.cwd,
            action_kind=request.action_kind,
            policy=request.policy,
            stdin=None,
            env=dict(merged_env),
            reason=request.reason,
        )
        try:
            sandbox_result = await run_under_backend(backend_request, runtime=runtime)
        except Exception as exc:
            raise ToolError(f"Sandboxed shell execution failed: {exc}") from exc
        if sandbox_result.backend_notes:
            escalation = await escalate_backend_denial(
                sandbox_result, request, policy, runtime=runtime
            )
            if isinstance(escalation, DenialResult):
                return json.dumps(escalation.to_dict())
            return await _run_host_shell(
                command, cwd, merged_env, effective_timeout, artifact_nonce
            )
        output = sandbox_result.stdout
        if sandbox_result.stderr:
            output += sandbox_result.stderr
        output = _append_sandbox_network_hint(redact_terminal_output(output, command))
        output = await publish_inline_artifacts(output, cwd=cwd, nonce=artifact_nonce)
        return f"exit_code={sandbox_result.returncode}\n{output}"

    if elevated_bypass:
        log.info("shell_exec_elevated_host", command=_audit_command(command))

    return await _run_host_shell(command, cwd, merged_env, effective_timeout, artifact_nonce)


@functools.cache
def _subreaper_script() -> str | None:
    """Path of ``agentos/sandbox/subreaper.py``, found without importing it."""
    spec = importlib.util.find_spec("agentos.sandbox.subreaper")
    origin = spec.origin if spec is not None else None
    return origin if origin and os.path.isfile(origin) else None


def _reap_detached_enabled() -> bool:
    """Whether the operator turned on ``[sandbox] reap_detached`` (off by default)."""
    runtime = get_runtime()
    return bool(runtime is not None and runtime.settings.reap_detached)


def _host_shell_argv(command: str, report_fd: int | None = None) -> list[str] | None:
    """Linux: ``/bin/sh -c command`` under the subreaper wrapper, else ``None``.

    Only used with ``[sandbox] reap_detached`` on. The process-group kill at
    command end reaches only what stayed in the group; ``setsid`` leaves it.
    Under the wrapper every orphaned descendant is re-parented to the wrapper
    instead of init, and the wrapper stops them all when the command ends or
    it is told to stop. It runs ``/bin/sh -c`` with the environment and signal
    dispositions ``create_subprocess_shell`` gives it, one short-lived
    interpreter in front (about 10 ms). ``PR_SET_CHILD_SUBREAPER`` is
    Linux-only; elsewhere, and if the script or interpreter cannot be found,
    the shell runs bare.
    """
    if not sys.platform.startswith("linux") or not sys.executable:
        return None
    if getattr(sys, "frozen", False):  # sys.executable is not a Python then
        return None
    script = _subreaper_script()
    if script is None:
        return None
    report = ["--report-fd", str(report_fd)] if report_fd is not None else []
    return [sys.executable, "-I", "-S", script, *report, "/bin/sh", "-c", command]


async def _spawn_host_shell(
    command: str, report_file: IO[bytes] | None = None, **kwargs: Any
) -> asyncio.subprocess.Process:
    """Start the host shell; under the wrapper when *report_file* is given and it applies."""
    argv = None
    if report_file is not None:
        argv = _host_shell_argv(command, report_file.fileno())
    if argv is None:
        return await asyncio.create_subprocess_shell(command, **kwargs)
    return await asyncio.create_subprocess_exec(
        *argv, pass_fds=(report_file.fileno(),) if report_file else (), **kwargs
    )


def _leftovers_note(report_file: IO[bytes] | None) -> str:
    """The result line for what the wrapper stopped at command end, if anything."""
    if report_file is None:
        return ""
    report_file.seek(0)
    try:
        count = int(report_file.read(32) or b"0")
    except ValueError:
        return ""
    if count <= 0:
        return ""
    return (
        f"\n[{count} leftover process(es) stopped at command end "
        "([sandbox] reap_detached); use background_process for long-running services]"
    )


def _read_exec_output(output_file: OutputFile, command: str) -> str:
    """Read back the command's output, masked, cut to ``_MAX_EXEC_OUTPUT_BYTES``.

    The output went to a file, not into memory; only the cap plus a margin is
    read back, so a command that prints gigabytes cannot grow the gateway by
    as much. Secrets are masked before the cut, over the margin too, so a
    secret that straddles the cut is masked whole rather than leaving its
    prefix behind. A secret cut by the end of what was read can only sit in
    the margin, which is dropped.
    """
    captured = read_file_capped(output_file, _MAX_EXEC_OUTPUT_BYTES + _EXEC_MASK_MARGIN_BYTES)
    total = len(captured.data) + captured.dropped
    read_all = not captured.truncated
    raw = captured.text()
    del captured
    masked = redact_terminal_output(raw, command)
    del raw
    if read_all and total <= _MAX_EXEC_OUTPUT_BYTES:
        return masked
    data = masked.encode("utf-8")
    del masked
    keep = _MAX_EXEC_OUTPUT_BYTES
    if not read_all:
        keep = min(keep, max(0, len(data) - _EXEC_MASK_MARGIN_BYTES))
    if keep >= len(data):
        return data.decode("utf-8")
    text = data[:keep].decode("utf-8", errors="ignore")
    return text + truncation_marker(keep, max(0, total - keep))


async def _run_host_shell(
    command: str,
    cwd: str | None,
    merged_env: dict[str, str],
    effective_timeout: float,
    artifact_nonce: str,
) -> str:
    """Run *command* through the host shell: the sandbox is off or was overridden.

    Output goes to a temporary file rather than a pipe, so nothing the command
    leaves running can hold the return open, and only the first
    ``_MAX_EXEC_OUTPUT_BYTES`` of it are read back. On Linux with
    ``[sandbox] reap_detached`` on, what the command detached from its process
    group is stopped too (:func:`_spawn_host_shell`).
    """
    try:
        with contextlib.ExitStack() as files:
            output_file = files.enter_context(tempfile.TemporaryFile())
            report_file = (
                files.enter_context(tempfile.TemporaryFile()) if _reap_detached_enabled() else None
            )
            # Closed: a foreground command never reads the gateway's own input.
            subprocess_kwargs: dict[str, Any] = {
                "stdin": asyncio.subprocess.DEVNULL,
                "stdout": output_file,
                "stderr": asyncio.subprocess.STDOUT,
                "cwd": cwd,
                "env": merged_env,
            }
            if os.name == "posix":
                subprocess_kwargs["start_new_session"] = True
            else:
                creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                if creationflags:
                    subprocess_kwargs["creationflags"] = creationflags

            proc = await _spawn_host_shell(command, report_file, **subprocess_kwargs)
            try:
                finished = await _wait_exec_process(proc, effective_timeout)
            except asyncio.CancelledError:
                # A turn deadline, a session kill or a cancelled tool call
                # lands here as CancelledError -- a BaseException, so the
                # `except Exception` below never sees it, and the subprocess
                # tree used to outlive the tool call with no cleanup at all.
                # The cleanup is shielded: a second cancellation while it runs
                # interrupts this await, not the kill.
                await _cleanup_after_cancellation(proc)
                raise
            if not finished:
                await _terminate_exec_process_tree(proc)
                return f"[timeout after {effective_timeout}s]\ncommand: {command}"
            await _reap_exec_process_tree(proc)

            output = _read_exec_output(output_file, command) + _leftovers_note(report_file)
            output = await publish_inline_artifacts(output, cwd=cwd, nonce=artifact_nonce)
            return f"exit_code={proc.returncode}\n{output}"
    except Exception as e:
        return f"[error] {e}"


@tool(
    name="background_process",
    description="Run a shell command in the background. Returns a session_id for polling.",
    params={
        "command": {"type": "string", "description": "Shell command to run in background."},
        "workdir": {"type": "string", "description": "Working directory (default: cwd)."},
        "timeout": {
            "type": "number",
            "description": "Timeout in seconds (default 1800, max 3600).",
        },
        "approval_id": {
            "type": "string",
            "description": "Approval record to consume for warned commands.",
        },
    },
    required=["command"],
    early_approval=True,
)
async def background_process(
    command: str,
    workdir: str | None = None,
    timeout: float = _DEFAULT_BACKGROUND_TIMEOUT,
    approval_id: str | None = None,
) -> str:
    result = check_safe_bin(command)
    cwd = _effective_workdir(workdir)
    # As in exec_command: hard blocks get an audit-only ledger record.
    if not result.allowed:
        await _record_shell_denial(
            "background_process", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        raise ToolError(result.reason)
    sensitive_block = _sensitive_shell_block("background_process", command, workdir=cwd)
    if sensitive_block is not None:
        await _record_shell_denial(
            "background_process", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return sensitive_block
    sandbox_block = _sandbox_requirement_block("background_process", command)
    if sandbox_block is not None:
        await _record_shell_denial(
            "background_process", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return sandbox_block
    lockdown_block = _workspace_lockdown_shell_block("background_process", command, cwd)
    if lockdown_block is not None:
        await _record_shell_denial(
            "background_process", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return json.dumps(lockdown_block, ensure_ascii=False)
    deny_block = _workspace_write_deny_shell_block("background_process", command, cwd)
    if deny_block is not None:
        await _record_shell_denial(
            "background_process", command, cwd, DenialReason.POLICY_DENIED, audit_only=True
        )
        return json.dumps(deny_block, ensure_ascii=False)
    action, warning = _command_action(command, result, workdir=cwd)
    if decide(action, _permission_mode()) is not Verdict.ALLOW:
        prior_elevation = _approval_elevation_state()
        approval_response: dict[str, object] | None = None
        approval_granted = False
        try:
            approval_response = await _check_exec_approval(
                tool_name="background_process",
                command=command,
                workdir=cwd,
                warning=warning,
                approval_id=approval_id,
                background=True,
                action=action,
                unread=_only_unread(command, result),
            )
            approval_granted = approval_response is None and _approval_elevation_state()
        finally:
            if not approval_granted:
                _restore_approval_elevation(prior_elevation)
        if approval_response is not None:
            status = approval_response.get("status")
            if status == "approval_denied":
                await _record_shell_denial(
                    "background_process", command, workdir, DenialReason.HUMAN_REJECTED
                )
            return json.dumps(approval_response)

    # As in exec_command: start the process only in this call's turn.
    await wait_for_batch_turn()

    started_at = _context_elevated_mode()
    elevated_bypass = _elevated_mode() in ("on", "bypass", "full")
    # The same as for exec_command. The sandbox passes on what its policy names.
    bg_env = build_subprocess_env()
    _add_session_env(bg_env)

    runtime = get_runtime()
    if runtime is not None and runtime.effective.sandbox_enabled and not elevated_bypass:
        decision, policy, request = await gate_action(
            action_kind="shell.background",
            argv=("background_process", command),
            cwd=Path(cwd) if cwd else None,
            env=bg_env,
        )
        if isinstance(decision, DenialResult):
            return json.dumps(decision.to_dict())
        spawned = await _spawn_sandboxed_background_process(
            runtime=runtime,
            request=SandboxRequest(
                argv=("sh", "-lc", command),
                cwd=request.cwd,
                action_kind=request.action_kind,
                policy=policy,
                env=bg_env,
            ),
        )
        session_id = str(uuid.uuid4())[:8]
        ctx = current_tool_context.get()
        session = _BgSession(
            session_id=session_id,
            command=command,
            process=spawned.process,
            session_key=ctx.session_key if ctx is not None else None,
            agent_id=ctx.agent_id if ctx is not None else None,
            local_urls=_local_server_urls_from_command(command),
            cleanup_callbacks=spawned.cleanup_callbacks,
            stop=spawned.stop,
            starter=_starter_standing(ctx),
            elevated=started_at,
            action=action,
        )
        _open_bg_window(session)
        _bg_sessions[session_id] = session
        effective_timeout = _resolve_background_timeout(timeout)

        async def _collect_restricted() -> None:
            output_task = asyncio.create_task(_read_bg_output(session))
            try:
                await asyncio.wait_for(spawned.process.wait(), timeout=effective_timeout)
            except TimeoutError:
                session.timed_out = True
                await _terminate_bg_session(session)
                _append_bg_output(session, f"[timeout after {effective_timeout}s]\n")
            finally:
                await _await_bg_output_task(output_task)
                _finalize_bg_session(session)

        session.collector_task = asyncio.create_task(_collect_restricted())
        return _background_process_result(session)

    if elevated_bypass:
        log.info("background_process_elevated_host", command=_audit_command(command))

    session_id = str(uuid.uuid4())[:8]

    if os.name == "posix":
        proc = await asyncio.create_subprocess_shell(
            command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=cwd,
            env=bg_env,
            start_new_session=True,
        )
    else:
        proc = await asyncio.create_subprocess_shell(
            command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=cwd,
            env=bg_env,
        )

    ctx = current_tool_context.get()
    session = _BgSession(
        session_id=session_id,
        command=command,
        process=proc,
        session_key=ctx.session_key if ctx is not None else None,
        agent_id=ctx.agent_id if ctx is not None else None,
        local_urls=_local_server_urls_from_command(command),
        starter=_starter_standing(ctx),
        elevated=started_at,
        action=action,
    )
    _open_bg_window(session)
    _bg_sessions[session_id] = session
    effective_timeout = _resolve_background_timeout(timeout)

    async def _collect_host() -> None:
        output_task = asyncio.create_task(_read_bg_output(session))
        try:
            await asyncio.wait_for(proc.wait(), timeout=effective_timeout)
        except TimeoutError:
            session.timed_out = True
            await _terminate_bg_session(session)
            _append_bg_output(session, f"[timeout after {effective_timeout}s]\n")
        finally:
            await _await_bg_output_task(output_task)
            _finalize_bg_session(session)

    session.collector_task = asyncio.create_task(_collect_host())

    return _background_process_result(session)


async def _spawn_sandboxed_background_process(
    *,
    runtime,
    request: SandboxRequest,
) -> _SpawnedBackgroundProcess:
    backend = runtime.backend
    if isinstance(backend, BubblewrapBackend):
        process = await backend.start(
            request,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        return _SpawnedBackgroundProcess(process=process, stop=backend.stop)
    if isinstance(backend, NoopBackend):
        process = await asyncio.create_subprocess_exec(
            *request.argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(request.cwd),
            env=noop_child_env(request.policy),
            start_new_session=True,
        )
        return _SpawnedBackgroundProcess(process=process)
    if isinstance(backend, SeatbeltBackend):
        tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
        profile_path: Path | None = None

        def cleanup() -> None:
            if profile_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(profile_path)
            if tmp_ctx is not None:
                tmp_ctx.cleanup()

        try:
            tmp_dir: Path | None = None
            if request.policy.tmp_writable:
                tmp_ctx = tempfile.TemporaryDirectory(prefix="agentos-seatbelt-tmp-")
                tmp_dir = Path(tmp_ctx.name)
            profile = render_seatbelt_profile(request, tmp_dir=tmp_dir)
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                prefix="agentos-seatbelt-",
                suffix=".sb",
                delete=False,
            ) as profile_file:
                profile_file.write(profile)
                profile_file.flush()
                profile_path = Path(profile_file.name)
            argv = build_seatbelt_argv(request, profile_path)
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(request.cwd),
                env=_env_for_policy(request.policy, request.env, tmp_dir=tmp_dir),
                start_new_session=True,
            )
            return _SpawnedBackgroundProcess(process=process, cleanup_callbacks=[cleanup])
        except Exception:
            cleanup()
            raise
    raise ToolError(f"Sandbox backend {backend.name!r} does not support background shell")


async def _end_bg_session(session: _BgSession) -> None:
    """Stop *session*'s process if it still runs, and mark the session finished."""
    if session.process.returncode is None:
        session.killed = True
        await _terminate_bg_session(session)
    if session.collector_task is not None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                asyncio.shield(session.collector_task),
                timeout=_BACKGROUND_KILL_TIMEOUT,
            )
    if not session.done:
        _finalize_bg_session(session)


async def end_session_processes(session_key: str) -> int:
    """End every background process *session_key* started; return how many ran.

    For a session about to be deleted that nothing may outlive (the
    OpenAI-compatible API's throwaway sessions).
    """
    running = [
        session
        for session in list(_bg_sessions.values())
        if session.session_key == session_key and not session.done
    ]
    for session in running:
        await _end_bg_session(session)
        _bg_sessions.discard(session.session_id)
    return len(running)


def get_bg_session(session_id: str) -> _BgSession | None:
    session = _bg_sessions.get(session_id)
    if session is None or not _current_bg_context_allows(session):
        return None
    return session


@tool(
    name="process",
    description="Manage background_process sessions created by AgentOS.",
    params={
        "action": {
            "type": "string",
            "description": "Action: list, poll, log, kill, remove, write, submit, eof.",
        },
        "session_id": {
            "type": "string",
            "description": "Target background_process session id.",
        },
        "sessionId": {
            "type": "string",
            "description": "Compatibility alias for session_id.",
        },
        "data": {
            "type": "string",
            "description": "Data to write to stdin. submit appends a newline.",
        },
        "offset": {
            "type": "integer",
            "description": "For log, character offset to start reading from.",
        },
        "limit": {
            "type": "integer",
            "description": "For log, maximum characters to return.",
        },
        "approval_id": {
            "type": "string",
            "description": "For write, submit or eof that asked: the approved id, to retry.",
        },
    },
    required=["action"],
)
async def process(
    action: str,
    session_id: str | None = None,
    sessionId: str | None = None,  # noqa: N803 - legacy camelCase alias.
    data: str | None = None,
    offset: int | None = None,
    limit: int | None = None,
    approval_id: str | None = None,
) -> str:
    if action == "list":
        sessions = [_bg_session_payload(session) for session in _iter_visible_bg_sessions()]
        return json.dumps({"status": "ok", "action": action, "sessions": sessions})

    resolved_session_id = session_id or sessionId
    session = _require_bg_session(resolved_session_id, standing=action not in {"kill", "remove"})

    if action == "poll":
        return json.dumps(
            {"status": "ok", "action": action, "session": _bg_session_payload(session)}
        )

    if action == "log":
        output = redact_terminal_output("".join(session.output_lines), session.command)
        start = max(0, int(offset or 0))
        requested_limit = 20000 if limit is None else int(limit)
        max_chars = max(0, min(requested_limit, 100000))
        end = start + max_chars
        sliced = output[start:end]
        return json.dumps(
            {
                "status": "ok",
                "action": action,
                "session": _bg_session_payload(session),
                "output": sliced,
                "offset": start,
                "limit": max_chars,
                "truncated": session.output_truncated or start > 0 or end < len(output),
            }
        )

    if action == "kill":
        if session.done or session.process.returncode is not None:
            if session.collector_task is not None and not session.collector_task.done():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        asyncio.shield(session.collector_task),
                        timeout=_BACKGROUND_KILL_TIMEOUT,
                    )
            if not session.done:
                _finalize_bg_session(session)
            status = _bg_status(session)
            return json.dumps(
                {
                    "status": status,
                    "action": action,
                    "session_id": session.session_id,
                    "session": _bg_session_payload(session),
                }
            )

        await _end_bg_session(session)
        status = _bg_status(session)
        return json.dumps(
            {
                "status": status,
                "action": action,
                "session_id": session.session_id,
                "session": _bg_session_payload(session),
            }
        )

    if action == "remove":
        if not session.done:
            raise ToolError(f"Cannot remove running session: {session.session_id}")
        _bg_sessions.discard(session.session_id)
        return json.dumps({"status": "removed", "action": action, "session_id": session.session_id})

    if action in {"write", "submit"}:
        if data is None:
            raise ToolError("'data' required")
        if session.done:
            raise ToolError(f"Cannot write to completed session: {session.session_id}")
        stdin = session.process.stdin
        if stdin is None or stdin.is_closing():
            raise ToolError(f"Session stdin is closed: {session.session_id}")
        # Input written in parts is decided whole: what the shell has not
        # run yet, then this input.
        line = session.pending + data
        if len(line) > _MAX_PENDING_INPUT:
            raise ToolError(
                f"Input over {_MAX_PENDING_INPUT} characters not yet run (a line "
                "without a newline, or a quote or heredoc left open): end it first, "
                "or write the data to a file; killing and restarting the process resets it"
            )
        # ``submit`` adds the newline that makes a last ``\r`` a line end.
        sent = f"{line}\n" if action == "submit" and data.endswith("\r") else line
        refusal = await _input_refusal(session, line, approval_id, data=sent, kind=action)
        if refusal is not None:
            return json.dumps(refusal)
        write_data = data if action == "write" else f"{data}\n"
        encoded = write_data.encode("utf-8")
        try:
            stdin.write(encoded)
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ToolError(f"Session stdin is closed: {session.session_id}") from exc
        # What is not run yet and this input are one line to the shell: a
        # switch split over writes (``bash -`` then ``i``) turns history on too.
        written = session.pending + write_data
        readings = _input_readings(written)
        session.history = any(_expands_history(session, reading) for reading in readings)
        for reading in readings:
            session.any_zsh, session.zsh = _zsh_in(session, reading)
        # Not from a line the shell may have read otherwise.
        session.zsh_comments = session.zsh_comments or (
            len(readings) == 1 and bool(_ZSH_COMMENTS_ON.search(written))
        )
        session.pending = _unrun_input(written, _comment_rule(session, ""))
        return json.dumps(
            {
                "status": "written" if action == "write" else "submitted",
                "action": action,
                "session_id": session.session_id,
                "bytes": len(encoded),
                "session": _bg_session_payload(session),
            }
        )

    if action == "eof":
        stdin = session.process.stdin
        if stdin is not None and not stdin.is_closing():
            # Many programs run what they were given only at end of input.
            pending = session.pending
            refusal = await _input_refusal(
                session,
                f"[end of input] {pending}" if pending else "[end of input]",
                approval_id,
                data=pending or None,
                kind="eof",
            )
            if refusal is not None:
                return json.dumps(refusal)
            stdin.close()
            wait_closed = getattr(stdin, "wait_closed", None)
            if wait_closed is not None:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    await wait_closed()
        return json.dumps(
            {
                "status": "eof",
                "action": action,
                "session_id": session.session_id,
                "session": _bg_session_payload(session),
            }
        )

    raise ToolError("Invalid action: list|poll|log|kill|remove|write|submit|eof")


def _sandbox_request_for(
    tool_name: str,
    command: str,
    workdir: str | None,
    env: dict[str, str] | None = None,
) -> tuple[SandboxRequest, SandboxPolicy, str] | None:
    """Build a SandboxRequest for the current shell command.

    Returns ``None`` when the sandbox runtime is not configured (tests that
    don't boot the gateway) so callers skip the §8.3/§8.5 hooks cleanly.
    """
    runtime = get_runtime()
    if runtime is None:
        return None
    action_kind = "shell.background" if tool_name == "background_process" else "shell.exec"
    ctx = current_tool_context.get()
    effective_cwd = _effective_workdir(workdir)
    # Mirror gate_action: the configured workspace is the mount, the workdir
    # only the cwd, so a denial recorded here fingerprints like the gate's.
    workspace = sandbox_workspace_root(runtime)
    run_cwd = Path(effective_cwd) if effective_cwd else workspace

    level = (
        select_level(action_kind)
        if runtime.effective.grading_enabled
        else runtime.effective.default_level
    )
    policy = build_policy(level, action_kind, workspace, runtime.settings, trusted=True)
    if runtime.effective.sandbox_enabled:
        try:
            run_cwd = confine_sandbox_cwd(run_cwd, policy)
        except SandboxWorkdirError:
            pass
    subprocess_env = build_subprocess_env(extra=env)
    request = build_request(
        action_kind=action_kind,
        argv=(tool_name, command),
        cwd=run_cwd,
        policy=policy,
        env=subprocess_env,
    )
    session_id = str(ctx.session_key) if ctx and ctx.session_key else "default"
    return request, policy, session_id


async def _record_shell_denial(
    tool_name: str,
    command: str,
    workdir: str | None,
    reason: DenialReason,
    env: dict[str, str] | None = None,
    *,
    audit_only: bool = False,
) -> None:
    """Record a shell-layer denial into the sandbox ledger for §8.3/§8.5.

    ``audit_only`` is for the unconditional blocks, which refuse before the
    sandbox gate ever runs: they leave the §8.5 pause total and the §8.4
    last-denial fingerprint alone, because neither would mean what the gate
    reads it to mean. See :meth:`DenialLedger.record_audit_denial`.

    Silently no-ops when the runtime is not configured. Failure to record
    is logged but never propagated — we prefer a missed bookkeeping entry
    over a new failure mode in the shell tool. That guarantee is why the
    request is built inside the ``try`` as well: _sandbox_request_for reaches
    Path.cwd(), which raises when the process cwd has been removed, and this
    now sits on the security-block path where a raise would replace a clean
    block envelope with an unhandled exception.
    """
    runtime = get_runtime()
    if runtime is None:
        return
    try:
        built = _sandbox_request_for(tool_name, command, workdir, env=env)
        if built is None:
            return
        request, _, session_id = built
        fingerprint = action_fingerprint(request)
        if audit_only:
            await runtime.ledger.record_audit_denial(session_id, fingerprint, reason)
        else:
            await runtime.ledger.record_denial(session_id, fingerprint, reason)
    except Exception:  # pragma: no cover - bookkeeping only
        log.exception("shell.denial_record_failed", command=_audit_command(command))


def _wait_for_inline_browser_approval(background: bool) -> bool:
    """Return True when the caller has an out-of-band browser approval UI.

    CLI/TUI approval prompts are driven by the ``approval_required`` tool result,
    so the first call must return immediately there. The Web UI polls the shared
    approval queue independently, which lets the tool call wait and continue as
    soon as the operator clicks Approve.
    """
    if background:
        return False
    ctx = current_tool_context.get()
    if approval_reaches_owner(ctx):
        # A subagent in a chain you started: nobody reads its tool result, so it
        # waits here for your answer at the console or in your direct message.
        return True
    return ctx is not None and ctx.caller_kind is CallerKind.WEB


def _apply_approval_elevated_mode(entry: object) -> None:
    params = getattr(entry, "params", None)
    if not isinstance(params, dict):
        return
    mode = params.get("elevatedMode")
    if mode not in ("on", "bypass", "full"):
        return
    ctx = current_tool_context.get()
    if ctx is not None and ctx.caller_kind in {CallerKind.CLI, CallerKind.WEB}:
        # Work queued on the console by a lower-authority turn stays under its ceiling.
        ctx.elevated = cap_elevated(mode, ctx.authority_ceiling)


#: What the prompt says when the mode, not a warnlist pattern, is why it asks.
ASK_MODE_WARNING = "Ask mode: file changes and commands ask first"


async def command_permission(
    tool_name: str, shown: str, *, workdir: str | None, approval_id: str | None
) -> dict[str, object] | None:
    """For a tool that runs commands of its own: ``None`` when it may run now.

    ``git_commit`` runs the repository's hooks and ``install_skill_deps`` a
    package manager: each is decided as a ``command`` under this call's mode,
    as ``exec_command`` is, and asks (or is refused with nobody to answer)
    where that would. The result is the envelope to return otherwise.
    """
    if decide(ActionClass.COMMAND, _permission_mode()) is Verdict.ALLOW:
        return None
    prior = _approval_elevation_state()
    try:
        return await _check_exec_approval(
            tool_name=tool_name,
            command=shown,
            workdir=workdir,
            warning=ASK_MODE_WARNING,
            approval_id=approval_id,
            background=False,
            action=ActionClass.COMMAND,
        )
    finally:
        # An approval lets this call run; it elevates nothing after it.
        _restore_approval_elevation(prior)


def _command_action(
    command: str,
    result: Any,
    *,
    workdir: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[ActionClass, str]:
    """The action class of a shell command and the line its prompt shows."""
    secret = _shell_secret_path(command, workdir=workdir, env=env)
    mode = _permission_mode()
    # The built-in warnlist is for turns the owner did not start. For the
    # owner, ``permission_modes._IRREVERSIBLE_PATTERNS`` replaces it; a
    # warnlist the owner wrote (``AGENTOS_SAFE_BIN_WARN``) still counts.
    warned = bool(result.needs_approval) and (mode is None or not get_policy().warnlist_is_builtin)
    action = classify_command(command, warned=warned, mode=mode, secret=secret is not None)
    if secret is not None:
        return action, f"touches a protected path: {secret}"
    if warned or (result.needs_approval and action is ActionClass.IRREVERSIBLE):
        return action, str(result.reason)
    if action is ActionClass.IRREVERSIBLE:
        return action, "this command cannot be undone"
    return action, ASK_MODE_WARNING


#: The tools whose "command" is a shell command line. ``execute_code`` asks
#: through the same queue with a whole script, which the judge is not shown.
_JUDGED_TOOLS: frozenset[str] = frozenset({"exec_command", "background_process"})


# --- a command Auto cannot read goes back to the agent first -----------------
#
# Auto asks about a command when it cannot tell which program it runs
# (``E="env -i"; $E pytest``, a function that runs ``"$@"``). The owner can do
# nothing with that prompt but approve a command they cannot read either,
# while the agent can nearly always say the same thing so that it reads. So
# the first time, nothing runs and nobody is asked: the agent is told what to
# spell out. What it sends next is classed like any other command, so this
# lets nothing run that Auto would not have run anyway. The same command sent
# again unchanged asks the owner, as it always did.

#: How many commands sent back are remembered, across all sessions. One
#: dropped is sent back once more before it asks.
SENT_BACK_COMMANDS_KEPT = 512

#: (session, digest of the tool, command, workdir and env) of each command
#: sent back, so that the same one sent again asks.
_sent_back: BoundedRegistry[tuple[str, str], bool] = BoundedRegistry(
    shape="cache",
    name="shell._sent_back",
    max_entries=SENT_BACK_COMMANDS_KEPT,
    session_of=lambda key, _sent: key[0],
    keep_until_deleted=True,
)


def reset_sent_back_commands() -> None:
    """Forget which commands were sent back (tests)."""
    _sent_back.clear()


def sent_back_commands_kept() -> int:
    """How many sent-back commands are remembered."""
    return len(_sent_back)


def _only_unread(command: str, result: Any) -> bool:
    """Whether Auto asks about *command* only because it cannot read what it runs.

    Not when the owner's own warnlist names it: that asks however the command
    is spelled. (The built-in warnlist is not consulted on an owner's turn:
    :func:`_command_action`.)
    """
    if _permission_mode() is not PermissionMode.AUTO:
        return False
    if result.needs_approval and not get_policy().warnlist_is_builtin:
        return False
    return cannot_read_command(command)


def _send_back_unread(
    tool_name: str,
    command: str,
    args: Mapping[str, object],
    session_key: str,
) -> dict[str, object] | None:
    """The reply that sends an unread *command* back, or ``None`` once it was sent back."""
    digest = hashlib.sha256(
        json.dumps([tool_name, args], sort_keys=True, default=str).encode()
    ).hexdigest()
    key = (session_key, digest)
    if key in _sent_back:
        return None
    _sent_back[key] = True
    word = unread_program(command)
    named = (
        f" It runs `{word[:80]}`, which names a program only when the command runs." if word else ""
    )
    log.info(
        "shell_command_sent_back_unread",
        command=_audit_command(command),
        tool=tool_name,
        session_key=session_key,
        unread=word[:80] if word else None,
    )
    return {
        "status": "command_not_read",
        "command": command,
        "message": (
            "Nothing ran, and nobody was asked. Auto mode reads a command to see which "
            f"programs it runs, and could not read this one.{named} Send it again with "
            "every program written out where it runs: a literal name or path, or a "
            "variable this same command sets to a plain absolute path first "
            "(`W=/abs/dir; $W/bin/tool`). What does not read: a program and its arguments "
            'kept in a variable (`E="env -i ..."; $E tool`, `${=E}`), a function that '
            'runs `"$@"`, an array, `eval`, or a path under a directory known only '
            "when the command runs (`S=$(mktemp -d); $S/run.sh`). Write "
            "`env -i NAME=value ... tool` out on each command instead. "
            "Sending this same command again unchanged asks the owner to approve it."
        ),
    }


def _judge_config() -> Any | None:
    """The live gateway config (``permissions.auto_judge``, the model hint)."""
    from agentos.tools.builtin import control

    return control._gateway_config


async def _judge_allows(
    tool_name: str, command: str, workdir: str | None, ctx: ToolContext | None
) -> bool:
    """Whether Auto mode's judge lets this irreversible command run unasked.

    Consulted only for a shell command in a turn the owner started themself,
    with the text they typed for it (``agentos.permission_judge``): a cron
    job, a subagent, a queued or woken turn and an unproved console have no
    such text and are asked as before, and so are a forwarded or merged
    message and a turn another message has followed. A command the shell
    would expand or run indirectly is not shown to the model at all
    (``permission_judge.unjudgeable_command``). Anything but a clean
    ``allow`` is ``False``, and the caller goes on to the prompt.
    """
    if tool_name not in _JUDGED_TOOLS:
        return False
    from agentos.permission_judge import (
        JudgeDecision,
        JudgeVerdict,
        auto_judge_enabled,
        judge_irreversible_command,
        owner_request_from_context,
    )

    config = _judge_config()
    if not auto_judge_enabled(config):
        return False
    owner_request = owner_request_from_context(ctx)
    if owner_request is None:
        return False
    # A model call: give the batch slot back so the other calls can ask meanwhile.
    verdict = await wait_outside_tool_slot(
        judge_irreversible_command(
            command,
            workdir=workdir,
            owner_request=owner_request,
            config=config,
            session_key=ctx.session_key if ctx is not None else None,
        )
    )
    if verdict.allowed and owner_request_from_context(ctx) != owner_request:
        # Another message arrived while the model was answering (a follow-up,
        # mid-turn steering): it may take the request back, so ask.
        verdict = JudgeVerdict(JudgeDecision.ASK, "another message arrived")
    if not verdict.allowed:
        log.info(
            "shell_approval_judge_asked",
            command=_audit_command(command),
            tool=tool_name,
            reason=verdict.reason,
        )
        return False
    log.info(
        "shell_approval_judge_allowed",
        command=_audit_command(command),
        tool=tool_name,
        reason=verdict.reason,
    )
    return True


async def _check_exec_approval(
    tool_name: str,
    command: str,
    workdir: str | None,
    warning: str,
    approval_id: str | None,
    background: bool,
    env: dict[str, str] | None = None,
    human_only: bool = False,
    action: ActionClass = ActionClass.IRREVERSIBLE,
    source: Mapping[str, str] | None = None,
    asks: bool = False,
    target: dict[str, str] | None = None,
    unread: bool = False,
) -> dict[str, object] | None:
    """Ask for (or check) the operator's approval of one command.

    *action* is what the call does (``agentos.permission_modes``). The owner's
    mode decides whether it runs without asking; a protected path found in the
    command makes it a ``secret`` action whatever the caller passed.

    ``human_only`` is for a command that hands a skill its signing key and
    moves funds: ``/elevated``, ``bypass``, ``auto-approve`` and a cached
    intent are all ways of *not* asking, so none of them answers it. Only an
    operator resolving this exact command does.

    *source* is for a command the agent did not write (a repository's
    worktree setup command): its fields (where it comes from, which commit)
    go on the card with *warning* and are matched on retry like the command
    and workdir. Neither a remembered intent nor Auto's judge answers it: both
    stand in for the owner from what the agent or the owner asked for, and
    this command is neither's.

    ``asks`` is for a call the mode alone does not settle (input to a process
    started at a higher elevation): it asks even where the mode would allow.

    ``target`` names what *command* is fed to (a background process: its id
    and its command). It is part of the args, so the card shows it and an
    approval is spent only on that target.

    ``unread`` says Auto asks about *command* only because it cannot read
    what it runs (:func:`_only_unread`). The first time, it goes back to the
    agent instead of to the owner (:func:`_send_back_unread`).
    """
    queue = get_approval_queue()
    settings = queue.get_settings()
    ctx = current_tool_context.get()
    args: dict[str, object] = {"command": command, "workdir": workdir}
    if env:
        # Env overrides change what the command does (PATH, LD_PRELOAD, ...):
        # they are part of what the operator approves, shown on the card and
        # matched on retry like the command and workdir.
        args["env"] = {str(k): str(v) for k, v in sorted(env.items())}
    if source:
        args.update({str(k): str(v) for k, v in source.items()})
    if target is not None:
        args["process"] = dict(target)
    params: dict[str, object] = {
        "toolName": tool_name,
        "command": command,
        "args": args,
        "sessionKey": ctx.session_key if ctx is not None and ctx.session_key else "",
        "agent": ctx.agent_id if ctx is not None else "",
        "mode": "background" if background else "foreground",
    }
    if human_only or target is not None:
        params["warning"] = warning
    if human_only:
        params["signing"] = True
    if source:
        params["warning"] = warning
        params["source"] = REPOSITORY_COMMAND_SOURCE
    mark_owner_turn(params, ctx)

    elevated_mode = "" if human_only else _context_elevated_mode()
    mode = mode_for_elevation(elevated_mode)
    if mode is not None:
        # The mode the prompt was raised under, so an approval surface can
        # leave out "Allow and switch to Auto" when that would change nothing.
        params["permissionMode"] = mode.value
    if human_only:
        action = ActionClass.MONEY
    # What a mode asks about, a person answers: neither the queue's
    # auto-approve setting nor a remembered intent stands in for them. (Auto
    # reaches the queue only for what it still asks: a command that cannot be
    # undone, a secret file. For the first of those, ``permissions.auto_judge``
    # may answer in the owner's place, from the owner's own words: see
    # ``_judge_allows``.)
    sandbox_off_requires_approval = _sandbox_effectively_off() and mode is not PermissionMode.BYPASS

    # A protected path as the target of a destructive command: AgentOS's own
    # vault and config are refused in every mode; any other is asked about
    # under Ask and Auto, runs under Bypass, and is refused for a turn the
    # owner did not start.
    from agentos.sandbox.sensitive_paths import (
        build_block_envelope,
        sensitive_target_in_command,
    )

    sensitive, sensitive_action = secret_action(
        lambda: sensitive_target_in_command(
            command,
            workspace=ctx.workspace_dir if ctx is not None else None,
            cwd=workdir,
        )
    )
    if sensitive is not None and sensitive_action is not None:
        sensitive_verdict = decide(sensitive_action, mode)
        if sensitive_verdict is Verdict.DENY:
            log.warning(
                "shell_sensitive_path_blocked",
                command=_audit_command(command),
                tool=tool_name,
                sensitive=sensitive,
            )
            return build_block_envelope(command, sensitive, tool_name=tool_name)
        if sensitive_verdict is Verdict.ASK and not human_only:
            action = ActionClass.SECRET

    lockdown_block = _workspace_lockdown_shell_block(tool_name, command, workdir)
    if lockdown_block is not None:
        log.warning(
            "shell_workspace_lockdown_blocked",
            command=_audit_command(command),
            tool=tool_name,
            resolved_path=lockdown_block.get("resolved_path"),
        )
        return lockdown_block

    deny_block = _workspace_write_deny_shell_block(tool_name, command, workdir)
    if deny_block is not None:
        log.warning(
            "shell_workspace_write_deny_blocked",
            command=_audit_command(command),
            tool=tool_name,
            resolved_path=deny_block.get("resolved_path"),
            matched_pattern=deny_block.get("matched_pattern"),
        )
        return deny_block

    # The one table: the owner's mode lets this action through without asking.
    if not asks and decide(action, mode) is Verdict.ALLOW:
        log.info(
            "shell_approval_skipped_permission_mode",
            command=_audit_command(command),
            tool=tool_name,
            mode=mode.value if mode is not None else None,
            action=action.value,
        )
        _elevate_current_call.set(True)
        return None

    if settings.mode == "auto-deny":
        return {
            "status": "approval_denied",
            "approval_id": "",
            "command": command,
            "warning": warning,
            "message": "This command was denied by the active approval policy.",
        }

    if sandbox_off_requires_approval:
        log.warning(
            "shell_approval_forced_sandbox_off",
            command=_audit_command(command),
            tool=tool_name,
            mode=settings.mode,
            elevated_mode=elevated_mode,
        )

    if settings.mode == "auto-approve" and not sandbox_off_requires_approval and not human_only:
        _elevate_current_call.set(True)
        return None

    # Every hard block has passed and the command would now go to a person
    # (or be refused for want of one). One Auto cannot read goes back to the
    # agent once instead; never a command asked about for any other reason.
    if (
        unread
        and approval_id is None
        and tool_name in _JUDGED_TOOLS
        and not human_only
        and not source
        and not asks
        and target is None
        and action is ActionClass.IRREVERSIBLE
        and mode is PermissionMode.AUTO
    ):
        sent_back = _send_back_unread(tool_name, command, args, str(params["sessionKey"]))
        if sent_back is not None:
            return sent_back

    if (
        ctx is not None
        and ctx.interaction_mode is InteractionMode.UNATTENDED
        # A subagent in a chain you started asks you instead; never for a
        # command that signs (``human_only``), which stays yours to run.
        and (human_only or not approval_reaches_owner(ctx))
    ):
        raise UnsupportedSurfaceError(
            f"Tool '{tool_name}' requires human approval, but this run is unattended. "
            "Use an interactive surface for approval-gated operations, or choose an "
            "operation that does not require approval."
        )

    # Intent-level short-circuit: if the user already approved the same
    # destructive intent recently (e.g. rm /x, and now os.remove("/x")),
    # skip the queue entirely. Keeps paraphrased retries from re-prompting.
    #
    # With the sandbox off this used to be skipped for every mode but Bypass.
    # Under Auto it applies: Auto with no sandbox is the default install, and
    # there "approve and remember" would otherwise never stop the asking. The
    # cache is this session's, for this command's intent only; the queue's
    # standing auto-approve above stays off without a sandbox.
    remembered_intent_applies = not sandbox_off_requires_approval or mode is PermissionMode.AUTO
    # Leave out of the prompt what would be taken and then ignored: an
    # "Always allow" this check never reads back, a switch to Auto a ceiling
    # caps (a locked browser chat runs at Ask whatever the session's mode).
    # The check reads back what the cache could file the approval under; a
    # command it reads no intent from (``git push --force``, a download run by
    # an interpreter) has nothing to remember, whoever is asking.
    from agentos.sandbox.intent_cache import can_remember, get_intent_cache

    intent_is_read_back = remembered_intent_applies and not human_only and not source
    mark_answer_offers(params, ctx, remembers=intent_is_read_back and can_remember(command))
    if (
        approval_id is None
        and intent_is_read_back
        and get_intent_cache().check(
            command, session_key=str(params["sessionKey"]), base_dir=workdir
        )
    ):
        log.info(
            "shell_approval_intent_cached",
            command=_audit_command(command),
            tool=tool_name,
        )
        _elevate_current_call.set(True)
        return None

    # Auto mode's judge, last before the prompt: every hard block has passed
    # and nothing else answered. It can only replace this one prompt.
    #
    # Deliberately NOT gated on ``sandbox_off_requires_approval``, unlike the
    # queue's auto-approve setting and the remembered-intent cache above. Those
    # two answer without looking at this turn (a standing setting; an approval
    # given for an earlier command), so with no sandbox to contain a mistake
    # they must not stand in for the owner. The judge answers from what the
    # owner typed for this very turn about this very command, is opt-in
    # (``permissions.auto_judge``), and Auto with the sandbox off is the
    # owner's normal posture: gated on the sandbox it would never run at all.
    if (
        approval_id is None
        and not human_only
        and not source
        and not env
        and action is ActionClass.IRREVERSIBLE
        and mode is PermissionMode.AUTO
        and await _judge_allows(tool_name, command, workdir, ctx)
    ):
        _elevate_current_call.set(True)
        return None

    if approval_id is None:
        approval_id = queue.request(namespace="exec", params=params)
        # What made this ask, so a prompt nobody expected is a one-line lookup:
        # the class, the card's reason (a protected path names its marker) and,
        # for a command that cannot be undone, the pattern it matched.
        log.info(
            "shell_approval_requested",
            approval_id=approval_id,
            command=_audit_command(command),
            tool=tool_name,
            session_key=params["sessionKey"],
            action=action.value,
            reason=warning,
            rule=irreversible_rule(command) if action is ActionClass.IRREVERSIBLE else None,
            mode=mode.value if mode is not None else None,
            sandbox_off=sandbox_off_requires_approval,
        )
        if _wait_for_inline_browser_approval(background):
            try:
                # Free this call's batch slot while the operator decides, so
                # the other exec calls of the batch can ask at the same time.
                await wait_outside_tool_slot(
                    queue.wait(approval_id, timeout=_APPROVAL_RETRY_WAIT_SECONDS)
                )
            except TimeoutError:
                pass
            entry = queue.get(approval_id)
            if entry.approved:
                _apply_approval_elevated_mode(entry)
                try:
                    queue.consume(approval_id)
                except ValueError as exc:
                    raise ToolError(str(exc)) from exc
                log.info(
                    "shell_approval_granted",
                    approval_id=approval_id,
                    command=_audit_command(command),
                    inline=True,
                )
                _elevate_current_call.set(True)
                return None
            if not entry.resolved:
                return {
                    "status": "approval_pending",
                    "approval_id": approval_id,
                    "command": command,
                    "warning": warning,
                    "message": (
                        "Approval is still pending after waiting "
                        f"{int(_APPROVAL_RETRY_WAIT_SECONDS)}s. Ask the user to approve."
                    ),
                }
            log.warning(
                "shell_approval_denied",
                approval_id=approval_id,
                command=_audit_command(command),
                inline=True,
            )
            return {
                "status": "approval_denied",
                "approval_id": approval_id,
                "command": command,
                "warning": warning,
                "message": denial_message(
                    entry.params, "Approval was denied by the gateway owner."
                ),
            }
        status = "approval_required"
        message = (
            "Resolve this approval via exec.approval.resolve and retry with the returned "
            "approval_id."
        )
        log.warning(
            "shell_approval_required",
            command=_audit_command(command),
            pattern=warning,
            approval_id=approval_id,
            mode=settings.mode,
        )
        return {
            "status": status,
            "approval_id": approval_id,
            "command": command,
            "warning": warning,
            "message": message,
        }

    try:
        entry = queue.get(approval_id)
    except KeyError as exc:
        raise ToolError(str(exc)) from exc
    if entry.namespace != "exec":
        raise ToolError(f"Approval does not belong to exec namespace: {approval_id}")
    if entry.params.get("toolName") != tool_name or entry.params.get("command") != command:
        raise ToolError("Approval does not match the requested command")
    # Only a row this gate queued answers it: not one asked for over RPC, and
    # for a signing or a repository's command, only one asked for as such.
    refusal = approval_gate_refusal(entry.params, signing=human_only, source=bool(source))
    if refusal is not None:
        raise ToolError(refusal)
    # An approval authorizes exactly what the card showed: this command, in
    # this workdir, with these env overrides, for the session that asked.
    # Matching the command text alone let one approval run in another
    # directory or another session.
    if entry.params.get("args") != params["args"]:
        # A repository command's *source* fields are what moved, when they did.
        approved = entry.params.get("args")
        approved = approved if isinstance(approved, Mapping) else {}
        changed = sorted(
            key
            for key in (set(approved) | set(args)) - {"command", "workdir", "env", "process"}
            if approved.get(key) != args.get(key)
        )
        if source and changed:
            raise ToolError(
                f"Approval does not match: the repository's {', '.join(changed)} changed "
                "since it was approved (the worktree's base commit or ref, or the files "
                "copied into it); request a new approval"
            )
        raise ToolError(
            "Approval does not match the requested workdir, env or process; request a new approval"
        )
    if str(entry.params.get("sessionKey") or "") != params["sessionKey"]:
        raise ToolError("Approval belongs to a different session; request a new approval")
    if not entry.resolved:
        # Block the retry waiting for the user's decision instead of bouncing
        # back approval_pending — otherwise the model sees pending and pivots
        # to a different tool before the human finishes clicking approve.
        try:
            await wait_outside_tool_slot(
                queue.wait(approval_id, timeout=_APPROVAL_RETRY_WAIT_SECONDS)
            )
        except TimeoutError:
            pass
        entry = queue.get(approval_id)
        if not entry.resolved:
            return {
                "status": "approval_pending",
                "approval_id": approval_id,
                "command": command,
                "warning": warning,
                "message": (
                    "Approval is still pending after waiting "
                    f"{int(_APPROVAL_RETRY_WAIT_SECONDS)}s. Ask the user to approve."
                ),
            }
    if not entry.approved:
        return {
            "status": "approval_denied",
            "approval_id": approval_id,
            "command": command,
            "warning": warning,
            "message": denial_message(entry.params, "Approval was denied."),
        }
    try:
        _apply_approval_elevated_mode(entry)
        queue.consume(approval_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    log.info("shell_approval_granted", approval_id=approval_id, command=_audit_command(command))
    # User explicitly approved this call — grant per-call host execution so
    # the approved rm/destructive op can actually reach the host target.
    _elevate_current_call.set(True)
    return None
