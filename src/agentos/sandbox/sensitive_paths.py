"""Host paths a tool call may not touch without the owner knowing.

Two tiers. *Secrets* (SSH keys, cloud credentials, a real ``.env``, system
configuration) are the ``secret`` row of the permission table
(``agentos.permission_modes``): Ask and Auto ask the owner, Bypass runs, and a
turn the owner did not start is refused. The *floor* (AgentOS's own vault,
operator proof, approval queue, trading ledger and config, and the filesystem
root as a delete target) is refused in every mode: see :func:`scan_tiers`.

The list is best effort — add entries as production surface grows. It is a
text scan, not a substitute for OS-level permissions.
"""

from __future__ import annotations

import contextlib
import contextvars
import fnmatch
import itertools
import os
import posixpath
import re
import shlex
import stat
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from agentos.redact import CREDENTIAL_FILE_NAMES, CREDENTIAL_HOME_DIRS

# Operator escape hatch — set AGENTOS_SENSITIVE_PATHS_DISABLED=1 to no-op
# the entire sensitive-path block layer. ONLY for trusted single-operator
# environments / E2E testing where sandbox=false + sensitive_path checks
# block valid agent commands like ``ls /etc/...``. Default off.
_DISABLED = os.environ.get("AGENTOS_SENSITIVE_PATHS_DISABLED", "").lower() in (
    "1",
    "true",
    "yes",
    "on",
)


#: macOS volumes ignore letter case by default, so ``~/.AGENTOS/wallets`` is the
#: vault there. Paths are compared as written first (what the markers and the
#: tests on every platform expect), then once more with case folded.
_CASE_INSENSITIVE_HOST = sys.platform == "darwin"

#: Whether path text gets Windows semantics: a drive prefix or a UNC
#: spelling is rooted, and ``\`` is a separator. On POSIX neither holds
#: -- ``x:`` and ``a\b`` are ordinary directory names -- so treating
#: them as Windows spellings there changes verdicts. A module flag so
#: the simulated-Windows test can patch it on any host.
_WINDOWS_HOST = os.name == "nt"


# Host credential FILES, taken from the redaction layer's list so the two
# cannot drift: a name worth scrubbing from output is a name worth blocking at
# the tool boundary. Bare ``credentials`` is excluded — ``~/.aws`` already
# covers ``~/.aws/credentials``, and a loose file called ``credentials``
# elsewhere is not necessarily a host secret.
_HOST_CREDENTIAL_FILES: tuple[str, ...] = tuple(
    sorted(name for name in CREDENTIAL_FILE_NAMES if name != "credentials")
)

# Path prefixes whose contents must not be read/written/deleted by the agent
# in default mode. Strings starting with ``~`` expand to the current user's
# home at check time. Matching is anchored at a path segment boundary (an
# entry matches the path itself or the path plus ``/``), so ``~/.config/gh``
# guards the GitHub CLI directory without reaching ``~/.config/gh-dash`` or
# ``~/.config`` at large.
#
# The directories come from the redaction layer's list, the same way the
# credential filenames do, so an entry added here for ``read_file`` also
# gates ``cat`` of the same path -- the two lists drifted once (#2621), and
# the anchored match is also why ``~/.docker/config`` never guarded
# ``~/.docker/config.json`` (#2623): the shared entry is the directory.
_BASE_SENSITIVE_PREFIXES: tuple[str, ...] = (
    *(f"~/{directory}" for directory in CREDENTIAL_HOME_DIRS),
    # The trading wallet vault: keystores, and in auto-unlock mode the vault
    # password itself (``unlock.key``). An agent trades through the gateway
    # RPC, which signs for it; it never needs to read these.
    "~/.agentos/wallets",
    # A file, not a directory — the entries above all name directories, but the
    # prefix match already accepts an exact path, so a bare file works here and
    # covers the token in its documented home location. Outside home the Vault
    # token can live anywhere, which the paired ``/.vault-token`` entry in
    # :data:`_SENSITIVE_SUFFIXES` catches; the two together are what make the
    # file sensitive wherever it is written.
    "~/.vault-token",
)

_SYSTEM_SENSITIVE_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/boot",
    "/sys",
    "/proc",
    "/dev",
    "/root",
    "/var/log",
    "/lib/systemd",
    "/usr/lib/systemd",
)

#: Device nodes under ``/dev`` that read nothing private and write nowhere:
#: discarding output (``curl -o /dev/null``), the process's own standard
#: streams, the terminal, random bytes, and a descriptor the command already
#: holds (``/dev/fd/3``). Matched exactly after normalizing, never as a
#: prefix, so ``/dev/disk2``, ``/dev/nullx`` and ``/dev/../etc`` stay
#: protected under the ``/dev`` entry above.
_BENIGN_DEVICE_NODES: frozenset[str] = frozenset(
    {
        "/dev/null",
        "/dev/zero",
        "/dev/random",
        "/dev/urandom",
        "/dev/stdin",
        "/dev/stdout",
        "/dev/stderr",
        "/dev/tty",
    }
)
_FD_DEVICE_NODE_RE = re.compile(r"/dev/fd/[0-9]+")


def is_benign_device_path(path: str | Path) -> bool:
    """Whether *path* is one of the harmless device nodes, however it is spelled.

    ``/dev/null``, ``/dev//null`` and ``/dev/./null`` are; ``/dev/disk2``,
    ``/dev/nullx`` and ``/dev/null/../../etc`` are not. Quotes a token may
    still carry are dropped first. This is the one list both the protected-path
    scan and the shell's write-target check read.
    """
    text = str(path).strip().strip("'\"").replace("\\", "/")
    if not text.startswith("/") or text.startswith("//"):
        return False
    normalized = posixpath.normpath(text)
    return normalized in _BENIGN_DEVICE_NODES or bool(_FD_DEVICE_NODE_RE.fullmatch(normalized))


_SENSITIVE_PREFIXES: tuple[str, ...] = (
    *_BASE_SENSITIVE_PREFIXES,
    *(f"~/{name}" for name in _HOST_CREDENTIAL_FILES),
    *_SYSTEM_SENSITIVE_PREFIXES,
)


#: Config files the running gateway reads (``protect_config_path``), besides
#: the state root's own ``config.toml``.
_protected_config_paths: set[str] = set()


def protect_config_path(path: str | Path | None) -> None:
    """Put the gateway's active config file on the floor (called at boot).

    The file holds the trading limits, hooks and tool policy that only the
    operator may change, and the watcher reloads it while the gateway runs;
    an agent's shell or file tool writing it is refused like ``~/.ssh``.
    """
    if not path:
        return
    try:
        _protected_config_paths.add(str(_expanduser(path).resolve(strict=False)))
    except (OSError, RuntimeError):
        _protected_config_paths.add(str(path))


def reset_protected_config_paths() -> None:
    """Forget :func:`protect_config_path` registrations. For tests."""
    _protected_config_paths.clear()


#: Gateway secrets outside the state root's fixed layout (``protect_secret_path``).
_protected_secret_paths: set[str] = set()


def protect_secret_path(path: str | Path | None) -> None:
    """Put a gateway secret file on the floor (registered when it comes into use).

    For instance the OpenAI-compatible API's ``user`` key: an agent's shell
    that read it could reverse ``user`` ids by trying candidates, and one that
    rewrote it would remap every ``user`` to a new session.
    """
    if not path:
        return
    try:
        named = _expanduser(path)
        # By the name with a link in it as well: a command is read as it is written.
        _protected_secret_paths.update({os.path.abspath(named), str(named.resolve(strict=False))})
    except (OSError, RuntimeError):
        _protected_secret_paths.add(str(path))


def reset_protected_secret_paths() -> None:
    """Forget :func:`protect_secret_path` registrations. For tests."""
    _protected_secret_paths.clear()


#: The trading ledger (``agentos.trading.ledger.default_ledger_path``) and the
#: files SQLite keeps beside it. An agent never needs them: it trades, reads
#: its orders and history through the gateway RPC.
TRADING_LEDGER_NAME = "trading.sqlite"
TRADING_LEDGER_SIDECARS: tuple[str, ...] = ("-wal", "-shm", "-journal")


def _runtime_sensitive_prefixes_uncached() -> tuple[str, ...]:
    """AgentOS's own operator proof and config, wherever the state root really is.

    ``~/.agentos/wallets`` above is only the default layout. The vault and the
    gateway's ``operator.secret`` live under ``default_agentos_home()``, which
    honours ``AGENTOS_STATE_DIR`` -- ``/var/lib/agentos`` in the official
    container image, whose ``$HOME`` is elsewhere. Resolved at check time, so
    the floor follows the state root the running process actually uses. The
    state root's ``config.toml`` and the active config file (which may be a
    project-local ``agentos.toml``) are on it too, and so is the operator's
    approval of the operator-only settings in it (``gateway.config_approval``).

    So is the trading ledger with its sidecars: it holds the parked orders the
    operator approves by id, the approved mandates and triggers the engine
    runs unattended, and the daily-cap accounting. An agent that rewrote it
    could redirect an approved send to itself. The engine also seals those rows
    (``agentos.trading.integrity``) and refuses one that was edited, since
    this floor is a text scan; it is the first line, not the only one. The
    pre-upgrade snapshots (``state/snapshots``) carry copies of the ledger and
    of ``config.toml``, and a restore puts them back: they are on it as well.
    """
    from agentos.paths import default_agentos_home, default_vault_kek_dir, vault_kek_dir

    try:
        home = default_agentos_home()
        ledger = str(home / "state" / TRADING_LEDGER_NAME)
        entries = [
            str(home / "wallets"),
            str(home / "config.toml"),
            str(home / "config-approval.toml"),
            ledger,
            *(ledger + suffix for suffix in TRADING_LEDGER_SIDECARS),
            str(home / "state" / "snapshots"),
            # The gateway's own git repositories for GitHub work: what the owner
            # approves is read from them and pushed from them (work.repository).
            str(home / "state" / "work" / "repos"),
        ]
        # What makes a skill's hot-wallet key reachable (tools/skill_signing.py):
        # the operator's approval rows -- one rewritten to "approved" releases
        # the key -- and the store of operator-approved ratchet mandates.
        queue = home / "state" / "approval_queue.sqlite"
        entries.extend(str(queue) + tail for tail in ("", "-wal", "-shm", "-journal"))
        entries.append(str(home / "skill-signing"))
    except (OSError, RuntimeError):
        entries = []
    # The key that seals the vault's unlock.key, kept outside the state root
    # (agentos.trading.unlock_key); just as off-limits as the file it opens.
    # The platform default too when AGENTOS_VAULT_KEK_DIR points elsewhere: a
    # vault sealed before the variable was set keeps its key there until its
    # next auto unlock moves it.
    for kek_dir in (vault_kek_dir, default_vault_kek_dir):
        try:
            entry = str(kek_dir())
        except (OSError, RuntimeError):
            continue
        if entry not in entries:
            entries.append(entry)
    entries.extend(sorted(_protected_config_paths - set(entries)))
    entries.extend(sorted(_protected_secret_paths - set(entries)))
    return tuple(entries)


def runtime_sensitive_prefixes() -> tuple[str, ...]:
    """Memoized within one scan; see :func:`_memoized_scan`."""
    return _memo(("runtime_prefixes",), _runtime_sensitive_prefixes_uncached)


# ── two tiers ────────────────────────────────────────────────────────────────
#
# Everything above is a *secret*: the owner's permission mode decides whether a
# tool call touching it asks (Ask, Auto) or runs (Bypass). A small part of it
# is the *floor*: AgentOS's own vault, operator proof, approval queue, trading
# ledger and config. No mode opens the floor, because the prompt that guards
# moving money is only as strong as those files: an agent that could read
# ``operator.secret`` could answer its own prompts.

_FLOOR_HOME_PREFIXES: tuple[str, ...] = ("~/.agentos/wallets",)
_FLOOR_SUFFIXES: tuple[str, ...] = (
    "/unlock.key",
    "/operator.secret",
    f"/{TRADING_LEDGER_NAME}",
    *(f"/{TRADING_LEDGER_NAME}{suffix}" for suffix in TRADING_LEDGER_SIDECARS),
)

_floor_only: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "sensitive_paths_floor_only", default=False
)


@contextlib.contextmanager
def floor_only() -> Iterator[None]:
    """Run the checks in this module against the floor alone."""
    token = _floor_only.set(True)
    try:
        yield
    finally:
        _floor_only.reset(token)


