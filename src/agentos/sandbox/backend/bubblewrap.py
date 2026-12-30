"""Linux bubblewrap backend.

Executes the caller's argv inside a fresh ``bwrap`` child per request. The
argv construction follows the bubblewrap manpage (``bwrap(1)``).

Design notes:

* The sandbox layout is a minimal root view: ``/`` starts as tmpfs, host
  runtime directories such as ``/usr`` and ``/lib`` are mounted read-only,
  ``/dev`` receives a curated dev node set, ``/proc`` is a fresh proc mount,
  ``/tmp`` is a tmpfs when the policy allows it, and the user's workspace
  gets an explicit ``--bind`` or ``--ro-bind`` at ``/workspace``.
* Network namespaces are unshared whenever the policy selects
  ``NetworkMode.NONE``. For ``NetworkMode.HOST`` we deliberately keep the
  host network visible (no ``--unshare-net``) — this is only reached when
  the policy layer has opted in (e.g. ``STANDARD`` + network-tagged
  action).
* Capabilities are dropped via ``--cap-drop ALL`` and ``--new-session``
  detaches the controlling terminal to prevent ``TIOCSTI`` style escapes.
* Output is read while the command runs and at most 1 MiB per stream is
  kept; the rest is counted, not held, the text ends with a truncation
  marker and the ``truncated_*`` flags are set on the result.
* Wall timeouts are enforced by :func:`~agentos.sandbox.procio.collect`; on
  expiry, or when the call is cancelled, :meth:`BubblewrapBackend.stop` ends
  bwrap and everything in its sandbox.
* bwrap reads its options from a pipe (``--args``), and gets them once the
  gateway has the process in hand. Until then it has started nothing, so a
  call cancelled in between leaves nothing. Nor does the command line, which
  every user of the machine can read, show the folders and variables in it.

The backend does not assume root and never tries to privilege-up. If the
kernel forbids user namespaces the ``bwrap`` invocation will surface a
non-zero exit which we translate into a :class:`SandboxBackendError`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any, cast

from agentos.sandbox.backend.base import Backend
from agentos.sandbox.procio import collect
from agentos.sandbox.subreaper import children
from agentos.sandbox.types import (
    MountSpec,
    NetworkMode,
    SandboxBackendError,
    SandboxPolicy,
    SandboxRequest,
    SandboxResult,
)

log = logging.getLogger(__name__)

# For the names Windows does not have.
_os, _signal = cast(Any, os), cast(Any, signal)

_BWRAP_BINARY = "bwrap"
_OUTPUT_BYTE_CAP = 1_048_576  # 1 MiB per stream
_TERMINATE_GRACE_S = 2.0
#: How long the gateway waits for a signal to hold bwrap. It takes microseconds.
_HOLD_S = 0.2
_HOST_RO_PATHS: tuple[Path, ...] = (
    Path("/usr"),
    Path("/bin"),
    Path("/lib"),
    Path("/lib64"),
    Path("/etc"),
)


def _validate_mount_path(path: Path, *, kind: str) -> None:
    """Reject non-absolute, traversal, or obviously unsafe paths.

    Symlink targets are *not* resolved here — the sandbox invariant is that
    the host side is whatever the caller passed in; if they handed us a
    symlink, that's fine as long as it's absolute and doesn't obviously
    escape. We do refuse ``..`` components so a typo cannot slide into a
    parent directory.
    """
    if not path.is_absolute():
        raise SandboxBackendError(f"{kind} mount path must be absolute: {path!r}")
    parts = path.parts
    if any(part == ".." for part in parts):
        raise SandboxBackendError(f"{kind} mount path contains '..': {path!r}")


def _mount_args(spec: MountSpec) -> list[str]:
    _validate_mount_path(spec.host_path, kind="host")
    _validate_mount_path(spec.sandbox_path, kind="sandbox")
    flag = "--bind" if spec.mode == "rw" else "--ro-bind"
    return [flag, str(spec.host_path), str(spec.sandbox_path)]


#: Network settings a command needs to reach anything through a corporate
#: proxy or with a private CA, passed under bubblewrap besides the policy
#: allowlist. Upper- and lower-case spellings, as tools read either.
NETWORK_ENV_NAMES: frozenset[str] = frozenset(
    {
        *(
            spelling
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")
            for spelling in (name, name.lower())
        ),
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
    }
)


def _passthrough(name: str) -> bool:
    """Whether a skill declared *name* for passthrough in this session.

    The same registry ``execute_code`` honours
    (:func:`agentos.tools.env_passthrough.register_env_passthrough`): a hub
    skill is refused AgentOS's own credentials there, so this cannot widen
    past them.
    """
    from agentos.tools.env_passthrough import is_env_passthrough

    return is_env_passthrough(name)


def _child_env(policy: SandboxPolicy, override_env: dict[str, str]) -> dict[str, str]:
    """Return the allowlisted environment the sandboxed child runs with.

    A name gets through if it is on ``policy.env_allowlist``, is a proxy or
    certificate setting (:data:`NETWORK_ENV_NAMES`), or a skill loaded in
    this session declared it for passthrough. Everything else the gateway
    holds -- provider API keys, ``SSH_AUTH_SOCK``, ``AWS_SECRET_ACCESS_KEY`` --
    stays out. Both inherited host values and caller-provided
    ``override_env`` keys are filtered the same way: previously overrides
    bypassed the allowlist, and the env-scrubbing guarantee depends on the
    override path being gated too.
    """
    allowlist = set(policy.env_allowlist) | NETWORK_ENV_NAMES

    def allowed(key: str) -> bool:
        return key in allowlist or _passthrough(key)

    resolved = {key: value for key, value in os.environ.items() if allowed(key)}
    for key, value in override_env.items():
        if not allowed(key):
            log.debug(
                "sandbox.env_override_rejected: key=%s (not in allowlist)",
                key,
            )
            continue
        resolved[key] = value
    return resolved


def _env_args(policy: SandboxPolicy, override_env: dict[str, str]) -> list[str]:
    """Produce ``--setenv`` pairs for the allowlisted environment."""
    args: list[str] = []
    for key, value in _child_env(policy, override_env).items():
        args.extend(["--setenv", key, value])
    return args


def _sandbox_cwd(cwd: Path, policy: SandboxPolicy) -> Path:
    if not policy.mounts:
        return cwd
    for spec in policy.mounts:
        try:
            rel = cwd.relative_to(spec.host_path)
        except ValueError:
            continue
        if ".." in rel.parts:
            continue
        return spec.sandbox_path / rel
    raise SandboxBackendError(f"cwd outside every sandbox mount: {cwd!r}")


def build_bwrap_argv(request: SandboxRequest, *, binary: str = _BWRAP_BINARY) -> list[str]:
    """Return the ``bwrap`` argv for ``request``: its options, ``--`` and the child argv."""
    return [binary, *_bwrap_options(request), "--", *request.argv]


def _bwrap_options(request: SandboxRequest) -> list[str]:
    """The options that build the sandbox of ``request``.

    Factored out so unit tests can assert argv shape without running bwrap.
    Ordering matters for ``bwrap``: the flag stream describes the sandbox
    construction step-by-step.
    """
    policy = request.policy
    argv: list[str] = []

    # Structural flags first — these describe the process and namespace
    # posture and are safe to accumulate before any mount flags.
    argv += [
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-ipc",
        "--unshare-cgroup-try",
        "--unshare-user-try",
        "--cap-drop",
        "ALL",
    ]
    if policy.network == NetworkMode.NONE:
        argv.append("--unshare-net")
    elif policy.network == NetworkMode.PROXY_ALLOWLIST:
        # Reserved — the proxy path is not implemented in this pass; fail
        # loudly rather than silently widen network scope.
        raise SandboxBackendError(
            "NetworkMode.PROXY_ALLOWLIST is reserved and not yet supported "
            "by the bubblewrap backend"
        )

    # Base filesystem skeleton. Use tmpfs as root so synthetic mount points
    # such as /workspace can be created even when the host root lacks them.
    # Runtime directories needed to execute normal host binaries are mounted
    # read-only afterwards.
    argv += ["--tmpfs", "/"]
    for host_path in _HOST_RO_PATHS:
        if host_path.exists():
            argv += ["--ro-bind", str(host_path), str(host_path)]
    argv += ["--proc", "/proc", "--dev", "/dev"]
    if policy.tmp_writable:
        argv += ["--tmpfs", "/tmp"]

    for spec in policy.mounts:
        if spec.required and not spec.host_path.exists():
            raise SandboxBackendError(f"required mount missing on host: {spec.host_path!r}")
        if not spec.host_path.exists():
            log.debug("sandbox.mount_skipped: %s (not present)", spec.host_path)
            continue
        argv += ["--dir", str(spec.sandbox_path)]
        argv += _mount_args(spec)

    argv += _env_args(policy, request.env)

    # Working directory inside the sandbox: the host cwd mapped through the
    # mount that contains it. A cwd outside every mount is refused rather
    # than passed through -- the process must start inside what it can see.
    argv += ["--chdir", str(_sandbox_cwd(request.cwd, policy))]
    return argv


def _about(pid: int) -> tuple[str, str] | None:
    """The state of the process *pid* and when it started, ``None`` when there is none."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as file:
            fields = file.read().rpartition(b")")[2].split()
    except OSError:
        return None
    return fields[0].decode(), fields[19].decode()


