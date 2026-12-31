"""Which connections belong to an agent.

Trading guardrails (the per-order approval threshold, the daily cap, the
human-only approve/reject/export) are only worth anything if the *gateway*
decides who is asking. Until now the client said ``initiator: manual`` or
``agent`` and was believed; an ``agentos trade swap`` run from an agent's
shell with the session variables unset became a human order.

This module computes an :class:`AgentBinding` for every admitted connection.
The rule that orders everything below: **a sign that an agent is asking
outranks any proof an agent could have read.** The signals, strongest first:

1. **An agent token.** When an agent turn spawns a shell (or the scheduler
   runs a cron script), a token is minted here and passed to the child as
   ``AGENTOS_AGENT_TOKEN``. The CLI presents it back; the connection is bound
   to that session and agent. A connection that presents *any* agent token
   -- a live one, or one this gateway does not know (minted before a
   restart, or made up) -- is an agent's, whatever else it presents: an
   operator secret next to it is ignored. **Only a token this gateway minted
   names a session**: every other binding below (an unknown token, a
   process, a window) is an agent's but names none, so it reaches no session
   (``gateway.session_read_access``).
2. **The peer process.** On Linux the gateway looks up which process holds
   the client end of a local connection (``gateway.peer_process``). One the
   gateway spawned, directly or not -- an agent's shell, a background
   process, ``execute_code``, an ACP harness, an MCP server -- is an agent's
   (``via="process"``), whatever it presents. Which agent turn it belongs
   to is not known (an open exec window says only that *some* agent command
   runs), so the binding names no session.
3. **The desktop's operator secret.** The desktop app spawns the gateway and
   hands it a random secret through a 0600 file the gateway deletes after
   reading; it is never on disk afterwards, never in the environment, and
   no agent process can read it. A connection presenting it is the
   operator's, even while an agent shell runs, so the app keeps working.
   **A paired device** (``gateway.devices``) ranks here too: its key is on
   another machine, out of an agent shell's reach. While the vault has been
   locked since boot the device registry's seal is unchecked, and a device
   ranks with the operator file (6) instead.
4. **The gateway token, from another machine** (rule "1b"). Off when
   ``[auth.devices] mode = "required"``: there a remote connection has to
   prove a paired device, and the token alone is refused at admission. Neither secret
   can reach a gateway on another host (a container behind a reverse
   proxy): the desktop app in External mode, the web console and a remote
   CLI only hold the gateway's bearer token. A Control WebSocket that proved
   that token from another machine is the operator's. The peer is the
   socket's own address, never an ``X-Forwarded-For`` claim
   (``ws_transport``), and it must not be one of this host's own addresses:
   an agent shell on the gateway host that read the token (from the
   environment of a compose deployment, or the config file) and dialled the
   host's LAN or container address is still on this host. HTTP RPC does not
   apply this rule: it cannot see past uvicorn's proxy-header rewrite.
5. **An exec window.** While any agent shell is running (an ``exec_command``,
   a background process it left, a cron script, ``execute_code``), a new
   connection that proves nothing stronger is the agent's -- *including one
   that presents the operator file below*: that file is on this host's disk,
   so a shell that got past the sensitive-path floor could have read it. A
   human who opens the CLI in that window gets the agent's rules, which
   fail safe: their order waits for approval in the app instead of
   executing, an approval they try to give is refused with a reason, and
   the binding names no session, so it reaches none until it reconnects
   after the command ends.
6. **The operator file, or a console session proof.** The gateway writes its own
   secret at every boot to ``<agentos home>/wallets/operator.secret`` (0600, rotated each boot); the
   CLI on the same machine reads it back, and only over the WebSocket: an
   HTTP request presenting it is not the operator (nothing first-party
   sends it there, and an in-process HTTP tool could). A **console session
   proof** (``auth.operatorProof``) counts exactly like the file secret: the
   gateway minted it when the operator's one-shot unlock nonce
   (``agentos console --unlock``) was redeemed, keeps only its digest in
   memory, and an exec window outranks it too. The wallets
   directory, wherever ``AGENTOS_STATE_DIR`` puts it, is on the
   sensitive-path floor for agent tools, and the CLI never presents the
   file from an agent's session (``cli.gateway_client``).
7. **Nothing.** A connection with no secret, no token and no open window is
   *unbound* (``via="unbound"``) and gets the agent's rules for trading and
   configuration. Being anonymous is never a way to become the operator
   there: a process an agent detached (``setsid``, ``nohup``, a double fork)
   that connects after the window closed is still treated as the agent's.
   It is not *recognized* (:attr:`AgentBinding.recognized`), though: the
   operator's own web console on loopback is unbound too, so the human
   decisions and session access are not narrowed for it.

Nothing here is a full sandbox: a same-user process that escaped every rule
above (a detached process re-parented away from the gateway, on a host
without the OS sandbox) can still read the operator file once no agent shell
is running. It is the difference between a guardrail the prompt can talk its
way around and one it cannot.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import os
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agentos.gateway.access import ConnectionSurface, is_own_address
from agentos.gateway.operator_proofs import OperatorProofStore
from agentos.paths import default_agentos_home

if TYPE_CHECKING:
    from agentos.gateway.auth import AccessContext
    from agentos.tools.types import ToolAuthority

log = structlog.get_logger(__name__)

AGENT_TOKEN_ENV = "AGENTOS_AGENT_TOKEN"
OPERATOR_SECRET_ENV = "AGENTOS_OPERATOR_SECRET"
OPERATOR_SECRET_FILE_ENV = "AGENTOS_OPERATOR_SECRET_FILE"
#: Where the gateway writes its own operator secret, relative to the AgentOS
#: home. Lives under ``wallets`` because that directory -- resolved from the
#: real state root, wherever ``AGENTOS_STATE_DIR`` puts it -- is on the
#: sensitive-path floor for agent tools (sandbox.sensitive_paths).
OPERATOR_SECRET_FILENAME = "wallets/operator.secret"

_MAX_TOKENS = 4096
#: How long an unlock nonce (``agentos console --unlock``) can be redeemed.
UNLOCK_NONCE_TTL_S = 120.0
_MAX_UNLOCK_NONCES = 8


def _digest(value: str) -> str:
    """What is kept of a nonce or a session proof: never the value itself."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def default_operator_secret_path(state_dir: Path | None = None) -> Path:
    """The operator secret file for *state_dir* (default: the AgentOS home)."""
    root = Path(state_dir) if state_dir is not None else default_agentos_home()
    return root / OPERATOR_SECRET_FILENAME