# ── one scan, one snapshot ───────────────────────────────────────────────────
#
# A single command scan asks the same questions for every word: where home
# is, what the protected roots resolve to, whether a word was already judged.
# Answering each from scratch -- resolving every protected root again for
# every word -- cost ~1.8 ms a word, so a many-thousand-word line held the
# event loop for seconds before any length cap could ask about it (#4456).
#
# The memo below lives for one top-level scan only. Within it the protected
# roots, the environment and the filesystem are read as one snapshot, which
# is what a verdict on one command line means anyway; a registration, an
# environment change or a new symlink takes effect from the next scan, the
# next tool call. Nothing is cached across scans, so no verdict can go stale
# between commands. Tier-dependent answers are keyed by the active tier, so
# the floor pass and the full pass of :func:`scan_tiers` share the answers
# that do not depend on the tier and never each other's verdicts.

_scan_cache: contextvars.ContextVar[dict[tuple[object, ...], object] | None] = (
    contextvars.ContextVar("sensitive_paths_scan_cache", default=None)
)


@contextlib.contextmanager
def _memoized_scan() -> Iterator[None]:
    """Memoize within the outermost scan; nested scans reuse its snapshot."""
    if _scan_cache.get() is not None:
        yield
        return
    token = _scan_cache.set({})
    try:
        yield
    finally:
        _scan_cache.reset(token)


def _memo[T](key: tuple[object, ...], compute: Callable[[], T]) -> T:
    cache = _scan_cache.get()
    if cache is None:
        return compute()
    if key not in cache:
        cache[key] = compute()
    return cache[key]  # type: ignore[return-value]


def scan_tiers(scan: Callable[[], str | None]) -> tuple[str | None, bool]:
    """Run *scan* (any marker function here) and say which tier it hit.

    Returns ``(marker, on_floor)``. The floor is checked first and on its own,
    so a command naming both an SSH key and the vault reports the vault.
    """
    with _memoized_scan():
        with floor_only():
            marker = scan()
        if marker is not None:
            return marker, True
        return scan(), False


def _home_prefixes() -> tuple[str, ...]:
    """The home credential locations in the active tier."""
    if _floor_only.get():
        return _FLOOR_HOME_PREFIXES
    return (*_BASE_SENSITIVE_PREFIXES, *(f"~/{name}" for name in _HOST_CREDENTIAL_FILES))


def _active_suffixes() -> tuple[str, ...]:
    return _FLOOR_SUFFIXES if _floor_only.get() else _SENSITIVE_SUFFIXES


#: ``.env.<this>`` files are templates checked into a repository, not secrets.
_DOTENV_TEMPLATE_TAILS: frozenset[str] = frozenset(
    {"example", "sample", "template", "dist", "defaults"}
)


def _is_dotenv_secret_name(name: str) -> bool:
    """Whether a file name is a real dotenv file (``.env``, ``.env.local``, ...)."""
    if _floor_only.get():
        return False
    if name == ".env":
        return True
    if not name.startswith(".env."):
        return False
    return name[len(".env.") :].lower() not in _DOTENV_TEMPLATE_TAILS


def _all_sensitive_prefixes() -> tuple[str, ...]:
    def compute() -> tuple[str, ...]:
        if _floor_only.get():
            return (*_FLOOR_HOME_PREFIXES, *runtime_sensitive_prefixes())
        return (*_SENSITIVE_PREFIXES, *runtime_sensitive_prefixes())

    return _memo(("all_prefixes", _floor_only.get()), compute)


def _protected_config_files() -> list[str]:
    """The config files on the floor: the state root's and the active one."""

    def compute() -> tuple[str, ...]:
        from agentos.paths import default_agentos_home

        files: list[str] = []
        try:
            files.append(str(default_agentos_home() / "config.toml"))
        except (OSError, RuntimeError):
            pass
        files.extend(sorted(_protected_config_paths - set(files)))
        return tuple(files)

    return list(_memo(("config_files",), compute))


def _is_config_copy_name(leaf: str, name: str) -> bool:
    """Whether *leaf* is a copy AgentOS writes of the config file *name*.

    Every persisted config write first leaves a verbatim backup
    (``config.toml.backup.<stamp>``, ``make_config_backup``) beside the file,
    and the atomic writer stages the new text in ``.config.toml.<rand>.tmp``.
    Both hold the same provider keys and gateway token as the file itself,
    so they are the file as far as the floor is concerned (WAL-17).
    """
    if not name:
        return False
    return leaf.startswith(f"{name}.backup.") or (
        leaf.startswith(f".{name}.") and leaf.endswith(".tmp")
    )


def _config_copy_marker(candidates: list[str], *, fold: bool = False) -> str | None:
    def compute() -> tuple[tuple[str, str, str], ...]:
        forms: list[tuple[str, str, str]] = []
        for entry in _protected_config_files():
            for normalized in _comparison_path_candidates(entry):
                if fold:
                    normalized = normalized.casefold()
                directory, _, name = normalized.rpartition("/")
                forms.append((entry, directory, name))
        return tuple(forms)

    forms = _memo(("config_copy_forms", fold), compute)
    parents = {expanded.rpartition("/")[0] for expanded in candidates}
    if parents.isdisjoint(directory for _entry, directory, _name in forms):
        return None
    for entry, directory, name in forms:
        for expanded in candidates:
            parent, _, leaf = expanded.rpartition("/")
            if parent == directory and _is_config_copy_name(leaf, name):
                return entry
    return None


def _absolute_forms(entry: str) -> list[str]:
    """*entry* as written and with symbolic links resolved, ``/``-separated.

    Letter case is kept: the guard that receives these folds it where the
    host does, and needs the real spelling to look the files up.
    """
    expanded = str(_expanduser(entry))
    forms: list[str] = []
    for resolve in (os.path.abspath, os.path.realpath):
        try:
            form = resolve(expanded).replace("\\", "/")
        except (OSError, ValueError):
            continue
        if form not in forms:
            forms.append(form)
    return forms


def floor_runtime_spec() -> dict[str, object] | None:
    """The floor as plain data, for a check that runs in another process.

    ``execute_code`` hands this to the interpreter it starts, whose audit hook
    (``agentos.tools.builtin.code_exec_guard``) refuses a file operation on a
    floor path the source text never spelled. It is this module's floor at
    the moment of the call (the state root in use, the registered config and
    secret files), so the two checks cannot drift: ``prefixes`` are
    ``[absolute path, marker]`` pairs, ``suffixes`` the file-name tails,
    ``config_copies`` the ``[directory, name]`` of each protected config file
    (its backup and staging copies count as the file), ``casefold`` whether the
    host's file system ignores letter case (Windows, macOS), and ``commands``
    the tables this module reads a command line with
    (:func:`command_tables_spec`), so the guard reads the command line of a
    program the code starts exactly as the shell scan would.

    ``None`` when the layer is switched off (``AGENTOS_SENSITIVE_PATHS_DISABLED``).
    """
    if _DISABLED:
        return None
    with _memoized_scan():
        return _floor_runtime_spec_uncached()


def _floor_runtime_spec_uncached() -> dict[str, object] | None:
    with floor_only():
        entries = _all_sensitive_prefixes()
        suffixes = _active_suffixes()
    prefixes: dict[str, str] = {}
    for entry in entries:
        for form in _absolute_forms(entry):
            prefixes.setdefault(form, entry)
    copies: list[list[str]] = []
    for entry in _protected_config_files():
        for form in _absolute_forms(entry):
            directory, _, name = form.rpartition("/")
            if name and [directory, name] not in copies:
                copies.append([directory, name])
    return {
        "prefixes": [[path, marker] for path, marker in prefixes.items()],
        "suffixes": [suffix.replace("\\", "/") for suffix in suffixes],
        "config_copies": copies,
        "casefold": os.name == "nt" or _CASE_INSENSITIVE_HOST,
        "commands": command_tables_spec(),
    }


# Exact filename tails we never want mutated, regardless of parent directory.
# Covers cases like moving an id_rsa out of ~/.ssh into /tmp.
_BASE_SENSITIVE_SUFFIXES: tuple[str, ...] = (
    "/unlock.key",
    # The gateway's operator secret for the local CLI (gateway.agent_surface).
    # The wallets prefix guards it where it lives; this guards a copy.
    "/operator.secret",
    "/id_rsa",
    "/id_ed25519",
    "/id_ecdsa",
    "/id_dsa",
    "/known_hosts",
    "/authorized_keys",
    "/.env",
    "/.env.local",
    "/.env.development",
    "/.env.production",
    "/.env.test",
    "/.bash_history",
    "/.zsh_history",
    "/.mysql_history",
    "/.psql_history",
    # Pairs with ``~/.vault-token`` above: this entry is what guards a Vault
    # token written outside home. The leading dot is part of the match, so a
    # file merely named ``vault-token`` is left alone.
    "/.vault-token",
    # The trading ledger's prefix entries (``runtime_sensitive_prefixes``)
    # guard it where it lives; these guard a copy of it (and its sidecars).
    f"/{TRADING_LEDGER_NAME}",
    *(f"/{TRADING_LEDGER_NAME}{suffix}" for suffix in TRADING_LEDGER_SIDECARS),
)

# The same credential filenames are blocked as tails too, so moving one out of
# its usual directory does not shake the block off. This is deliberately wider
# than the home-directory prefixes: a project-local ``./.npmrc`` also needs
# ``/elevated full``, matching how ``/.env`` already behaves.
_SENSITIVE_SUFFIXES: tuple[str, ...] = (
    *_BASE_SENSITIVE_SUFFIXES,
    *(f"/{name}" for name in _HOST_CREDENTIAL_FILES),
)

#: The file names the suffixes above end in, case-folded, for the leaf
#: check's fast reject (:func:`_sensitive_leaf_marker`).
_SUFFIX_LEAF_NAMES: frozenset[str] = frozenset(
    suffix[1:].casefold() for suffix in _SENSITIVE_SUFFIXES
)

_WORKSPACE_PARENT_EXCEPTION_MARKERS: tuple[str, ...] = ("/root",)

# Marker reported when a destructive intent targets the filesystem root. Root
# is not in ``_SENSITIVE_PREFIXES`` on purpose: reading or listing ``/`` is
# harmless, so only the delete-intent scan treats it as sensitive.
_ROOT_TARGET_MARKER = "/"

# Path segments that keep a target at the filesystem root: ``/``, ``/.``,
# ``/..`` and ``//`` all resolve to root.
_ROOT_TARGET_SEGMENTS = frozenset({"", ".", "..", "*"})

# A segment made only of glob metacharacters and dots expands across every
# entry of its parent, so at depth 1 it is a root wipe by another spelling:
# ``/*``, ``/**``, ``/?*``, ``/.*`` and ``/[a-z]*`` all sweep the top level.
# Bracket expressions are dropped first so ``/[a-z]*`` counts while a segment
# carrying literal text (``/tmp*``) does not.
_BRACKET_EXPRESSION_RE = re.compile(r"\[[^]]*\]")
_GLOB_ONLY_CHARS = frozenset("*?.")

# Home-relative spelling of Windows' default ``%APPDATA%``, casefolded.
_APPDATA_ROAMING = "~/appdata/roaming"

# Windows runners resolve ``/`` to a drive root (``C:\``), so the drive letter
# is stripped before the segment check.
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

_TOKEN_EDGE_CHARS = " \t\r\n'\"`$(){}[]<>;,|&"
_ABSOLUTE_OR_TILDE_PATH_RE = re.compile(r"(?:~)?/(?:[^\s'\"`$(){}\[\]<>;,|&]+)")
_DOTENV_LITERAL_RE = re.compile(
    r"(?i)(?:^|[\s'\"`$(){}\[\]<>;,|&])"
    r"(?P<path>(?:[^\s'\"`$(){}\[\]<>;,|&]*/)?\.env(?:\.[A-Za-z0-9_.-]+)?)"
    r"(?=$|[\s'\"`$(){}\[\]<>;,|&])"
)


def _expanduser(path: str | Path) -> Path:
    """``Path.expanduser()`` that cannot raise.

    ``~`` expansion goes through ``pwd.getpwnam`` on POSIX, so a token whose
    tail is not a real user name — ``~\\.aws\\credentials``, where the whole
    backslash-separated tail reads as the user — raises ``RuntimeError``, and
    so does any ``~`` in an environment with no resolvable home (a minimal
    container, a headless service account). An exception escaping the
    sensitive-path scanner is worse than a wrong verdict: it turns a security
    check into a tool crash, so every expansion in this module goes through
    here and falls back to the unexpanded path. The string-level candidates in
    ``_comparison_path_candidates`` still catch the sensitive cases.
    """
    candidate = Path(path)
    try:
        return candidate.expanduser()
    except (OSError, RuntimeError):
        return candidate


def _home() -> Path | None:
    """``Path.home()``, or ``None`` where the home directory is indeterminate."""

    def compute() -> Path | None:
        try:
            return Path.home()
        except (OSError, RuntimeError):
            return None

    return _memo(("home",), compute)