def _hold(pid: int) -> list[int]:
    """Hold the process *pid* still, so that it starts no more, and list what it has started."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, _signal.SIGSTOP)
    until = time.monotonic() + _HOLD_S
    while (about := _about(pid)) and about[0] not in "TtZX" and time.monotonic() < until:
        time.sleep(0.0005)
    return children(pid)


class BubblewrapBackend(Backend):
    """Linux bubblewrap-backed implementation of :class:`Backend`."""

    name = "bubblewrap"

    def __init__(self, binary: str = _BWRAP_BINARY) -> None:
        self._binary = binary

    def available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        return shutil.which(self._binary) is not None

    async def start(
        self, request: SandboxRequest, *, stdin: int, stdout: int, stderr: int
    ) -> asyncio.subprocess.Process:
        """Start ``request`` in its sandbox, for the foreground or the background.

        :meth:`stop` ends it.

        bwrap hands its own environment to the child, and ``--setenv`` only
        adds to it, so the gateway's environment (provider keys included)
        used to reach the sandboxed command. Start bwrap itself with only
        the allowlist. ``env=`` rather than ``--clearenv``: the flag needs
        bwrap 0.5 and older LTS distros ship an older bwrap; the AppArmor
        profile newer Ubuntu puts on /usr/bin/bwrap attaches by path, so the
        environment does not affect it; and this also keeps secrets out of
        the unsandboxed bwrap process's own environ. The binary is
        resolved here, against the gateway's PATH, so the lookup does not
        depend on the reduced environment.
        """
        options = _bwrap_options(request)
        if any("\0" in option for option in options):  # it would end there, and another begin
            raise SandboxBackendError("an option of the sandbox has a NUL in it")
        log.info(
            "sandbox.bwrap_spawn: action=%s level=%s network=%s argv_len=%d",
            request.action_kind,
            request.policy.level.label,
            request.policy.network.value,
            len(options) + len(request.argv),
        )
        told = b"".join(os.fsencode(option) + b"\0" for option in options)
        binary = shutil.which(self._binary) or self._binary
        reader, writer = os.pipe()
        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *(binary, "--args", str(reader), "--", *request.argv),
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    env=_child_env(request.policy, request.env),
                    pass_fds=(reader,),
                    start_new_session=True,
                )
            except OSError as exc:
                raise SandboxBackendError(f"bwrap launch failed: {exc}") from exc
            finally:
                os.close(reader)
            # From here on whoever has the process can stop all of it.
            with contextlib.suppress(BrokenPipeError):  # it has ended already
                while told:
                    told = told[os.write(writer, told) :]
        finally:
            os.close(writer)
        return proc

    async def stop(self, proc: asyncio.subprocess.Process) -> None:
        """End bwrap and everything in its sandbox, however far it has come.

        Everything in there ends with its first process. That one ends with
        bwrap, but only from the moment it has asked for it, and a signal that
        can be ignored it ignores: a command given up in its first milliseconds
        used to go on for good. So bwrap is held still, and the first process
        is killed before bwrap is.
        """
        if proc.returncode is not None:
            return
        # Without a pause in between, which another cancellation could end.
        inside = [(pid, _about(pid)) for pid in _hold(proc.pid)]
        with contextlib.suppress(ProcessLookupError, PermissionError):
            for pid, _ in inside:
                os.kill(pid, _signal.SIGKILL)
        for sig in (_signal.SIGTERM, _signal.SIGCONT):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                _os.killpg(proc.pid, sig)
        until = time.monotonic() + _TERMINATE_GRACE_S
        while proc.returncode is None and time.monotonic() < until:
            await asyncio.sleep(0.002)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                _os.killpg(proc.pid, _signal.SIGKILL)
        for pid, was in inside:
            while (now := _about(pid)) and was and now[1] == was[1] and now[0] not in "ZX":
                if time.monotonic() > until:
                    log.warning("sandbox.bwrap_not_ended: pid=%d", pid)
                    break
                await asyncio.sleep(0.002)

    async def run(self, request: SandboxRequest) -> SandboxResult:
        if not self.available():
            raise SandboxBackendError(
                "bubblewrap backend unavailable: missing 'bwrap' binary on PATH"
            )

        wall = request.policy.limits.wall_timeout_s
        started = time.monotonic()
        pipe, nowhere = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
        proc = await self.start(
            request, stdin=nowhere if request.stdin is None else pipe, stdout=pipe, stderr=pipe
        )
        collected = await collect(
            proc,
            timeout=wall,
            terminate=self.stop,
            cap=request.output_cap or _OUTPUT_BYTE_CAP,
            stdin=request.stdin,
        )
        timed_out = collected.timed_out

        elapsed = time.monotonic() - started

        stdout = collected.stdout.text_with_marker()
        stderr = collected.stderr_with_notes()

        returncode = proc.returncode if proc.returncode is not None else -1
        return SandboxResult(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            wall_time_s=elapsed,
            backend_used=self.name,
            policy_used=request.policy.summary(),
            truncated_stdout=collected.stdout.truncated,
            stdout_bytes=bytes(collected.stdout.data) if request.output_cap else None,
            truncated_stderr=collected.stderr.truncated,
            timed_out=timed_out,
        )


__all__ = ["BubblewrapBackend", "build_bwrap_argv"]