@dataclass(frozen=True)
class AgentBinding:
    """Why a connection counts as an agent's, and for which chat."""

    via: str  # "token" | "process" | "window" | "unbound"
    session_key: str | None = None
    agent_id: str | None = None
    #: Which minted token this binding came from (a digest, never the token):
    #: a connection keeps its binding for its life, and a revoked token
    #: (``AgentSurface.revoke_session_tokens``) must stop naming a session on
    #: it too (:func:`agent_binding`). ``None`` for every other binding.
    token_id: str | None = field(default=None, compare=False, repr=False)
    #: What the turns this connection starts may do at most, when the turn its
    #: token was minted in was an OpenAI-compatible API turn or work one started
    #: (``tools.authority.api_ceiling``). ``None`` for every other agent.
    api_ceiling: ToolAuthority | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {"via": self.via, "sessionKey": self.session_key, "agentId": self.agent_id}

    @property
    def recognized(self) -> bool:
        """The gateway *knows* this is an agent (token, process or window).

        ``unbound`` is weaker: agent rules for trading, but the user's own
        web console on loopback is unbound too, so the human-decision surfaces
        (approvals, elevation, ``tools.invoke``) only refuse a recognized one.
        """
        return self.via != "unbound"


class AgentSurface:
    """Process-wide registry of agent tokens, exec windows and operator secrets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, AgentBinding] = OrderedDict()
        self._windows: dict[int, str | None] = {}
        self._next_window = 1
        self._operator_secrets: tuple[str, ...] = ()
        # The two named slots: what the desktop handed us at spawn, and what
        # we wrote to disk for the local CLI. Each is replaced, not stacked.
        self._env_secret: str | None = None
        self._file_secret: str | None = None
        self._operator_file: Path | None = None
        # Console unlock (``agentos console --unlock``): hashed single-use nonces
        # with their expiry (memory only: a restart drops them).
        self._clock = time.monotonic
        self._unlock_nonces: OrderedDict[str, float] = OrderedDict()
        # The proofs a nonce was exchanged for outlive the process: they are kept as digests
        # in the gateway database and slide (``gateway.operator_proofs``).
        self.proofs = OperatorProofStore()

    # ── operator ───────────────────────────────────────────────────────

    def add_operator_secret(self, secret: str | None) -> None:
        """Accept *secret* as proof of the operator, alongside any others."""
        if not secret:
            return
        with self._lock:
            if secret not in self._operator_secrets:
                self._operator_secrets = (*self._operator_secrets, secret)

    def _replace_operator_secret(self, old: str | None, new: str | None) -> None:
        with self._lock:
            kept = tuple(s for s in self._operator_secrets if s != old)
            if new and new not in kept:
                kept = (*kept, new)
            self._operator_secrets = kept

    def set_operator_secret(self, secret: str | None) -> None:
        """Set the desktop-handed secret (replacing the previous one, if any).

        Other secrets — the file the gateway wrote for the local CLI — are
        untouched; use :meth:`add_operator_secret` to accept one more.
        """
        secret = secret or None
        previous = self._env_secret
        self._env_secret = secret
        self._replace_operator_secret(previous, secret)

    @property
    def has_operator_secret(self) -> bool:
        return bool(self._operator_secrets)

    def is_operator(self, presented: Any) -> bool:
        if not isinstance(presented, str) or not presented:
            return False
        candidate = presented.encode()
        matched = False
        # Every secret is compared: constant time over the (tiny) set.
        for secret in self._operator_secrets:
            if hmac.compare_digest(candidate, secret.encode()):
                matched = True
        return matched

    def _is_spawn_secret(self, presented: Any) -> bool:
        """The desktop's secret: handed over in memory, never on disk afterwards."""
        secret = self._env_secret
        if not secret or not isinstance(presented, str) or not presented:
            return False
        return hmac.compare_digest(presented.encode(), secret.encode())

    @property
    def operator_file(self) -> Path | None:
        """Where :meth:`ensure_operator_file` last wrote, if it did."""
        return self._operator_file

    def ensure_operator_file(self, state_dir: Path | None = None) -> Path:
        """Write a fresh operator secret for the local CLI and accept it.

        The file is ``0600`` under a ``0700`` directory and is rotated on
        every call (every boot): a copy an agent somehow took earlier is
        worthless afterwards. Only the path is logged, never the secret.
        Raises :class:`OSError` when the file cannot be written; the caller
        decides whether that is fatal (at boot it is not: the desktop secret
        and the agent token still work, the local CLI is merely an agent).
        """
        path = default_operator_secret_path(state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
        secret = secrets.token_urlsafe(32)
        fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        try:
            os.write(fd, (secret + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        # ``O_CREAT``'s mode only applies to a new file; a leftover one keeps
        # whatever it had, so tighten it explicitly.
        os.chmod(path, 0o600)
        previous = self._file_secret
        self._file_secret = secret
        self._operator_file = path
        self._replace_operator_secret(previous, secret)
        log.info("agent_surface.operator_file_written", path=str(path))
        return path

    def remove_operator_file(self) -> None:
        """Best-effort cleanup of the file written by :meth:`ensure_operator_file`."""
        path = self._operator_file
        previous = self._file_secret
        self._operator_file = None
        self._file_secret = None
        self._replace_operator_secret(previous, None)
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink()

    def export_operator_secret_file(self, state_dir: Path | None = None) -> Path | None:
        """Write the desktop-handed secret to a fresh 0600 file for a re-exec.

        :meth:`load_operator_secret_from_env` deletes the file the desktop
        handed us, so a gateway that re-executes itself in place has to hand
        the secret on the same way or the desktop renderer reconnects as an
        agent. The new image reads and deletes this file at boot exactly as
        it does the desktop's. Returns ``None`` when no desktop secret is
        held. Only the path is logged, never the secret.
        """
        secret = self._env_secret
        if not secret:
            return None
        directory = default_operator_secret_path(state_dir).parent
        directory.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)
        fd, raw_path = tempfile.mkstemp(prefix="operator-secret.reexec-", dir=str(directory))
        try:
            os.write(fd, (secret + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        path = Path(raw_path)
        os.chmod(path, 0o600)
        log.info("agent_surface.operator_secret_exported", path=str(path))
        return path

    def load_operator_secret_from_env(self, environ: dict[str, str] | None = None) -> bool:
        """Read the desktop's secret at boot and scrub every trace of it.

        The file form is preferred: it is deleted right after reading, so a
        child process cannot find it later. The bare variable form is removed
        from this process's environment for the same reason.
        """
        env = os.environ if environ is None else environ
        secret: str | None = None
        path = env.pop(OPERATOR_SECRET_FILE_ENV, None)
        if path:
            try:
                secret = Path(path).read_text(encoding="utf-8").strip() or None
            except OSError as exc:
                log.warning("agent_surface.operator_secret_unreadable", error=str(exc))
            with contextlib.suppress(OSError):
                Path(path).unlink()
        bare = env.pop(OPERATOR_SECRET_ENV, None)
        if secret is None and bare:
            secret = bare.strip() or None
        self.set_operator_secret(secret)
        if secret:
            log.info("agent_surface.operator_secret_loaded", source="file" if path else "env")
        return secret is not None

    # ── console unlock ─────────────────────────────────────────────────

    def mint_unlock_nonce(self, ttl_s: float = UNLOCK_NONCE_TTL_S) -> tuple[str, float]:
        """A single-use nonce the operator's link carries; returns it and its TTL.

        Only a digest is kept. The nonce is worthless once redeemed or after
        *ttl_s*, so the URL that carries it (argv, browser history) is not a
        credential for long. The caller must be a proved operator.
        """
        nonce = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._drop_expired_nonces(now)
            self._unlock_nonces[_digest(nonce)] = now + ttl_s
            while len(self._unlock_nonces) > _MAX_UNLOCK_NONCES:
                self._unlock_nonces.popitem(last=False)
        return nonce, ttl_s

    def _drop_expired_nonces(self, now: float) -> None:
        for key in [k for k, until in self._unlock_nonces.items() if until <= now]:
            del self._unlock_nonces[key]

    def redeem_unlock_nonce(self, presented: Any, label: Any = None) -> str | None:
        """Exchange a live nonce for a remembered session proof; ``None`` when it is not one.

        *label* names the browser in the list of remembered consoles.

        The nonce is consumed whatever happens next: unknown, expired and
        already-redeemed are indistinguishable to the caller.
        """
        if not isinstance(presented, str) or not presented or len(presented) > 256:
            return None
        with self._lock:
            now = self._clock()
            until = self._unlock_nonces.pop(_digest(presented), None)
            self._drop_expired_nonces(now)
            if until is None or until <= now:
                return None
        return self.proofs.mint(label)

    def is_session_proof(self, presented: Any) -> bool:
        """Whether *presented* is a live remembered proof (it slides the proof's expiry)."""
        with self._lock:
            return self.proofs.is_valid(presented)

    def revoke_session_proof(self, presented: Any) -> bool:
        """Drop one proof (a browser forgot itself); later handshakes with it are unbound."""
        with self._lock:
            return self.proofs.revoke(presented)

    def revoke_all_session_proofs(self) -> int:
        with self._lock:
            self._unlock_nonces.clear()
            return self.proofs.revoke_all()

    # ── agent tokens ───────────────────────────────────────────────────

    def mint_token(
        self,
        session_key: str | None,
        agent_id: str | None,
        *,
        api_ceiling: ToolAuthority | None = None,
    ) -> str:
        token = secrets.token_urlsafe(32)
        binding = AgentBinding(
            via="token",
            session_key=session_key or None,
            agent_id=agent_id,
            token_id=_digest(token),
            api_ceiling=api_ceiling,
        )
        with self._lock:
            self._tokens[token] = binding
            while len(self._tokens) > _MAX_TOKENS:
                _old, evicted = self._tokens.popitem(last=False)
                _mark_revoked(evicted.token_id)
        return token

    def revoke_session_tokens(self, session_key: str | None) -> int:
        """Forget every token minted for *session_key*; how many there were.

        Called when the session is deleted (``session.runtime_state``): a token
        names a key, and a session made later under the same key is not the
        one the token was handed out for. A process still holding it is then
        an agent's that names no session (an unknown token).
        """
        from agentos.session.keys import canonicalize_session_key

        key = canonicalize_session_key(session_key)
        if not key:
            return 0
        with self._lock:
            doomed = [
                token
                for token, binding in self._tokens.items()
                if binding.session_key and canonicalize_session_key(binding.session_key) == key
            ]
            for token in doomed:
                _mark_revoked(self._tokens.pop(token).token_id)
        _unbind_open_connections(key)
        return len(doomed)

    def resolve_token(self, presented: Any) -> AgentBinding | None:
        if not isinstance(presented, str) or not presented:
            return None
        with self._lock:
            # Constant-time over the candidate set: the token space is tiny
            # and a timing walk over a 43-char random string is not a real
            # risk, but there is no cost to doing it right.
            for token, binding in self._tokens.items():
                if hmac.compare_digest(token.encode(), presented.encode()):
                    return binding
        return None

    # ── exec windows ───────────────────────────────────────────────────

    def begin_window(self, session_key: str | None) -> int:
        with self._lock:
            handle = self._next_window
            self._next_window += 1
            self._windows[handle] = session_key or None
            return handle

    def end_window(self, handle: int) -> None:
        with self._lock:
            self._windows.pop(handle, None)

    @contextlib.contextmanager
    def exec_window(self, session_key: str | None) -> Iterator[None]:
        handle = self.begin_window(session_key)
        try:
            yield
        finally:
            self.end_window(handle)

    def active_windows(self) -> int:
        with self._lock:
            return len(self._windows)

    def _window_binding(self) -> AgentBinding | None:
        """``via="window"`` while any exec window is open, naming no session.

        A window says that some agent command runs, not that the connection
        is that command's: the command presents its own minted token. So the
        binding is never given the window's session, which would be whichever
        chat happens to run a command now.
        """
        with self._lock:
            if not self._windows:
                return None
            return AgentBinding(via="window")

    # ── admission ──────────────────────────────────────────────────────

    def bind(
        self,
        auth_params: dict[str, Any] | None,
        *,
        remote_operator: bool = False,
        agent_process: bool = False,
        file_secret: bool = True,
        device: str | None = None,
        devices_required: bool = False,
    ) -> AgentBinding | None:
        """The binding for a connection presenting ``auth_params``.

        ``None`` means the operator. The order is the module docstring's: an
        agent token (known or not) and an agent *process* come first and
        cannot be outvoted by any secret; the desktop's in-memory secret and
        ``remote_operator`` (the gateway token proved from another machine,
        see :meth:`attach`) are the operator even while a shell runs; an open
        exec window outranks the on-disk operator file; the file is honoured
        only when *file_secret* (the WebSocket handshake, never HTTP). A
        connection that proves nothing is ``via="unbound"``: agent rules.

        *device* is the standing of the paired device the connection proved
        (``gateway.devices``), if any. A ``verified`` device ranks with the
        desktop's secret: its key is on another machine, where an agent shell
        on this host cannot read it. A ``provisional`` one (the registry's
        seal has not been checked since boot, because the vault is locked)
        ranks with the operator file, below an exec window. With
        *devices_required* the gateway token from another machine proves
        nothing by itself.
        """
        params = auth_params if isinstance(auth_params, dict) else {}
        presented_token = params.get("agentToken")
        if presented_token:
            token = self.resolve_token(presented_token)
            if token is not None:
                return token
            # A token this gateway never minted (or minted before a restart):
            # the client says it is an agent, and adding a secret does not
            # change that. It names no session.
            return self._window_binding() or AgentBinding(via="token")
        if agent_process:
            # A descendant of the gateway, but of which turn is unproved.
            return AgentBinding(via="process")
        secret = params.get("operatorSecret")
        if self._is_spawn_secret(secret) or device == "verified":
            return None
        if remote_operator and not devices_required:
            return None
        window = self._window_binding()
        if window is not None:
            return window
        if device == "provisional":
            return None
        if file_secret and (
            self.is_operator(secret) or self.is_session_proof(params.get("operatorProof"))
        ):
            return None
        return AgentBinding(via="unbound")

    def _operator_via(
        self,
        auth_params: dict[str, Any] | None,
        *,
        remote_operator: bool,
        file_secret: bool,
        device_via: str | None = None,
        devices_required: bool = False,
    ) -> str | None:
        """Which proof :meth:`bind` accepted, for a connection it found to be the operator's.

        A paired device is named whenever it was proved, ahead of the file
        secret or a session proof presented beside it: the method table for
        device connections (``gateway.rpc.device_classes``) reads this.
        """
        params = auth_params if isinstance(auth_params, dict) else {}
        secret = params.get("operatorSecret")
        if self._is_spawn_secret(secret):
            return "desktop"
        if device_via is not None:
            return device_via
        if remote_operator and not devices_required:
            return "remote"
        if file_secret and self.is_operator(secret):
            return "file"
        if file_secret and self.is_session_proof(params.get("operatorProof")):
            return "proof"
        return None

    def attach(
        self,
        access: AccessContext,
        auth_params: dict[str, Any] | None,
        *,
        peer_ip: str | None = None,
        agent_process: bool = False,
        file_secret: bool = True,
        device: Any = None,
        device_signed: bool = False,
        devices_required: bool = False,
        device_session: str | None = None,
    ) -> AccessContext:
        """Mark *access* with its binding.

        *device* is what ``DeviceRegistry.verify_connect`` or
        ``resolve_session`` answered for this connection, ``(device,
        standing)``, or ``None``. *devices_required* is ``[auth.devices] mode
        = "required"``. *device_signed* says the device's key signed this
        connection (the WebSocket handshake), not a session of it;
        *device_session* is the digest of the session it presented instead.

        *peer_ip* is the transport peer (for rule 1b, WebSocket only);
        *agent_process* is :func:`gateway.peer_process.peer_is_descendant` for
        the connection; *file_secret* is false for HTTP requests.
        """
        standing: str | None = None
        device_via: str | None = None
        if device is not None:
            paired, standing = device
            # A passkey's proof is always a session (the browser cannot sign a
            # connect); a raw key's session is the same device as its signature.
            device_via = "device" if paired.key_format == "p256-raw" else "device_session"
            access = replace(
                access,
                device_id=paired.device_id,
                device_signed=device_signed,
                device_session=None if device_signed else device_session,
            )
        binding = self.bind(
            auth_params,
            remote_operator=_token_proved_remotely(access, peer_ip),
            agent_process=agent_process,
            file_secret=file_secret,
            device=standing,
            devices_required=devices_required,
        )
        if binding is None:
            return replace(
                access,
                operator_via=self._operator_via(
                    auth_params,
                    remote_operator=_token_proved_remotely(access, peer_ip),
                    file_secret=file_secret,
                    device_via=device_via,
                    devices_required=devices_required,
                ),
            )
        log.debug(
            "agent_surface.bound",
            via=binding.via,
            session_key=binding.session_key,
            agent_id=binding.agent_id,
        )
        return replace(access, agent=binding)

    def reset(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._windows.clear()
            self._operator_secrets = ()
            self._env_secret = None
            self._file_secret = None
            self._operator_file = None
            self._unlock_nonces.clear()
            self.proofs.reset()


def _token_proved_remotely(access: AccessContext, peer_ip: str | None) -> bool:
    """A Control connection that proved the gateway token from another machine.

    ``credential_verified`` is only set by token auth. The peer must be a
    literal IP that is neither loopback nor one of this host's own addresses:
    an agent shell on the gateway host that dials the host's LAN or container
    address (``172.18.0.2`` in the compose network) is still on this host,
    and the token it presents may well be one it read from the gateway's
    environment or config file. Anything unparsable (a test client, a socket
    path) fails closed, and so does an IPv6 link-local peer, whose zone the
    address check below cannot see.
    """
    if not access.credential_verified or access.surface != ConnectionSurface.CONTROL:
        return False
    host = (peer_ip or "").strip().strip("[]").split("%", 1)[0]
    try:
        addr: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
        return False
    return not is_own_address(addr)


_surface = AgentSurface()


def get_agent_surface() -> AgentSurface:
    return _surface


def ensure_operator_file(state_dir: Path | None = None) -> Path:
    """Module-level shorthand for the process-wide surface (see the method)."""
    return _surface.ensure_operator_file(state_dir)


def remove_operator_file() -> None:
    _surface.remove_operator_file()


def operator_standing(access: Any, auth_params: dict[str, Any] | None) -> dict[str, Any]:
    """What the handshake's hello tells a client about its own standing.

    ``proved`` is true when the connection has no agent binding (the operator
    secret was accepted, or the desktop's own secret). ``via`` is the binding
    that refused it (``window`` while an agent shell runs, ``unbound`` for no
    or a wrong secret, ``token`` / ``process``), and ``presented`` says whether
    the client sent an ``operatorSecret`` at all, so the console can tell
    "paste the secret" from "this secret is not the current one" (it rotates
    on every gateway boot). Never carries a secret.
    """
    params = auth_params if isinstance(auth_params, dict) else {}
    binding = getattr(access, "agent", None)
    return {
        "proved": not isinstance(binding, AgentBinding),
        "via": binding.via if isinstance(binding, AgentBinding) else None,
        "presented": bool(params.get("operatorSecret") or params.get("operatorProof")),
    }


def agent_binding(ctx: Any) -> AgentBinding | None:
    """The binding on an RPC context, tolerant of test doubles.

    A connection keeps the binding its handshake got for its whole life. Once
    the token behind it is revoked (its session was deleted), it is answered
    as a token this gateway does not know: an agent's, naming no session.
    """
    access = getattr(ctx, "access", None)
    binding = getattr(access, "agent", None)
    if not isinstance(binding, AgentBinding):
        return None
    if binding.token_id is not None and binding_revoked(binding):
        return AgentBinding(via="token")
    return binding


#: ``token_id`` of the tokens revoked (their session deleted) or pushed out of
#: the table, newest last; bounded, as the token table is.
_REVOKED: OrderedDict[str, None] = OrderedDict()
_MAX_REVOKED = 16_384
_revoked_lock = threading.Lock()


def _mark_revoked(token_id: str | None) -> None:
    if not token_id:
        return
    with _revoked_lock:
        _REVOKED[token_id] = None
        _REVOKED.move_to_end(token_id)
        while len(_REVOKED) > _MAX_REVOKED:
            _REVOKED.popitem(last=False)


def binding_revoked(binding: AgentBinding) -> bool:
    """Whether the minted token *binding* came from has been revoked or pushed out."""
    if not binding.token_id:
        return False
    with _revoked_lock:
        return binding.token_id in _REVOKED


def _unbind_open_connections(session_key: str) -> None:
    """Re-bind the open connections whose token named *session_key*, which was deleted.

    Each becomes an unknown token's (an agent's, naming no session) and its
    message subscriptions to that key are dropped. :func:`agent_binding`
    answers the same for any connection this misses. Never raises.
    """
    try:
        from agentos.gateway.websocket import drop_session_subscriptions, get_registry
        from agentos.session.keys import canonicalize_session_key

        for conn in get_registry().all():
            access = conn.access
            binding = access.agent
            if (
                isinstance(binding, AgentBinding)
                and binding.via == "token"
                and binding.session_key
                and canonicalize_session_key(binding.session_key) == session_key
            ):
                conn.access = replace(access, agent=AgentBinding(via="token"))
                drop_session_subscriptions(conn.conn_id, session_key)
    except Exception:  # noqa: BLE001 - agent_binding still answers for the rest
        log.debug("agent_surface.unbind_failed", session_key=session_key, exc_info=True)


def recognized_agent(ctx: Any) -> AgentBinding | None:
    """The binding on *ctx* when the gateway recognizes the caller as an agent.

    Token, process and window bindings; not ``unbound`` (see
    :attr:`AgentBinding.recognized`).
    """
    binding = agent_binding(ctx)
    return binding if binding is not None and binding.recognized else None


__all__ = [
    "AGENT_TOKEN_ENV",
    "OPERATOR_SECRET_ENV",
    "OPERATOR_SECRET_FILE_ENV",
    "OPERATOR_SECRET_FILENAME",
    "AgentBinding",
    "AgentSurface",
    "agent_binding",
    "default_operator_secret_path",
    "ensure_operator_file",
    "get_agent_surface",
    "is_own_address",
    "operator_standing",
    "recognized_agent",
    "remove_operator_file",
]