def _expand(path: str) -> str:
    """Expand ``~`` and resolve to absolute without requiring existence.

    A long line names a thousand siblings (``$PWD/dev/x0`` ... ``x999``)
    and resolving each from scratch -- a ``stat`` per component, slowest
    on Windows -- was most of the scan. Siblings share a parent, so the
    parent is resolved once per scan and the leaf appended: that is the
    same spelling ``resolve`` gives unless the leaf itself names another
    file (a link or junction, a Windows trailing-dot/space or 8.3
    alias), and those leaves take the full resolve as before.
    """
    expanded = _expanduser(path)
    text = str(expanded)
    separator = text.rfind("/")
    if _WINDOWS_HOST:
        separator = max(separator, text.rfind("\\"))
    leaf = text[separator + 1 :] if separator >= 0 else ""
    if (
        leaf
        and leaf not in {".", ".."}
        and not (_WINDOWS_HOST and ":" in leaf)
        and not _plain_word_aliases_another_name(leaf, expanded)
    ):
        parent = text[:separator] or text[: separator + 1]
        if parent.endswith(":"):
            parent += "/"  # ``C:`` alone is that drive's working directory
        try:
            resolved_parent = _memo(
                ("resolved_parent", parent),
                lambda: str(Path(parent).resolve(strict=False)),
            )
        except (OSError, RuntimeError):
            return path
        return resolved_parent.rstrip("/\\") + os.sep + leaf
    try:
        return str(expanded.resolve(strict=False))
    except (OSError, RuntimeError):
        return path


def _comparison_path(path: str) -> str:
    normalized = _expand(path).replace("\\", "/")
    return normalized.casefold() if os.name == "nt" else normalized


def _windows_trailing_alias_form(candidate: str) -> str:
    """*candidate* with each segment's trailing dots and spaces removed.

    Win32 strips them, so ``config.toml.`` and ``config.toml `` open
    ``config.toml`` -- including for a file that does not exist yet,
    whose resolved spelling may keep the trailing character. Segments
    of nothing but dots are navigation (``.``/``..``) and stay.
    """
    if not (candidate.endswith((".", " ")) or "./" in candidate or " /" in candidate):
        return candidate
    return "/".join(
        segment.rstrip(". ") if segment.strip(". ") else segment for segment in candidate.split("/")
    )


def _comparison_path_candidates(path: str) -> list[str]:
    """The spellings *path* is compared as; memoized within one scan.

    This is the expensive step -- it resolves the path -- and the protected
    roots go through it too, so without the memo every word of a command
    re-resolved every root.
    """

    def compute() -> tuple[str, ...]:
        candidates = [_comparison_path(path)]
        raw = str(path).strip().replace("\\", "/")
        if raw:
            candidates.append(raw.casefold() if os.name == "nt" else raw)
        if raw.startswith("~/"):
            home = _home()
            if home is not None:
                expanded_home = str(home).replace("\\", "/") + raw[1:]
                candidates.append(expanded_home.casefold() if os.name == "nt" else expanded_home)
        # ``%APPDATA%`` is ``~/AppData/Roaming`` by default but can be redirected
        # (roaming profiles, folder redirection), so the ``~/AppData/Roaming/...``
        # entries also match wherever it actually points.
        appdata = os.environ.get("APPDATA")
        if appdata and raw.startswith("~") and raw.casefold().startswith(_APPDATA_ROAMING + "/"):
            expanded_appdata = appdata.replace("\\", "/").rstrip("/") + raw[len(_APPDATA_ROAMING) :]
            candidates.append(expanded_appdata.casefold() if os.name == "nt" else expanded_appdata)
        if _WINDOWS_HOST and any(
            candidate.endswith((".", " ")) or "./" in candidate or " /" in candidate
            for candidate in candidates
        ):
            # The spelling Win32 actually opens (see
            # :func:`_windows_trailing_alias_form`), beside the written
            # and resolved ones -- an extra candidate only ever adds a
            # match the alias would have reached anyway.
            candidates.extend(
                form
                for candidate in list(candidates)
                if (form := _windows_trailing_alias_form(candidate)) != candidate
            )
        return tuple(dict.fromkeys(candidates))

    return list(_memo(("candidates", path), compute))


def _expand_env_vars(text: str) -> str:
    """Expand ``$VAR`` / ``${VAR}`` the way the shell will before execution.

    Tool dispatch ends in a shell (``create_subprocess_shell``), so the text
    this module scans is not what the kernel eventually opens:
    ``cat $HOME/.ssh/config`` reaches the syscall as ``~/.ssh/config``.
    Scanning only the literal text let every prefix in
    :data:`_SENSITIVE_PREFIXES` be side-stepped by spelling the home directory
    as a variable. Undefined names are left as written, so nothing new matches
    on a host where the variable does not exist.
    """
    if "$" not in text and "%" not in text:
        return text

    def compute() -> str:
        try:
            return os.path.expandvars(text)
        except (KeyError, TypeError, ValueError):
            return text

    # The same word is expanded by every layer and tier of one scan;
    # the environment is that scan's snapshot either way.
    return _memo(("expand_env", text), compute)


def _is_rooted_path_text(normalized: str) -> bool:
    """Whether a ``/``-separated path text is rooted on this host.

    ``/etc`` and a UNC ``//server/share`` are. A Windows drive path
    (``C:/Users/...``) is rooted only under Windows semantics: home
    expansion there produces it, so a check that only knew ``/`` read
    the expanded vault as a relative word and prepended the working
    directory to it. On POSIX ``x:/../../F`` is a relative word whose
    first segment is a directory named ``x:``, and it must resolve
    against the command's base like any other relative word. A
    drive-relative ``C:notes`` is not rooted either way -- it hangs
    off that drive's own working directory.
    """
    return normalized.startswith("/") or (
        _WINDOWS_HOST
        and len(normalized) > 2
        and normalized[1] == ":"
        and normalized[2] == "/"
        and normalized[0].isascii()
        and normalized[0].isalpha()
    )


def _is_rooted_word(word: str) -> bool:
    """Whether a raw shell word is rooted, before separator rewriting.

    On POSIX a backslash is an ordinary filename character, so only a
    leading ``/`` roots the word; rewriting ``\\`` to ``/`` first
    would invent a UNC root out of a relative name. Under Windows
    semantics both separators count.
    """
    if _WINDOWS_HOST:
        return _is_rooted_path_text(word.replace("\\", "/"))
    return word.startswith("/")


def _looks_like_rooted_path_text(path: str) -> bool:
    normalized = str(path).strip()
    if _WINDOWS_HOST:
        normalized = normalized.replace("\\", "/")
    return _is_rooted_path_text(normalized) or normalized.startswith("~/")


def _path_name(path: str) -> str:
    normalized = str(path).strip().replace("\\", "/").rstrip("/")
    return PurePosixPath(normalized).name.lower()


def _path_contains(path: str, root: str) -> bool:
    if not path or not root:
        return False
    normalized_path = path.rstrip("/")
    normalized_root = root.rstrip("/")
    return normalized_path == normalized_root or normalized_path.startswith(normalized_root + "/")


def _segment_sweeps_its_parent(segment: str) -> bool:
    """Return whether *segment* is a glob matching every entry beside it.

    ``*``, ``**``, ``?*``, ``.*`` and ``[a-z]*`` all do; ``tmp*`` does not,
    because the literal text narrows it to a named subset.
    """
    if "*" not in segment and "?" not in segment:
        return False
    literal = _BRACKET_EXPRESSION_RE.sub("", segment)
    return all(char in _GLOB_ONLY_CHARS for char in literal)


def _is_root_target(path: str) -> bool:
    """Return whether *path* names — or sweeps — the filesystem root.

    ``rm -rf /`` and its spellings carry no sensitive prefix, so the prefix
    scan never matched them. A target is root when every segment either
    resolves in place (empty, ``.``, ``..``) or globs across the whole level,
    covering ``/``, ``//``, ``/.``, ``/..``, ``/*``, ``/**``, ``/.*`` and
    ``/*/*``.
    """
    # Expanded first for the same reason the prefix scan does it: the shell
    # resolves `rm -rf $ROOTDIR` to a root wipe that the literal text hides.
    normalized = _expand_env_vars(str(path).strip()).replace("\\", "/")
    normalized = _DRIVE_PREFIX_RE.sub("", normalized, count=1)
    if not normalized.startswith("/"):
        return False
    return all(
        segment in _ROOT_TARGET_SEGMENTS or _segment_sweeps_its_parent(segment)
        for segment in normalized.split("/")
    )


def is_sensitive_path(path: str) -> str | None:
    """Return the matched sensitive marker, or None.

    Accepts any absolute or tilde-prefixed path. Relative paths are returned
    as-is without match — callers should resolve beforehand if needed.

    Honors :data:`_DISABLED` (env var ``AGENTOS_SENSITIVE_PATHS_DISABLED``).
    """
    with _memoized_scan():
        return _is_sensitive_path_uncached(path)


def _is_sensitive_path_uncached(path: str) -> str | None:
    if _DISABLED:
        return None
    if not path:
        return None
    if is_benign_device_path(_expand_env_vars(str(path))):
        return None
    # The ordinary-leaf fast reject lives here, not in
    # sensitive_path_marker: that function is the seam callers (and
    # tests) substitute, so a verdict must come from it, never from a
    # shortcut around it.
    text = _expand_env_vars(str(path).strip())
    if _looks_like_rooted_path_text(text) and _ordinary_leaf_outside_roots(text):
        return None
    candidates = _comparison_path_candidates(path)
    for expanded in candidates:
        if _floor_only.get():
            break
        if (
            expanded == "/root/.ssh"
            or expanded.startswith("/root/.ssh/")
            or expanded.endswith("/root/.ssh")
            or "/root/.ssh/" in expanded
        ):
            return "~/.ssh"
    marker = _listed_path_marker(candidates, fold=False)
    if marker is None and _CASE_INSENSITIVE_HOST:
        marker = _listed_path_marker([c.casefold() for c in candidates], fold=True)
    if marker is not None:
        return marker
    if _is_dotenv_secret_name(_path_name(path)):
        return "/.env*"
    return None


def _listed_prefix_forms(
    fold: bool,
) -> tuple[tuple[tuple[str, str], ...], frozenset[str], tuple[str, ...]]:
    """Protected roots as ``(prefix, form)`` pairs, plus fast-reject shapes.

    Precomputed once per scan: the roots do not move between words of one
    command, and rebuilding their spellings per word was the cost #4456
    reports. The set and the ``form + "/"`` tuple let a benign candidate
    be rejected by C-level ``startswith`` over every root at once; a hit
    still walks the pairs in order, so the marker reported is the first
    matching prefix exactly as before.
    """

    def compute() -> tuple[tuple[tuple[str, str], ...], frozenset[str], tuple[str, ...]]:
        pairs: list[tuple[str, str]] = []
        for prefix in _all_sensitive_prefixes():
            for normalized in _comparison_path_candidates(prefix):
                if fold:
                    normalized = normalized.casefold()
                pairs.append((prefix, normalized))
        forms = frozenset(form for _prefix, form in pairs)
        return tuple(pairs), forms, tuple(f"{form}/" for form in forms)

    return _memo(("listed_prefix_forms", _floor_only.get(), fold), compute)


def _listed_path_marker(candidates: list[str], *, fold: bool) -> str | None:
    """The listed prefix, config copy or name tail *candidates* match.

    With *fold* both sides are compared without regard to letter case (the
    candidates arrive folded): ``~/.AGENTOS/wallets`` on a macOS volume.
    """
    pairs, forms, form_prefixes = _listed_prefix_forms(fold)
    if any(expanded in forms or expanded.startswith(form_prefixes) for expanded in candidates):
        for prefix, normalized in pairs:
            if any(
                expanded == normalized or expanded.startswith(normalized + "/")
                for expanded in candidates
            ):
                return prefix
    config_copy = _config_copy_marker(candidates, fold=fold)
    if config_copy is not None:
        return config_copy

    def suffix_forms() -> tuple[tuple[str, str], ...]:
        return tuple(
            (
                suffix,
                suffix.replace("\\", "/").casefold()
                if fold or os.name == "nt"
                else suffix.replace("\\", "/"),
            )
            for suffix in _active_suffixes()
        )

    # Rebuilt per word before: the suffix spellings do not move within a
    # scan, so memoize them beside the prefix forms.
    suffix_pairs = _memo(("listed_suffix_forms", _floor_only.get(), fold), suffix_forms)
    suffixes = tuple(normalized for _suffix, normalized in suffix_pairs)
    if any(expanded.endswith(suffixes) for expanded in candidates):
        for suffix, normalized_suffix in suffix_pairs:
            if any(expanded.endswith(normalized_suffix) for expanded in candidates):
                return suffix
    return None


def _workspace_contains(path: str, workspace: str | Path | None) -> bool:
    if workspace is None:
        return False

    def compute() -> bool:
        try:
            candidate = Path(path).expanduser().resolve(strict=False)
            root = Path(workspace).expanduser().resolve(strict=False)
            candidate.relative_to(root)
            return True
        except (OSError, RuntimeError, ValueError):
            pass
        candidate_paths = _comparison_path_candidates(str(path))
        workspace_paths = _comparison_path_candidates(str(workspace))
        return any(
            _path_contains(candidate, root)
            for candidate in candidate_paths
            for root in workspace_paths
        )

    return _memo(("workspace_contains", path, str(workspace)), compute)


def _workspace_nested_under_marker(workspace: str | Path | None, marker: str) -> bool:
    if workspace is None or marker not in _WORKSPACE_PARENT_EXCEPTION_MARKERS:
        return False

    def compute() -> bool:
        try:
            root = Path(workspace).expanduser().resolve(strict=False)
            marker_root = Path(marker).expanduser().resolve(strict=False)
            if root == marker_root:
                return False
            root.relative_to(marker_root)
            return True
        except (OSError, RuntimeError, ValueError):
            pass
        for workspace_text in _comparison_path_candidates(str(workspace)):
            for marker_text in _comparison_path_candidates(marker):
                if workspace_text != marker_text and _path_contains(workspace_text, marker_text):
                    return True
        return False

    return _memo(("workspace_nested", str(workspace), marker), compute)


def _plain_word_aliases_another_name(word: str, target: str | Path) -> bool:
    """Whether the plain *word* may open a file under a different name.

    The plain-word fast rejects assume the word names the file it
    spells. Windows breaks that three ways: Win32 strips trailing
    dots and spaces (``config.toml.`` opens ``config.toml``), an 8.3
    short name (``CONFIG~1.TOM``) names the long-named file, and a
    junction is not a symbolic link, so ``islink`` misses it. Any of
    those takes the full check, whose resolved spelling names the
    real file. On POSIX a trailing dot or a ``~`` is an ordinary
    filename character and a junction cannot exist, so only the link
    tests run there.

    A ``..`` segment also takes the full check: the link test runs on
    the path as typed, and ``sr*/../notes`` names no directory
    literally, so ``islink`` is false even when ``notes`` links to the
    vault and the shell opens it after expanding the glob.
    """
    if _WINDOWS_HOST and ("~" in word or word.endswith((".", " "))):
        return True
    if ".." in str(target).replace("\\", "/").split("/"):
        return True
    return os.path.islink(target) or os.path.isjunction(target)


def _sensitive_leaf_marker(path: str) -> str | None:
    # Fast reject for the ordinary word. A leaf marker can only come from a
    # candidate spelling ending in a suffix name or a dotenv name, and every
    # spelling of *path* -- as written, home-expanded, resolved -- ends in
    # the same final segment unless that segment is ``.``/``..``, a ``~``
    # expansion, a drive-relative name, or a link or Windows alias whose
    # target is named differently (``notes`` -> ``unlock.key``,
    # ``config.toml.`` -> ``config.toml``). Those take the full check
    # below; everything else is decided by the segment alone, without
    # resolving the word. A trailing slash is stripped before the link test,
    # because ``islink("notes/")`` follows the link it should report, and
    # the alias test reads the final segment before ``strip`` above can
    # erase the trailing space it looks for.
    normalized = str(path).strip().replace("\\", "/").rstrip("/")
    leaf = normalized.rpartition("/")[2]
    raw_leaf = str(path).rstrip("/\\").replace("\\", "/").rpartition("/")[2]
    if (
        leaf
        and leaf not in {".", ".."}
        and ":" not in leaf
        and not normalized.startswith("~")
        and leaf.casefold() not in _SUFFIX_LEAF_NAMES
        and not _is_dotenv_secret_name(leaf.lower())
        and not _plain_word_aliases_another_name(raw_leaf, str(path).strip().rstrip("/\\"))
    ):
        return None
    candidates = _comparison_path_candidates(path)
    fold = os.name == "nt" or _CASE_INSENSITIVE_HOST
    if _CASE_INSENSITIVE_HOST:
        candidates = [*candidates, *(c.casefold() for c in candidates)]
    for suffix in _active_suffixes():
        normalized_suffix = suffix.replace("\\", "/")
        if fold:
            normalized_suffix = normalized_suffix.casefold()
        if any(expanded.endswith(normalized_suffix) for expanded in candidates):
            return suffix
    if _is_dotenv_secret_name(_path_name(path)):
        return "/.env*"
    return None


def sensitive_path_marker(
    path: str,
    *,
    workspace: str | Path | None = None,
) -> str | None:
    """Return a sensitive marker, honoring the active workspace boundary.

    Container deployments commonly place AgentOS's default workspace under
    ``/root/.agentos/workspace``. The broad ``/root`` deny prefix should not
    make that configured workspace unusable, but credential-like leaf files
    such as ``.env`` and private-key names remain blocked.
    """
    # The ordinary word of a long command: no variable, separator or drive
    # to expand, not a credential name, not a link or Windows alias to one.
    # The full check below routes it to the leaf marker, whose fast reject
    # answers None for exactly these words; answering here skips the path
    # machinery a many-thousand-word line would otherwise pay per word.
    if (
        path
        and path == path.strip()
        and path not in {".", ".."}
        and not any(char in path for char in "$%~\\/:")
        and path.casefold() not in _SUFFIX_LEAF_NAMES
        and not _is_dotenv_secret_name(path.lower())
        and not _plain_word_aliases_another_name(path, path)
    ):
        return None
    if "$" in path or "%" in path:
        # The uncached check judges the expanded spelling and nothing
        # else, so judge that spelling under its own memo key: a line
        # naming ``$PWD/dev/x<i>`` a thousand times is also scanned in
        # its expanded spelling, and the two must not each pay.
        expanded = _expand_env_vars(path.strip())
        if expanded != path.strip():
            return sensitive_path_marker(expanded, workspace=workspace)
    with _memoized_scan():
        return _memo(
            ("marker", path, str(workspace) if workspace is not None else None, _floor_only.get()),
            lambda: _sensitive_path_marker_uncached(path, workspace=workspace),
        )


def _ordinary_leaf_outside_roots(text: str) -> bool:
    """Whether rooted *text* provably matches no listed marker.

    A thousand siblings under one parent (``$PWD/dev/x<i>``) each paid
    the full check -- resolve, every prefix form, every suffix -- to
    learn the same thing about their parent. What the parent can reach
    is computed once per scan (:func:`_base_reach`): if it sits inside
    no protected root and the leaf names no root directly below it,
    an ordinary leaf -- not a credential name, dotenv, config-copy
    shape, link or Windows alias -- matches nothing the full check
    would find. Anything else takes the full check as before.
    """
    normalized = text.replace("\\", "/") if _WINDOWS_HOST else text
    parent, separator, leaf = normalized.rpartition("/")
    if not separator or not leaf or leaf in {".", ".."}:
        return False
    if (
        leaf.casefold() in _SUFFIX_LEAF_NAMES
        or _is_dotenv_secret_name(leaf.lower())
        or ".backup." in leaf.casefold()
        or (leaf.startswith(".") and leaf.casefold().endswith(".tmp"))
        or _plain_word_aliases_another_name(leaf, text)
    ):
        return False
    inside, children = _base_reach(parent or "/")
    return not inside and leaf.casefold() not in children


def _sensitive_path_marker_uncached(
    path: str,
    *,
    workspace: str | Path | None = None,
) -> str | None:
    # Expand first: `$HOME/.ssh` is a relative-looking token that the shell
    # turns into an absolute sensitive path, and the narrow leaf-marker
    # fallback below would be the only check it ever faced.
    text = _expand_env_vars(str(path).strip())
    if text and not text.startswith("~") and not _looks_like_rooted_path_text(text):
        return _sensitive_leaf_marker(text)

    marker = is_sensitive_path(text)
    if marker is None:
        return None
    if _workspace_contains(text, workspace) and _workspace_nested_under_marker(workspace, marker):
        leaf_marker = _sensitive_leaf_marker(text)
        return leaf_marker
    return marker


def _param_before(text: str, start: int) -> tuple[str, int] | None:
    """The ``$NAME`` / ``${NAME}`` reference ending where a match starts.

    Returns ``(name, index of the ``$``)``, a closing quote allowed after
    the reference. Read backwards from *start* -- the reference must end
    there (or just before a newline there, where a ``$``-anchored regex
    would also end) -- instead of searching the whole prefix for every
    rooted-path match, which is quadratic on a line naming ``$PWD/…``
    or ``$VAR/…`` thousands of times.
    """
    end = start
    if end > 0 and text[end - 1] == "\n":
        end -= 1
    if end > 0 and text[end - 1] in "\"'":
        end -= 1
    if end == 0:
        return None
    braced = text[end - 1] == "}"
    name_end = end - 1 if braced else end
    index = name_end
    while (
        index > 0
        and text[index - 1].isascii()
        and (text[index - 1].isalnum() or text[index - 1] == "_")
    ):
        index -= 1
    name = text[index:name_end]
    if not name or not (name[0].isascii() and (name[0].isalpha() or name[0] == "_")):
        return None
    if braced:
        if index >= 2 and text[index - 2] == "$" and text[index - 1] == "{":
            return name, index - 2
        return None
    if index >= 1 and text[index - 1] == "$":
        return name, index - 1
    return None


_ASSIGNMENT_VALUE_RE = re.compile(r"[^\s;&|)]*")
_ASSIGNMENT_SEPARATOR_RE = re.compile(r"[\s;&|(]")


def _last_assignment_value(text: str, name: str, before: int) -> str | None:
    """The value of the last ``name=…`` assignment starting before *before*.

    The same assignment a ``findall`` of ``(?:^|[\\s;&|(])name=([^\\s;&|)]*)``
    over ``text[:before]`` would report last, found from the occurrences of
    ``name=`` instead of rescanning the whole prefix for every rooted-path
    match -- on a line of many ``$VAR/path`` words that rescan is
    quadratic. Occurrences are few where the prefix is long, and replaying
    the forward scan over just them -- an occurrence counts only at a
    separator the previous match did not consume, which is how a ``(``
    inside an earlier value (``R=re(R=l``) hides the inner assignment --
    lands on the same last assignment.
    """
    needle = f"{name}="
    last: str | None = None
    consumed_until = 0
    index = text.find(needle, 0, before)
    while index != -1:
        if index == 0 or _ASSIGNMENT_SEPARATOR_RE.match(text[index - 1]):
            match_start = index - 1 if index else 0
            if match_start >= consumed_until:
                value = _ASSIGNMENT_VALUE_RE.match(text, index + len(needle), before)
                last = value.group(0) if value is not None else ""
                consumed_until = value.end() if value is not None else index + len(needle)
        index = text.find(needle, index + 1, before)
    return last
  
  
#: Files looked at under each protected directory for :func:`hard_link_marker`,
#: and how long what was found is used again.
_LINK_SCAN_FILES = 2_000
_LINK_SCAN_TTL_S = 1.0
_link_scans: dict[tuple[str, ...], tuple[float, dict[tuple[int, int], str]]] = {}


def hard_link_marker(path: str | Path) -> str | None:
    """The protected place holding a file that *path* is a hard link to, or None.

    A hard link has a harmless name of its own and resolves to itself, so only
    the identity of the file (device and inode) gives it away. Looked for in
    the protected files and directories of the active tier, by their fixed
    places: not the system directories, not the gateway's git repositories
    (a local clone shares their object files on purpose), and not a file that
    is protected by its name alone (a ``.env`` somewhere else). At most
    ``_LINK_SCAN_FILES`` files per directory are looked at.

    A file with one name costs one ``stat``. The scan is kept for a second:
    a package tree (uv, pnpm) can hold thousands of linked files.
    """
    if _DISABLED:
        return None
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if info.st_nlink < 2 or not stat.S_ISREG(info.st_mode):
        return None
    prefixes = tuple(
        prefix
        for prefix in _all_sensitive_prefixes()
        if prefix not in _SYSTEM_SENSITIVE_PREFIXES
        and not prefix.replace("\\", "/").endswith("/state/work/repos")
    )
    # ``~`` is part of what a prefix means.
    key = (str(_home()), *prefixes)
    now = time.monotonic()
    kept = _link_scans.get(key)
    if kept is None or now - kept[0] >= _LINK_SCAN_TTL_S:
        found: dict[tuple[int, int], str] = {}
        for prefix in prefixes:
            for identity in _linked_files(_expanduser(prefix)):
                found.setdefault(identity, prefix)
        for old in [k for k, (at, _) in list(_link_scans.items()) if now - at >= _LINK_SCAN_TTL_S]:
            _link_scans.pop(old, None)
        kept = (now, found)
        _link_scans[key] = kept
    return kept[1].get((info.st_dev, info.st_ino))


def _linked_files(place: Path) -> Iterator[tuple[int, int]]:
    """``(device, inode)`` of the files at or under *place* that have another name."""

    def names() -> Iterator[str]:
        yield str(place)
        for folder, _folders, files in os.walk(place):
            for name in files:
                yield os.path.join(folder, name)

    for name in itertools.islice(names(), _LINK_SCAN_FILES):
        try:
            info = os.stat(name)
        except OSError:
            continue
        if info.st_nlink > 1 and stat.S_ISREG(info.st_mode):
            yield info.st_dev, info.st_ino


#: A ``$NAME`` / ``${NAME}`` reference (closing quote allowed) ending where a
#: rooted-path match starts.
_PARAM_BEFORE_RE = re.compile(
    r"(?:\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*))[\"']?$"
)


#: ``PWD`` as a name of its own, and the two ways a command reads it whole.
_PWD_NAME_RE = re.compile(r"(?<![A-Za-z0-9_])PWD(?![A-Za-z0-9_])")
_PWD_USE_RE = re.compile(r"\$PWD(?![A-Za-z0-9_])|\$\{PWD\}")
#: A builtin that changes the working directory, as a word of its own.
_CHANGES_DIRECTORY_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:cd|pushd|popd|chdir)(?![A-Za-z0-9_./-])"
)
#: ``cd`` and one operand in plain characters, the whole of the command.
_PLAIN_CD_RE = re.compile(r"cd[ \t]+([A-Za-z0-9_./@+-]+)(?=$|[ \t\n;&|)])")
#: Text that may change the directory without the word ``cd`` appearing as one.
_HIDDEN_CD_RE = re.compile(r"c['\"\\]+d|(?<![A-Za-z0-9_])(?:eval|alias|source)(?![A-Za-z0-9_])")


def _working_directory_is_below_root(text: str, cwd: str | Path | None) -> bool:
    """Whether ``$PWD`` holds a directory other than the root wherever *text* uses it.

    A shell sets ``PWD`` to the directory it starts in, so it is never unset
    or empty there: ``$PWD/dev`` is ``/dev`` only if that directory is the
    root. *cwd* is where the command starts (unknown: not claimed). From
    there only ``cd``, ``pushd`` and ``popd`` move it, and only naming ``PWD``
    sets it. So ``PWD`` may appear only as ``$PWD`` / ``${PWD}``, and every
    ``cd`` must name, in plain characters, a directory that cannot be the
    root: no ``..`` to climb with, no option, nothing the shell fills in.
    """
    if cwd is None:
        return False
    # The starting directory as the host spells it: ``/home/<user>/work`` on
    # POSIX, ``C:\\Users\\me\\work`` on Windows, where ``$PWD`` holds the
    # drive path and ``$PWD/dev`` is that directory's ``dev`` -- only a
    # command started in a root itself (``/``, ``C:\\``, a bare UNC
    # share) can make it ``/dev``.
    base = str(cwd).replace("\\", "/")
    if not _is_rooted_path_text(base):
        return False
    segments = [seg for seg in posixpath.normpath(base).split("/") if seg]
    if segments and len(segments[0]) == 2 and segments[0][1] == ":":
        segments = segments[1:]  # the drive letter is not a directory
    elif base.startswith("//"):
        segments = segments[2:]  # nor are a UNC server and its share
    if not segments:
        return False
    if len(_PWD_NAME_RE.findall(text)) != len(_PWD_USE_RE.findall(text)):
        return False
    if _HIDDEN_CD_RE.search(text):
        return False
    for change in _CHANGES_DIRECTORY_RE.finditer(text):
        operand = _PLAIN_CD_RE.match(text, change.start())
        if operand is None:
            return False
        target = operand.group(1)
        if target.startswith("-") or ".." in target.split("/"):
            return False
        if target.startswith("/") and not posixpath.normpath(target).strip("/"):
            return False
    return True


def _continues_a_path(text: str, start: int, cwd: str | Path | None = None) -> bool:
    """Whether the rooted-path match at *start* is the tail of a longer path.

    ``projects/dev`` and ``./dev`` are not ``/dev``. Neither is ``$R/dev``
    once ``R=…`` was assigned earlier in the command; the shell layer
    (:func:`_shell_marker`) checks what it expands to. A variable the command
    does not assign may be unset, and then ``$R/dev`` is ``/dev``, so it stays
    reported. So does ``../dev``, which can climb to ``/dev``. ``$PWD`` is the
    one variable a shell always sets: ``$PWD/dev`` is not ``/dev`` where the
    command, started in *cwd*, cannot be in the root
    (:func:`_working_directory_is_below_root`).
    """
    if start == 0:
        return False
    param = _param_before(text, start)
    if param is not None:
        name, param_start = param
        assigned = _last_assignment_value(text, name, param_start)
        if assigned is None and name == "PWD":
            # Memoized: a long line may name ``$PWD/…`` many times, and
            # this reads the whole line each time it is asked.
            return _memo(
                ("below_root", text, str(cwd) if cwd is not None else None),
                lambda: _working_directory_is_below_root(text, cwd),
            )
        if assigned is None:
            return False
        # ``R=`` and ``R=/`` make ``$R/dev`` the rooted ``/dev`` (or ``//dev``).
        value = assigned.strip("'\"")
        return bool(value) and (value[-1].isalnum() or value[-1] in "._-")
    segment_start = start
    while segment_start > 0 and text[segment_start - 1] not in _TOKEN_EDGE_CHARS + "/=:@":
        segment_start -= 1
    segment = text[segment_start:start]
    if not segment or segment == "..":
        return False
    return all(char.isalnum() or char in "._-" for char in segment)


#: Characters that make ``shlex`` read a line differently from a plain
#: whitespace split: quotes, escapes and punctuation operators.
_SHLEX_SPECIAL_CHARS = frozenset("\"'\\;()<>|&")


def _shlex_split(text: str) -> tuple[str, ...]:
    def compute() -> tuple[str, ...]:
        if _SHLEX_SPECIAL_CHARS.isdisjoint(text):
            return tuple(text.split())
        try:
            return tuple(shlex.split(text))
        except ValueError:
            return tuple(text.split())

    return _memo(("shlex_split", text), compute)


def _scan_text_for_marker(
    text: str,
    *,
    workspace: str | Path | None = None,
    cwd: str | Path | None = None,
) -> str | None:
    def tokenize() -> tuple[tuple[str, ...], tuple[tuple[str, int], ...]]:
        # The shlex and plain splits name most words twice; a word
        # already judged in this scan cannot change the first marker,
        # so judge each distinct candidate once, in first-seen order.
        # Tokenizing is memoized: both tiers scan the same spellings.
        seen: set[str] = set()
        candidates: list[str] = []
        for raw in (*_shlex_split(text), *text.split()):
            if "://" in raw:
                continue
            candidate = raw.strip(_TOKEN_EDGE_CHARS)
            if candidate and candidate not in seen:
                seen.add(candidate)
                candidates.append(candidate)
        with_context = (
            *(
                (match.group(0), match.start())
                for match in _ABSOLUTE_OR_TILDE_PATH_RE.finditer(text)
            ),
            *(
                (match.group("path"), match.start("path"))
                for match in _DOTENV_LITERAL_RE.finditer(text)
            ),
        )
        return tuple(candidates), with_context

    candidates, with_context = _memo(("scan_tokens", text), tokenize)
    for candidate in candidates:
        marker = sensitive_path_marker(candidate, workspace=workspace)
        if marker is not None:
            return marker

    for raw, start in with_context:
        candidate = raw.strip(_TOKEN_EDGE_CHARS)
        if not candidate or candidate.startswith("//") or "://" in candidate:
            continue
        if start >= 2 and text[max(0, start - 3) : start] == "://":
            continue
        if _continues_a_path(text, start, cwd):
            continue
        marker = sensitive_path_marker(candidate, workspace=workspace)
        if marker is not None:
            return marker

    return None


def sensitive_path_in_text(
    text: str,
    *,
    workspace: str | Path | None = None,
    cwd: str | Path | None = None,
) -> str | None:
    """Return the first sensitive path marker appearing in free-form text.

    This is intentionally conservative glue for shell/Python-code scanners.
    Structured callers should still resolve concrete paths and call
    :func:`is_sensitive_path` directly. *cwd* is the directory a shell
    command runs in; with it, relative paths, ``cd`` chains and globs are
    resolved the way the shell will resolve them (:func:`_shell_marker`).

    Honors :data:`_DISABLED` (env var ``AGENTOS_SENSITIVE_PATHS_DISABLED``).
    """
    with _memoized_scan():
        # The inert-pattern spelling is what every layer below scans, as
        # before; memoized so the floor and full passes of one scan (and
        # a long line) pay the substitution once.
        original = text
        text = _memo(
            ("without_search_patterns", original),
            lambda: _without_search_patterns(original),
        )
        marker = _literal_marker_in_text(text, workspace=workspace, cwd=cwd)
        if marker is not None or _DISABLED or not text:
            return marker
        marker = _shell_marker(text, workspace=workspace, cwd=cwd)
        if marker is not None:
            return marker
        return _recursive_ancestor_marker(text, workspace=workspace, cwd=cwd)


#: ``grep``, at the start of a command, flags that take no value, then one
#: single-quoted word: the pattern it searches for.
_SEARCH_PATTERN_RE = re.compile(
    r"(?:^|[;&|(\n`])[ \t]*(?:e|f)?grep(?:[ \t]+-[EinoclvwxqshHa]+)*[ \t]+"
    r"'(?P<pattern>[^'\n]*)'(?=$|[ \t\n;&|)`])"
)


def _without_search_patterns(text: str) -> str:
    """*text* with ``\\.`` in a ``grep`` pattern operand no longer reading as ``/.``.

    The scan takes a backslash for a path separator (it is one on Windows), so
    ``grep -Ei 'lock|\\.npmrc'`` read as naming ``/.npmrc``. ``grep`` matches
    its pattern operand against its input and never opens it: the first
    operand, when every word before it is a flag that takes no value. With
    ``-e`` or ``-f`` (not among those flags) the first operand is a file, and
    an option's value may be a glob of files to read (``--include``), so
    neither is touched; nor is any other program, which may read the same
    text as a path or as code. Single quotes only: the shell hands the word
    over as written. Every other word of the command is scanned as before.
    """
    if "grep" not in text or "\\." not in text:
        return text

    def inert(match: re.Match[str]) -> str:
        start, end = match.span("pattern")
        whole = match.group(0)
        offset = match.start()
        pattern = match.group("pattern").replace("\\.", "_")
        return whole[: start - offset] + pattern + whole[end - offset :]

    return _SEARCH_PATTERN_RE.sub(inert, text)


def _literal_marker_in_text(
    text: str,
    *,
    workspace: str | Path | None = None,
    cwd: str | Path | None = None,
) -> str | None:
    if _DISABLED:
        return None
    if not text:
        return None

    # `$HOME/.ssh/config` survives token scanning as the relative-looking
    # `HOME/.ssh/config` (the leading `$` is stripped as a token edge), so the
    # expanded spelling has to be scanned in its own right. Scan it FIRST: the
    # unexpanded text of `${HOME}/.npmrc` also yields the bare `/.npmrc` (the
    # `}` is a token edge too), which matches as a filename tail and would
    # report that instead of the `~/.npmrc` prefix the expansion resolves to.
    # Both block, but the two spellings must report the same marker.
    # Three spellings of the same command can each reach the scanner
    # differently, and on Windows they disagree about which marker to report.
    # `$HOME` expands to `C:\Users\<name>`, `shlex.split` runs in POSIX mode
    # and eats the backslashes, and what is left is drive-relative -- so it
    # falls through to the filename-tail fallback and answers `/.npmrc` where
    # the tilde spelling answers `~/.npmrc`. Since a credential filename is now
    # both a home prefix and a tail, whichever spelling is scanned first would
    # decide the marker.
    #
    # So every spelling is scanned and the home prefix wins outright: `~/X` and
    # `$HOME/X` name the same file and must report the same marker, which is
    # the parity property #985 exists to protect. A tail is only reported when
    # no spelling could reach the prefix at all.
    def compute_spellings() -> tuple[str, ...]:
        expanded = _expand_env_vars(text)
        normalized = expanded.replace("\\", "/") if "\\" in expanded else expanded
        return tuple(dict.fromkeys((expanded, normalized, text)))

    spellings = _memo(("literal_spellings", text), compute_spellings)

    tail_marker: str | None = None
    for spelling in spellings:
        marker = _scan_text_for_marker(spelling, workspace=workspace, cwd=cwd)
        if marker is None:
            continue
        if marker.startswith("~/"):
            return marker
        if tail_marker is None:
            tail_marker = marker
    return tail_marker


# ── what the shell will do to a token before anything opens it ──────────────
#
# The literal scan above matches path *text*. The shell then expands globs and
# variables and applies ``cd`` before the kernel sees a path, which is how
# ``cat ~/.agentos/wal*/operator.secret``, ``D=wallets; cat ~/.agentos/$D/x``
# and ``cd ~/.agentos && cd wallets && cat operator.secret`` reached the
# operator secret. This layer approximates those expansions for the paths
# that guard credentials. It is still a floor, not a sandbox: the gateway's
# agent binding does not rely on it (gateway.agent_surface).

_GLOB_CHARS = frozenset("*?[")
#: A parameter or command substitution the scanner cannot evaluate. In a path
#: it can expand to anything, so it is matched as ``*``.
_UNEVALUATED_RE = re.compile(
    r"\$\{[^}]*\}|\$\([^)]*\)|`[^`]*`|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@*#?!-]"
)
_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_PARAM_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_SHELL_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")", ";;", "|&", "\n"})
_CD_COMMANDS = frozenset({"cd", "pushd"})
#: AgentOS's own secret files, matched by name when a glob could spell them
#: (``unlock.k?y``). Only names with this much literal text count, so ``*``
#: or ``*.key`` on its own is not read as one of them.
_GLOB_SENSITIVE_NAMES: tuple[str, ...] = ("operator.secret", "unlock.key")
_GLOB_NAME_MIN_LITERALS = 6


def _shell_words(text: str) -> list[str]:
    """The shell's words for *text*; memoized within one scan.

    The literal, shell and recursive-ancestor layers each parse the same
    line, in both tiers, and ``shlex`` is the slowest part of a long line
    once the per-word checks are cheap.
    """
    if _WINDOWS_HOST and "\\" in text:
        # A backslash is a path separator there, not a POSIX escape:
        # left for ``shlex`` it eats the separators of a drive path
        # (``cd C:\\...\\state`` reads as one mangled relative word),
        # so the ``cd`` target -- and every relative word resolved
        # against it -- names a directory that does not exist.
        text = text.replace("\\", "/")

    def compute() -> tuple[str, ...]:
        if _SHLEX_SPECIAL_CHARS.isdisjoint(text):
            return tuple(text.split())
        try:
            lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            return tuple(lexer)
        except ValueError:
            return tuple(text.split())

    return list(_memo(("shell_words", text), compute))


def _expand_assignments(word: str, assigned: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return assigned.get(name, match.group(0))

    return _PARAM_RE.sub(replace, word) if "$" in word else word


def _glob_targets() -> list[tuple[list[str], str]]:
    """``(segments, marker)`` for each credential location a glob must not reach.

    Home credential directories and files plus AgentOS's own operator proof;
    the system prefixes (``/etc``, ``/proc``) are left to the literal scan, so
    ``ls /*`` stays an ordinary command. A glob only ever expands to paths
    that exist, so a location that does not is not a target.
    """

    def compute() -> list[tuple[list[str], str]]:
        targets: list[tuple[list[str], str]] = []
        entries = (*_home_prefixes(), *runtime_sensitive_prefixes())
        for entry in entries:
            for candidate in _comparison_path_candidates(entry):
                if _is_rooted_path_text(candidate) and os.path.lexists(candidate):
                    targets.append(([seg for seg in candidate.split("/") if seg], entry))
        return targets

    return _memo(("glob_targets", _floor_only.get()), compute)


def _segment_matches(pattern: str, name: str) -> bool:
    if not any(char in _GLOB_CHARS for char in pattern):
        return pattern == name
    # The shell's ``*`` and ``?`` do not match a leading dot.
    if name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, pattern)


def _pattern_reaches(pattern: list[str], target: list[str]) -> bool:
    """Whether a path *pattern* matches could be *target* or lie inside it."""
    if not target:
        return True
    if not pattern:
        return False
    head = pattern[0]
    if head == "**":
        return _pattern_reaches(pattern[1:], target) or _pattern_reaches(pattern, target[1:])
    if _segment_matches(head, target[0]):
        return _pattern_reaches(pattern[1:], target[1:])
    return False


def _absolute_text(word: str, base: Path | None) -> str | None:
    expanded = _expand_env_vars(word)
    if (
        expanded == "~"
        or expanded.startswith("~/")
        or (_WINDOWS_HOST and expanded.startswith("~\\"))
    ):
        home = _home()
        if home is None:
            return None
        expanded = str(home) + expanded[1:]
    if not _WINDOWS_HOST:
        # POSIX: a backslash is an ordinary filename character, so
        # ``a\\b/../../F`` climbs out of the single directory ``a\\b``.
        # Collapse ``..`` against the text as written first (main's
        # order); rewriting separators first would read ``a/b`` as two
        # segments and land one level shallower.
        if not expanded.startswith("/"):
            if base is None:
                return None
            expanded = f"{base}/{expanded}"
        if "//" not in expanded and "/." not in expanded and not expanded.endswith("/"):
            return expanded.replace("\\", "/")
        return os.path.normpath(expanded).replace("\\", "/")
    # ``/``-separated from here: on Windows the home expansion above is
    # ``C:\\Users\\...``, which is rooted even though it does not start
    # with ``/`` -- prepending *base* to it (or answering ``None`` with
    # no base) is how ``cd ~/.agentos && cat wallets`` and a recursive
    # read of ``~/.agentos`` slipped past the floor there.
    normalized = expanded.replace("\\", "/")
    if not _is_rooted_path_text(normalized):
        if base is None:
            return None
        base_text = str(base).replace("\\", "/").rstrip("/")
        normalized = f"{base_text}/{normalized}"
    if "//" not in normalized and "/." not in normalized and not normalized.endswith("/"):
        return normalized
    return posixpath.normpath(normalized)


def _glob_config_copy_marker(segments: list[str]) -> str | None:
    """A glob whose matches include a backup or temp copy of a protected config.

    A copy's name carries a timestamp or a random part, so it cannot be a
    fixed glob target: the config's directory is listed (one directory, and
    only when the pattern's parent names it) and the pattern is tried on
    each copy that is actually there.
    """
    if not segments:
        return None

    def compute() -> str | None:
        parent, last = segments[:-1], segments[-1]
        for entry in _protected_config_files():
            for candidate in _comparison_path_candidates(entry):
                if not _is_rooted_path_text(candidate):
                    continue  # as in ``_glob_targets``: rooted spellings only
                directory, _, name = candidate.rpartition("/")
                wanted = [seg for seg in directory.split("/") if seg]
                if len(wanted) != len(parent) or not all(
                    _segment_matches(pattern, actual)
                    for pattern, actual in zip(parent, wanted, strict=True)
                ):
                    continue
                try:
                    leaves = os.listdir(directory or "/")
                except OSError:
                    continue
                for leaf in leaves:
                    folded = leaf.casefold() if os.name == "nt" else leaf
                    if _is_config_copy_name(folded, name) and _segment_matches(last, leaf):
                        return entry
        return None

    return _memo(("glob_config_copy", tuple(segments)), compute)


def _glob_target_index() -> dict[tuple[str, ...], tuple[int, str]]:
    """Glob targets by segment tuple, for exact (glob-free) words.

    An exact word reaches a target only by naming it or lying inside
    it (``_pattern_reaches`` with no glob segment to consume the
    rest), so hashing the word's own prefixes against this index
    finds the first reaching target without walking every target.
    """

    def compute() -> dict[tuple[str, ...], tuple[int, str]]:
        targets: dict[tuple[str, ...], tuple[int, str]] = {}
        for index, (target, marker) in enumerate(_glob_targets()):
            targets.setdefault(tuple(target), (index, marker))
        return targets

    return _memo(("glob_target_index", _floor_only.get()), compute)


def _glob_marker(word: str, bases: list[Path]) -> str | None:
    return _memo(
        ("glob_marker", word, tuple(str(base) for base in bases), _floor_only.get()),
        lambda: _glob_marker_uncached(word, bases),
    )


def _glob_marker_uncached(word: str, bases: list[Path]) -> str | None:
    pattern_text = _expand_env_vars(word)
    if "$" in pattern_text or "`" in pattern_text:
        pattern_text = _UNEVALUATED_RE.sub("*", pattern_text)
    anchors: list[Path | None] = (
        [None]
        if pattern_text.startswith("~") or _is_rooted_word(pattern_text)
        else list(bases) or [None]
    )
    targets = _glob_targets()
    # A word whose variables all expanded (``$PWD/dev/x<i>`` a thousand
    # times) carries no glob at all: reaching a target is then naming
    # it or lying inside it, a config copy must spell
    # its backup/staging shape, and a sensitive name must match
    # exactly -- none of which needs the pattern machinery per word.
    exact = _GLOB_CHARS.isdisjoint(pattern_text)
    for base in anchors:
        absolute = _absolute_text(pattern_text, base)
        if absolute is None:
            continue
        segments = [seg for seg in absolute.split("/") if seg]
        if exact:
            if segments:
                target_index = _glob_target_index()
                hits = [
                    hit
                    for length in range(len(segments) + 1)
                    if (hit := target_index.get(tuple(segments[:length]))) is not None
                ]
                if hits:
                    return min(hits)[1]
        else:
            for target, marker in targets:
                if _pattern_reaches(segments, target):
                    return marker
        last = segments[-1] if segments else ""
        if not exact or ".backup." in last or (last.startswith(".") and last.endswith(".tmp")):
            copy_marker = _glob_config_copy_marker(segments)
            if copy_marker is not None:
                return copy_marker
        literals = sum(1 for char in last if char not in "*?[]")
        if literals >= _GLOB_NAME_MIN_LITERALS:
            for name in _GLOB_SENSITIVE_NAMES:
                if last == name if exact else _segment_matches(last, name):
                    return f"/{name}"
    return None


def _within(path: Path, root: Path | None) -> bool:
    if root is None:
        return False

    def compute() -> bool:
        try:
            path.resolve(strict=False).relative_to(root.resolve(strict=False))
        except (OSError, RuntimeError, ValueError):
            return False
        return True

    return _memo(("within", str(path), str(root)), compute)


def _is_glob_or_unevaluated(word: str) -> bool:
    """Whether *word* carries a glob or a substitution the shell expands."""
    if not _GLOB_CHARS.isdisjoint(word):
        return True
    return ("$" in word or "`" in word) and _UNEVALUATED_RE.search(word) is not None


def _base_reach(base: str | Path) -> tuple[bool, frozenset[str]]:
    """What a plain relative word under *base* could reach, precomputed.

    ``(inside, children)``: whether *base* itself sits inside a protected
    root, and the first segment of every protected root directly below
    it. A plain word -- one segment, no variable -- resolved against
    *base* can only match a protected prefix when the base is inside one
    or the word names the next segment of one (``wallets`` under
    ``~/.agentos``); the leaf-name, config-copy and link cases are the
    caller's to exclude. The ``/root/.ssh`` spelling the prefix scan
    reports wherever it appears makes ``.ssh`` a child of any ``root``.
    """

    def compute() -> tuple[bool, frozenset[str]]:
        # Folded on every host: over-approximating reach only costs the
        # full check, while a case-insensitive volume must not slip past.
        base_forms = [form.casefold() for form in _comparison_path_candidates(str(base))]
        inside = False
        children: set[str] = set()
        pairs, _forms, _prefixes = _listed_prefix_forms(fold=True)
        for _prefix, form in pairs:
            for base_form in base_forms:
                root = base_form.rstrip("/")
                if root == form or root.startswith(form + "/"):
                    inside = True
                elif form.startswith(root + "/"):
                    children.add(form[len(root) + 1 :].split("/")[0].casefold())
        if any(form.rstrip("/").casefold().endswith("/root") for form in base_forms):
            children.add(".ssh")
        # The prefix scan matches the root-home ``.ssh`` spelling
        # wherever it appears in a path, so a base inside it (macOS
        # root's home is under ``/var``) is inside a protected root
        # even though no listed prefix is an ancestor of it.
        if any(
            "/root/.ssh/" in form.casefold() or form.rstrip("/").casefold().endswith("/root/.ssh")
            for form in base_forms
        ):
            inside = True
        return inside, frozenset(children)

    return _memo(("base_reach", str(base), _floor_only.get()), compute)


def _shell_marker(
    text: str,
    *,
    workspace: str | Path | None,
    cwd: str | Path | None,
) -> str | None:
    """Sensitive paths the literal scan missed but the shell would open."""
    words = _shell_words(text)
    workspace_root = _expanduser(workspace) if workspace is not None else None
    start = _expanduser(cwd) if cwd is not None else workspace_root
    bases: list[Path] = [start] if start is not None else []

    # In-command assignments (``D=wallets; cat ~/.agentos/$D/…``) expand
    # before the rest is read, each against the ones before it
    # (``A=~/.agentos; B=$A/config.toml``).
    assigned: dict[str, str] = {}
    for word in words:
        match = _ASSIGNMENT_RE.match(word) if "=" in word else None
        if match is not None:
            assigned[match.group(1)] = _expand_assignments(match.group(2), assigned)
    literal_words = words
    if assigned:
        words = [_expand_assignments(word, assigned) for word in words]

    # ``cd`` chains: each target is a directory the following words resolve
    # against, and a sensitive directory in its own right.
    current = start
    for index, word in enumerate(words[:-1]):
        if word not in _CD_COMMANDS:
            continue
        target = words[index + 1]
        if target in _SHELL_OPERATORS or target.startswith("-"):
            continue
        absolute = _absolute_text(target, current)
        if absolute is None:
            continue
        if _is_glob_or_unevaluated(target):
            marker = _glob_marker(target, [current] if current is not None else [])
        else:
            marker = sensitive_path_marker(absolute, workspace=workspace)
        if marker is not None:
            return marker
        current = Path(absolute)
        bases.append(current)
    bases = list(dict.fromkeys(bases))
    outside_bases = [base for base in bases if not _within(base, workspace_root)]

    for literal, word in zip(literal_words, words, strict=True):
        if (
            not word
            or word in _SHELL_OPERATORS
            or word.startswith("-")
            or "://" in word
            or ("=" in word and _ASSIGNMENT_RE.match(word))
        ):
            continue
        if _is_glob_or_unevaluated(word):
            marker = _glob_marker(word, bases)
            if marker is not None:
                return marker
            continue
        if word.startswith("~") or _is_rooted_word(word):
            if word == literal:
                continue  # absolute: the literal scan already saw it
            # An assignment spelled it (``A=~/.agentos; cp x $A/config.toml``);
            # the literal scan only saw ``$A``.
            absolute = _absolute_text(word, None)
            marker = (
                sensitive_path_marker(absolute, workspace=workspace)
                if absolute is not None
                else None
            )
            if marker is not None:
                return marker
            continue
        # A relative word reaches a credential only from a directory outside
        # the workspace (``cd ~/.agentos``, a workdir of ``~``) or by climbing
        # out of it with ``..``; only those are resolved, so ordinary words in
        # an ordinary command are never read as paths.
        climbs = ".." in word.replace("\\", "/").split("/")
        # A plain word resolved against a base outside the workspace is
        # the many-thousand-word case: skip the bases it cannot reach a
        # protected root from (:func:`_base_reach`), unless it is itself
        # a credential name, a config-copy name, or a link or Windows
        # alias to one.
        plain = (
            not climbs
            and word not in {".", ".."}
            and not any(char in word for char in "/\\$%:")
            and word.casefold() not in _SUFFIX_LEAF_NAMES
            and not _is_dotenv_secret_name(word.lower())
            and ".backup." not in word.casefold()
            and not (word.startswith(".") and word.casefold().endswith(".tmp"))
        )
        for base in bases if climbs else outside_bases:
            if plain:
                inside, children = _base_reach(base)
                if not inside and word.casefold() not in children:
                    if not _plain_word_aliases_another_name(word, base / word):
                        continue
            absolute = _absolute_text(word, base)
            if absolute is None:
                continue
            marker = sensitive_path_marker(absolute, workspace=workspace)
            if marker is not None:
                return marker
    return None


# ── recursive reads of an ANCESTOR of a protected directory ─────────────────
#
# The literal and shell scans above ask "does a path here name a protected
# file?". They cannot see that ``grep -r . ~/.agentos``, ``cp -r ~/.agentos
# dst`` or ``tar -C ~ -cf a.tar .agentos`` read every protected file *under* a
# directory that is itself unprotected: ~/.agentos is the parent of the vault,
# ~ is the parent of ~/.ssh. For a recursive read/copy/archive, the ancestor
# is as sensitive as the target it descends into (WAL-01). A non-recursive
# ``cat ~/.agentos`` is still fine -- a directory is not a secret, only its
# protected contents are, and those are reached only by recursing.

#: Tools that walk a directory tree whatever their flags.
_ALWAYS_RECURSIVE_COMMANDS: frozenset[str] = frozenset(
    {
        "tar", "bsdtar", "gtar", "rsync", "tree", "find", "fd", "fdfind", "rg", "ag", "ack",
        "jar", "cpio", "7z", "7za",
    }
)  # fmt: skip
#: Tools where a bare ``-r`` means "recurse" (``cp -r``, ``grep -r``). ``ls``
#: and ``sort`` are absent: there ``-r`` is reverse order and only ``-R`` walks.
_LOWER_R_RECURSIVE_COMMANDS: frozenset[str] = frozenset(
    {"cp", "grep", "egrep", "fgrep", "du", "chmod", "chown", "chgrp", "rsync", "scp", "zip", "rm"}
)  # fmt: skip
#: Tools that take a whole directory with them without a flag. Only what they
#: move counts: the last operand is where it goes (``mv notes.txt ~``).
_MOVE_COMMANDS: frozenset[str] = frozenset({"mv"})
_RECURSION_FLAG_WORDS: frozenset[str] = frozenset({"--recursive", "--archive"})
#: Searchers whose first operand is what to look for: with nothing after it
#: (``rg TODO``, ``grep -r TODO``) they search the directory they run in.
_PATTERN_FIRST_COMMANDS: frozenset[str] = frozenset({"rg", "ag", "ack", "grep", "egrep", "fgrep"})
#: Options whose value is the directory the program works in, so a relative
#: operand is relative to it (``tar -C DIR``), and the programs that have them
#: (``rg -C 3`` is lines of context, ``rsync -C`` a flag).
_DIRECTORY_OPTIONS: frozenset[str] = frozenset({"-C", "--directory"})
_DIRECTORY_OPTION_COMMANDS: frozenset[str] = frozenset({"tar", "bsdtar", "gtar", "jar"})
#: ``mv -t DIR a b`` / ``cp --target-directory=DIR a b``: the destination is the
#: option's value and every operand is a source.
_TARGET_OPTIONS: frozenset[str] = frozenset({"-t", "--target-directory"})
_TARGET_OPTION_COMMANDS: frozenset[str] = frozenset({"mv", "cp"})


def _options(text: str) -> frozenset[str]:
    return frozenset(text.split())


_SHELL_WRAPPER: dict[str, Any] = {
    "script": _options("-c"),
    "values": _options("-o -O --rcfile --init-file"),
    "flags": _options(
        "-a -b -e -f -h -i -k -l -m -n -p -r -s -t -u -v -x -B -C -E -H -P -T "
        "--login --norc --noprofile --posix --restricted --verbose"
    ),
}

#: Programs that run the rest of their line as a command, and how to find
#: where that command starts: ``values`` are the options that take the next
#: word (``sudo -u root``), ``flags`` the ones that do not, ``lookup`` the ones
#: that make the program look a command up instead of running it (``command
#: -v rg``), ``chdir`` the ones naming the directory the command runs in,
#: ``split`` the ones whose value is a command line (``env -S``),
#: ``positionals`` the leading words the program keeps (``timeout``'s
#: duration), ``script`` the options that make the next word a shell script
#: (``bash -c``), ``shell`` that the rest is run by a shell (``watch``). An
#: option that is in neither list is read both ways
#: (``code_exec_guard.unwrap_command``).
_COMMAND_WRAPPERS: dict[str, dict[str, Any]] = {
    "sudo": {
        "values": _options(
            "-u -g -h -p -C -D -R -T -U -r -t --user --group --host --prompt --close-from "
            "--chdir --chroot --command-timeout --other-user --role --type"
        ),
        "flags": _options(
            "-A -B -b -E -H -i -K -k -n -N -P -S -s --askpass --bell --background "
            "--preserve-env --set-home --login --non-interactive --no-update "
            "--preserve-groups --stdin --shell --reset-timestamp --remove-timestamp"
        ),
        "lookup": _options("-l --list -v --validate -V --version --help"),
        "chdir": _options("-D --chdir"),
    },
    "doas": {"values": _options("-u -C"), "flags": _options("-n -s -L")},
    "env": {
        "values": _options("-u --unset -C --chdir -S --split-string -P"),
        "flags": _options("-i -0 -v --ignore-environment --null --debug"),
        "chdir": _options("-C --chdir"),
        "split": _options("-S --split-string"),
    },
    "nice": {"values": _options("-n --adjustment")},
    "ionice": {
        "values": _options("-c -n -p -P -u --class --classdata --pid --pgid --uid"),
        "flags": _options("-t --ignore"),
    },
    "nohup": {},
    "time": {
        "values": _options("-o -f --output --format"),
        "flags": _options("-p -a -v -l -h --portability --append --verbose"),
    },
    "command": {"lookup": _options("-v -V"), "flags": _options("-p")},
    "exec": {"values": _options("-a"), "flags": _options("-c -l")},
    "stdbuf": {"values": _options("-i -o -e --input --output --error")},
    "timeout": {
        "values": _options("-k -s --kill-after --signal"),
        "flags": _options("-v -f -p --verbose --foreground --preserve-status"),
        "positionals": 1,
    },
    "xargs": {
        "values": _options(
            "-n -I -P -L -s -d -E -a -J -R -S --max-args --max-procs --max-chars "
            "--delimiter --arg-file --process-slot-var"
        ),
        "flags": _options(
            "-0 -r -t -p -x -o -i -e -l -X --null --no-run-if-empty --verbose --interactive "
            "--exit --open-tty --replace --max-lines --eof --show-limits"
        ),
    },
    "setsid": {"flags": _options("-c -f -w --ctty --fork --wait")},
    "watch": {
        "values": _options("-n --interval -q --equexit"),
        "flags": _options(
            "-b -c -d -e -g -p -t -w -x --beep --color --differences --errexit --chgexit "
            "--precise --no-title --no-wrap --exec"
        ),
        "shell": True,
    },
    "caffeinate": {"values": _options("-t -w"), "flags": _options("-d -i -m -s -u")},
    "chronic": {"flags": _options("-v -e")},
    "unbuffer": {"flags": _options("-p")},
    "sh": _SHELL_WRAPPER,
    "bash": _SHELL_WRAPPER,
    "zsh": _SHELL_WRAPPER,
    "dash": _SHELL_WRAPPER,
    "ksh": _SHELL_WRAPPER,
}

#: Everything a command line is read with, in one place: the shell scan below
#: and the run-time guard of ``execute_code`` (``code_exec_guard``), which is
#: handed :func:`command_tables_spec`, read the same tables with the same
#: functions.
_COMMAND_TABLES: dict[str, Any] = {
    "wrappers": _COMMAND_WRAPPERS,
    "always_recursive": _ALWAYS_RECURSIVE_COMMANDS,
    "lower_r_recursive": _LOWER_R_RECURSIVE_COMMANDS,
    "move": _MOVE_COMMANDS,
    "recursion_flags": _RECURSION_FLAG_WORDS,
    "pattern_first": _PATTERN_FIRST_COMMANDS,
    "directory_options": _DIRECTORY_OPTIONS,
    "directory_programs": _DIRECTORY_OPTION_COMMANDS,
    "target_options": _TARGET_OPTIONS,
    "target_programs": _TARGET_OPTION_COMMANDS,
    "change_directory": _CD_COMMANDS,
}


def _plain_data(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_data(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    return value


def command_tables_spec() -> dict[str, Any]:
    """:data:`_COMMAND_TABLES` as JSON data, for ``floor_runtime_spec``."""
    spec: dict[str, Any] = _plain_data(_COMMAND_TABLES)
    return spec


@dataclass(frozen=True, slots=True)
class ProtectedPlaces:
    """The list as it is in a workspace, for a check that asks about many paths.

    :func:`sensitive_path_marker` follows every entry of the list anew for each
    path. This follows them once. All of it is spelled as :func:`_place` does.
    """

    #: Each with a ``/`` at its end, so that one comparison asks for all of them.
    _places: tuple[str, ...]
    #: Folder and name of the config files, whose copies are protected as well.
    _configs: tuple[tuple[str, str], ...]
    #: The ends of a path that are protected wherever it is.
    _ends: tuple[str, ...]
    #: Whether that holds for more than AgentOS's own files (:func:`floor_only`).
    _secrets: bool
    #: Every folder that has one of the places in it, spelled like them.
    _around: frozenset[str] = frozenset()

    @classmethod
    def of(cls, roots: tuple[Path, ...], *, workspace: Path | None) -> ProtectedPlaces:
        """What is protected in the folders *roots*, or all of one that is itself."""
        if _DISABLED:
            return cls((), (), (), False)

        def spelled(entries: Iterable[str]) -> set[str]:
            every = (path for entry in entries for path in _comparison_path_candidates(entry))
            return {_place(path) for path in every if os.path.isabs(path)}

        listed = {f"{place}/" for place in spelled(_all_sensitive_prefixes())}
        found: set[str] = set()
        for root in roots:
            start = _start(root)
            found.update(place for place in listed if place.startswith(start) and place != start)
            if sensitive_path_marker(str(root), workspace=workspace) is not None:
                found.add(start)
        configs = (path.rpartition("/") for path in spelled(_protected_config_files()))
        return cls(
            tuple(sorted(found)),
            tuple((folder, name) for folder, _, name in configs),
            tuple(map(_place, _active_suffixes())),
            not _floor_only.get(),
            frozenset(at[: n + 1] for at in found for n, c in enumerate(at[:-1]) if c == "/"),
        )

    def _held(self, place: str) -> int:
        """How much of *place*, from its start, names what is protected. 0 if nothing is."""
        bare = place.strip()  # as is_sensitive_path has it
        if f"{bare}/".startswith(self._places):
            return min(len(at) - 1 for at in self._places if f"{bare}/".startswith(at))
        folder, _, name = bare.rpartition("/")
        if (
            bare.endswith(self._ends)
            or any(folder == at and _is_config_copy_name(name, of) for at, of in self._configs)
            or (self._secrets and _is_dotenv_secret_name(name.lower()))
            or (self._secrets and "/root/.ssh/" in f"{bare}/")
        ):
            return len(place)
        return 0

    def hold(self, path: Path) -> bool:
        """Whether *path*, with its links followed, is one, is in one or has a listed name."""
        return self._held(_place(path)) > 0

    def contain(self, folder: Path) -> bool:
        """Whether *folder* is one or is in one, whatever its name is."""
        return _start(folder).startswith(self._places)

    def within(self, folder: Path) -> bool:
        """Whether one of them is in *folder*."""
        return _start(folder) in self._around

    def around(self, path: Path) -> set[Path]:
        """The folders *path* is in that have one of them in them."""
        return {Path(folder) for folder in self._around if _place(path).startswith(folder)}

    def among(self, names: Iterable[str], trees: Iterable[Path]) -> set[str]:
        """What of the paths *names* is protected as seen from one of the folders *trees*.

        Spelled as they are. For what is in a protected folder that folder is given.
        """
        starts = [_start(tree) for tree in trees]
        found: set[str] = set()
        for name in names:
            for start in starts:
                place = start + _place(name)
                if held := self._held(place):
                    part = name[: max(0, held - len(start))]
                    found.add(part if start + _place(part) == place[:held] else name)
        return found


def _place(path: str | Path) -> str:
    # For both sides of a comparison. Every letter is folded where the host ignores
    # case, not only ASCII as git does it.
    text = str(path).replace("\\", "/")
    return text.casefold() if os.name == "nt" or _CASE_INSENSITIVE_HOST else text


def _start(folder: Path) -> str:
    return _place(folder).rstrip("/") + "/"


def _recursive_protected_targets() -> list[tuple[str, str]]:
    """``(absolute_dir, marker)`` for each credential location worth guarding.

    The system prefixes (``/etc``, ``/usr/lib/systemd``) are left out: they are
    write/delete protections, and a recursive *read* of ``/usr`` is ordinary
    work, not an exfiltration. Only existing locations count -- a recursion
    cannot read what is not there -- which also keeps ``tree ~`` fast.
    """

    def compute() -> list[tuple[str, str]]:
        entries = (*_home_prefixes(), *runtime_sensitive_prefixes())
        targets: list[tuple[str, str]] = []
        for entry in entries:
            for candidate in _comparison_path_candidates(entry):
                if _is_rooted_path_text(candidate) and os.path.lexists(candidate):
                    targets.append((candidate.rstrip("/"), entry))
        # A config file's backup and staging copies (WAL-17) are the file as far
        # as the floor is concerned, and they outlive it: a backup left beside a
        # deleted config.toml still makes its directory's ancestors sensitive.
        for entry in _protected_config_files():
            for candidate in _comparison_path_candidates(entry):
                if not _is_rooted_path_text(candidate):
                    continue
                directory, _, name = candidate.rpartition("/")
                try:
                    leaves = os.listdir(directory or "/")
                except OSError:
                    continue
                for leaf in leaves:
                    folded = leaf.casefold() if os.name == "nt" else leaf
                    if _is_config_copy_name(folded, name):
                        targets.append((f"{directory}/{folded}", entry))
        return targets

    return _memo(("recursive_targets", _floor_only.get()), compute)


def _ancestor_marker(absolute: str | None, targets: list[tuple[str, str]]) -> str | None:
    """Marker when *absolute* is a strict ancestor of a protected directory."""
    if not absolute:
        return None
    normalized = absolute.rstrip("/")
    fold = os.name == "nt" or _CASE_INSENSITIVE_HOST
    if fold:
        normalized = normalized.casefold()
    for target, marker in targets:
        comparison = target.casefold() if fold else target
        if comparison.startswith(normalized + "/"):
            return marker
    return None


def _recursive_ancestor_marker(
    text: str,
    *,
    workspace: str | Path | None,
    cwd: str | Path | None,
) -> str | None:
    if _DISABLED or not text:
        return None
    targets = _recursive_protected_targets()
    if not targets:
        return None
    start = (
        _expanduser(cwd)
        if cwd is not None
        else (_expanduser(workspace) if workspace is not None else None)
    )
    return _recursive_ancestor_scan(text, start, targets, 0)


#: How deep ``bash -c "bash -c '…'"`` is followed.
_MAX_SCRIPT_DEPTH = 4


def _recursive_ancestor_scan(
    text: str,
    start: Path | None,
    targets: list[tuple[str, str]],
    depth: int,
) -> str | None:
    from agentos.tools.builtin.code_exec_guard import program_name, unwrap_command

    # One pass over the whole line, so a ``cd`` or an assignment in one command
    # still shapes the next (``cd ~/.agentos && grep -r . .``; ``D=~/.agentos;
    # cp -r $D x``). ``shlex`` keeps the operators (``&&``, ``;``, ``|``) as
    # their own tokens, which is where one command ends and the next begins.
    base = start
    assigned: dict[str, str] = {}
    command: list[str] = []

    def flush() -> str | None:
        nonlocal base
        if not command:
            return None
        name = program_name(command[0])
        if name in _CD_COMMANDS:
            if len(command) > 1 and command[1] not in _SHELL_OPERATORS:
                absolute = _absolute_text(command[1], base)
                if absolute is not None:
                    base = Path(absolute)
            return None
        # ``sudo -u root rm -rf ~/.agentos``: the command is what the wrapper
        # runs. An option the tables do not know yields both readings.
        for words, directories, script in unwrap_command(command, _COMMAND_WRAPPERS):
            inner_base = base
            for directory in directories:  # ``env -C DIR``, ``sudo -D DIR``
                absolute = _absolute_text(directory, inner_base)
                if absolute is not None:
                    inner_base = Path(absolute)
            if script is not None:
                # ``bash -c '…'``, ``watch '…'``: a command line of its own.
                marker = (
                    _recursive_ancestor_scan(script, inner_base, targets, depth + 1)
                    if depth < _MAX_SCRIPT_DEPTH
                    else None
                )
            elif program_name(words[0]) in _CD_COMMANDS:
                continue
            else:
                marker = _recursive_marker_for_command(
                    program_name(words[0]), words[1:], inner_base, targets
                )
            if marker is not None:
                return marker
        return None

    for word in _shell_words(text):
        if word in _SHELL_OPERATORS:
            marker = flush()
            if marker is not None:
                return marker
            command = []
            continue
        if not command:
            match = _ASSIGNMENT_RE.match(word)
            if match is not None:  # leading ``NAME=value`` sets a variable
                assigned[match.group(1)] = _expand_assignments(match.group(2), assigned)
                continue
        command.append(_expand_assignments(word, assigned))
    return flush()


def recursive_read_ancestor_marker(path: str) -> str | None:
    """A protected-dir marker when a recursive read of *path* would reach one.

    For the ``execute_code`` scanner: ``shutil.copytree('~/.agentos', …)`` or
    ``os.walk(Path.home())`` reads every protected file below a directory that
    is not itself protected (WAL-01). A plain ``open('~/.agentos')`` does not,
    so the caller gates this on the code actually doing a recursive read.
    """
    if _DISABLED or not path:
        return None
    with _memoized_scan():
        targets = _recursive_protected_targets()
        if not targets:
            return None
        for candidate in _comparison_path_candidates(path):
            marker = _ancestor_marker(candidate, targets)
            if marker is not None:
                return marker
        return None


def _recursive_marker_for_command(
    name: str,
    arguments: list[str],
    base: Path | None,
    targets: list[tuple[str, str]],
) -> str | None:
    from agentos.tools.builtin.code_exec_guard import command_operands

    recursive, operands, directories = command_operands(name, arguments, _COMMAND_TABLES)
    if not recursive:
        return None
    bases: list[Path | None] = [base]
    for directory in directories:
        option_dir = _absolute_text(directory, base)
        if option_dir is not None:
            bases.append(Path(option_dir))
    for operand in operands:
        anchors: list[Path | None] = (
            [None] if operand.startswith("~") or _is_rooted_word(operand) else list(bases)
        )
        for anchor in anchors:
            marker = _ancestor_marker(_absolute_text(operand, anchor), targets)
            if marker is not None:
                return marker
    return None


def sensitive_target_in_command(
    command: str,
    *,
    workspace: str | Path | None = None,
    cwd: str | Path | None = None,
) -> str | None:
    """Return the first sensitive marker for any destructive target, or None.

    Multi-target commands (``rm /tmp/ok /etc/bad``) are each checked — the
    presence of a single sensitive path is enough to block the whole command.
    The filesystem root is sensitive here and only here: deleting ``/`` wipes
    the host, while reading or listing it is ordinary work.

    Honors :data:`_DISABLED` (env var ``AGENTOS_SENSITIVE_PATHS_DISABLED``).
    """
    if _DISABLED:
        return None
    from agentos.sandbox.intent_cache import _extract_intents

    # Two different notions: ``cwd`` is what a relative target resolves
    # against (the directory the command executes in), ``workspace`` is what
    # "inside the workspace" is measured against. Collapsing them made ``rm
    # -rf config`` in ``~/.aws`` look like ``<workspace>/config``.
    base_dir = _resolve_command_cwd(cwd, workspace)
    # With no configured workspace, the execution directory is the only
    # boundary there is -- the ``/root`` container exception hangs off it.
    effective_workspace = workspace if workspace is not None else base_dir

    with _memoized_scan():
        for _kind, target in _extract_intents(command, base_dir=base_dir):
            if _is_root_target(target):
                return _ROOT_TARGET_MARKER
            marker = sensitive_path_marker(target, workspace=effective_workspace)
            if marker is not None:
                return marker
    return None


def _resolve_command_cwd(cwd: str | Path | None, workspace: str | Path | None) -> Path:
    """Directory a command's relative targets resolve against.

    Mirrors ``shell._effective_workdir``: an absolute ``cwd`` is taken as
    given, a relative one is anchored to the workspace, and with neither the
    workspace itself (or, failing that, the process cwd) is the anchor.
    """
    if cwd is not None:
        raw = _expanduser(cwd)
        if raw.is_absolute() or workspace is None:
            return raw
        return _expanduser(workspace) / raw
    if workspace is not None:
        return _expanduser(workspace)
    return Path.cwd()


def build_block_envelope(
    command: str,
    sensitive_marker: str,
    *,
    tool_name: str = "",
) -> dict[str, object]:
    """Shape of a hard-block result returned to the caller / model.

    The model-facing ``message`` is intentionally terse and tells the agent
    not to retry — ``retryable=False`` should be enough for a well-behaved
    model to stop paraphrasing the same dangerous intent.
    """
    return {
        "status": "blocked",
        "reason": "sensitive_path",
        "tool": tool_name or None,
        "command": command,
        "sensitive_path": sensitive_marker,
        "message": (
            f"Refusing to operate on sensitive host path: {sensitive_marker}. "
            "This is refused whatever the answer to a prompt would be. A secret "
            "file of your own opens in a turn you started yourself (Auto asks "
            "first); AgentOS's own vault, keys and config are refused in every "
            "permission mode."
        ),
        "retryable": False,
    }
