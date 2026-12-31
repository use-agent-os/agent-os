"""Config persistence: load/validate/atomic write with backup + 0600 mode."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import tempfile
import time
from collections.abc import Iterator, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w
from pydantic import BaseModel

try:
    import tomllib  # py311+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[import-not-found, no-redef]

from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_migration import (
    backup_and_write_migrated_config,
    make_config_backup,
    migrate_config_payload,
)
from agentos.paths import default_agentos_home

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersistResult:
    path: Path
    backup_path: Path | None
    restart_required: bool
    warnings: list[str] = field(default_factory=list)
    #: Operator-only roots the file now holds that are not approved
    #: (``gateway.config_approval``); empty for an ordinary write.
    held: tuple[str, ...] = ()


def resolve_config_path(path: str | Path | None = None) -> tuple[Path, str]:
    """Return (resolved_path, source) using gateway-equivalent precedence.

    source is one of: "explicit", "env", "cwd", "home".
    Mirrors GatewayConfig.load (see gateway/config.py) so the CLI never
    silently writes to a different file than the gateway will read.
    """
    if path is not None:
        return Path(path).expanduser(), "explicit"
    explicit = os.environ.get("AGENTOS_GATEWAY_CONFIG_PATH")
    if explicit:
        return Path(explicit).expanduser(), "env"
    cwd_candidate = Path.cwd() / "agentos.toml"
    if cwd_candidate.is_file():
        return cwd_candidate, "cwd"
    return default_agentos_home() / "config.toml", "home"


def default_config_path() -> Path:
    return resolve_config_path(None)[0]


def _resolve_path(path: str | Path | None) -> Path:
    return resolve_config_path(path)[0]


def load_config(path: str | Path | None = None) -> GatewayConfig:
    target = _resolve_path(path)
    if not target.exists():
        cfg = GatewayConfig()
        cfg.mark_env_sourced_auth_secrets({})
        if cfg.llm.api_key:
            cfg.mark_runtime_secret("llm.api_key")
        cfg.config_path = str(target)
        return cfg
    with target.open("rb") as fh:
        data = tomllib.load(fh)
    migration = migrate_config_payload(data)
    cfg = GatewayConfig.model_validate(migration.payload)
    # Same provenance rule as GatewayConfig.load: an auth token or password
    # that came from the environment must not be written back to the file.
    cfg.mark_env_sourced_auth_secrets(migration.payload)
    if migration.changed:
        backup_and_write_migrated_config(target, migration.payload, migration)
    llm_payload = data.get("llm") if isinstance(data, dict) else None
    if (
        (not isinstance(llm_payload, dict) or "api_key" not in llm_payload)
        and cfg.llm.api_key
    ):
        cfg.mark_runtime_secret("llm.api_key")
    cfg.config_path = str(target)
    return cfg


class ConfigChangedError(RuntimeError):
    """The config file changed between a command reading it and writing it."""


def config_file_bytes(path: str | Path) -> bytes | None:
    """The config file's bytes, ``None`` when there is no file yet."""
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


class ConfigLockTimeoutError(ConfigChangedError):
    """Another writer held the config's write lock for longer than a writer waits."""


#: How long a writer waits for another writer's lock. A write takes well under
#: a second; a lock held this long is a stuck command, not a slow one.
CONFIG_LOCK_TIMEOUT_S = 30.0
_LOCK_POLL_S = 0.05
#: What a non-blocking lock attempt raises while another handle holds it:
#: ``EWOULDBLOCK``/``EAGAIN`` from ``flock``, ``EACCES``/``EDEADLK`` from
#: ``msvcrt.locking``.
_LOCK_BUSY = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK}


def _try_lock(fd: int) -> bool:
    """Take the exclusive lock on *fd* without waiting; ``False`` while another holds it."""
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows CI.
            import msvcrt

            # Byte 0, which needs no data there: Windows locks past the end of
            # a file, so nothing is written before the lock is held.
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined]
    except OSError as exc:
        if exc.errno in _LOCK_BUSY:
            return False
        raise
    return True


def _unlock(fd: int) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows CI.
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)  # type: ignore[attr-defined]


@contextlib.contextmanager
def config_write_lock(
    path: str | Path, *, timeout: float = CONFIG_LOCK_TIMEOUT_S
) -> Iterator[None]:
    """Hold an exclusive cross-process lock for a write to the config at *path*.

    The lock is a sibling ``<name>.lock`` file (mode ``0600``, like the config),
    never the config itself, which ``persist_config`` replaces. The lock is the
    operating system's on the open file, not the file being there: a command
    that crashed released it, and the file it left behind blocks no one. A
    writer waits up to *timeout* seconds, then raises
    :class:`ConfigLockTimeoutError`. Not reentrant: take it once per write.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    # O_CREAT without O_EXCL: two writers that both find no lock file open the
    # same one, and only then race for the lock on it.
    fd = os.open(lock_path, flags, 0o600)
    try:
        if os.name != "nt":
            # A lock file from before it was created 0600; another user's is
            # not ours to change, and the lock works the same.
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
        deadline = time.monotonic() + timeout
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise ConfigLockTimeoutError(
                    f"another agentos command has been writing {target} for over "
                    f"{timeout:g}s (it holds {lock_path}); nothing was saved. Run the "
                    "command again once it finishes."
                )
            time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def persist_config_unchanged_since(
    config: GatewayConfig,
    base: bytes | None,
    *,
    path: str | Path,
    restart_required: bool = False,
) -> PersistResult:
    """``persist_config``, unless the file is no longer *base* (what was read).

    Two commands that each read the config, change it and write it back would
    otherwise lose the first one's change. Under :func:`config_write_lock` the
    check and the write are one step for every writer that takes the lock; a
    writer that does not (a running gateway) is still caught when it wrote
    before the check.
    """
    with config_write_lock(path):
        if config_file_bytes(path) != base:
            raise ConfigChangedError(
                f"{path} changed while this command ran (another agentos command or the "
                "gateway wrote it); nothing was saved. Run the command again."
            )
        return persist_config(config, path=path, restart_required=restart_required)


def validate_config_payload(payload: dict[str, Any]) -> GatewayConfig:
    return GatewayConfig.model_validate(payload)


def _toml_safe(value: Any) -> Any:
    """Recursively coerce model-dump output into TOML-safe primitives."""
    if isinstance(value, dict):
        return {k: _toml_safe(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_toml_safe(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "model_dump"):
        return _toml_safe(value.model_dump(mode="python"))
    return str(value)


def _config_to_toml_dict(cfg: GatewayConfig) -> dict[str, Any]:
    raw = cfg.to_toml_dict() if hasattr(cfg, "to_toml_dict") else cfg.model_dump(
        mode="python", exclude_none=True
    )
    coerced = _toml_safe(raw)
    assert isinstance(coerced, dict)
    return coerced


#: Written by every save, default or not: ``version`` tells the migrations which
#: release saved the file, and the two paths depend on the environment.
_ALWAYS_WRITTEN = frozenset({"version", "state_dir", "workspace_dir"})


def _without_added_defaults(
    payload: dict[str, Any], before: dict[str, Any], config: GatewayConfig, chosen: set[str]
) -> dict[str, Any]:
    """*payload* without the keys a save would add only to spell out a default.

    A key the file (*before*) already has stays, also when it is set back to
    its default, and so does one in *chosen*. The rest is dropped only if the
    file still loads as the same config: a default can depend on another key
    or be overridden by the environment, and then the section is written in
    full.
    """
    slim = _drop_added_defaults(payload, before, config, _ALWAYS_WRITTEN | chosen)
    try:
        wanted = GatewayConfig(**payload).model_dump()
        loaded = GatewayConfig(**slim).model_dump()
        differs = [key for key, value in wanted.items() if loaded[key] != value]
        if not differs:
            return slim
        for key in differs:
            if key in payload:
                slim[key] = payload[key]
        return slim if GatewayConfig(**slim).model_dump() == wanted else payload
    except ValueError:
        return payload


def _drop_added_defaults(
    payload: dict[str, Any],
    before: dict[str, Any],
    model: BaseModel,
    keep: Set[str],
    prefix: str = "",
) -> dict[str, Any]:
    fields = type(model).model_fields
    kept: dict[str, Any] = {}
    for key, value in payload.items():
        path = f"{prefix}{key}"
        in_file = key in before
        child = getattr(model, key, None)
        if isinstance(value, dict) and isinstance(child, BaseModel):
            old = before.get(key)
            section = _drop_added_defaults(
                value, old if isinstance(old, dict) else {}, child, keep, f"{path}."
            )
            if section or in_file:
                kept[key] = section
        elif (
            in_file
            or path in keep
            or key not in fields
            or value != _toml_safe(fields[key].get_default(call_default_factory=True))
        ):
            kept[key] = value
    return kept


def persist_config(
    config: GatewayConfig,
    *,
    path: str | Path | None = None,
    backup: bool = True,
    restart_required: bool = False,
    chosen_paths: set[str] | None = None,
) -> PersistResult:
    """Write *config* to its file: validated, atomic, ``0600``, with a backup.

    With *chosen_paths*, the dotted paths the caller was asked to write, an
    existing file does not gain other keys that only repeat their default.
    Without it, and in a new file, every setting is written.
    """
    payload = _config_to_toml_dict(config)
    # Re-validate to catch any invariant breakage that survived model_dump.
    validated = GatewayConfig.model_validate(payload)

    target = _resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    from agentos.gateway.config_approval import read_file_payload, record_write

    try:
        before = read_file_payload(target)
    except (OSError, ValueError):
        # An unreadable file approves nothing this write did not set itself.
        before = {}
    else:
        if chosen_paths is not None and target.is_file():
            payload = _without_added_defaults(payload, before, validated, chosen_paths)

    backup_path: Path | None = None
    if backup and target.exists():
        backup_path = make_config_backup(target)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            tomli_w.dump(payload, fh)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    os.chmod(target, 0o600)

    # The operator-only settings this write changed become the approved ones
    # when this process may approve them (gateway.config_approval); the rest
    # stay held until ``agentos config reload``, a restart included.
    held = record_write(before, payload, target)

    log.debug(
        "onboarding.config_persisted path=%s backup=%s restart_required=%s",
        str(target),
        str(backup_path) if backup_path else None,
        restart_required,
    )

    warnings: list[str] = []
    if held:
        warnings.append(
            "Not applied until you approve them: "
            + ", ".join(held)
            + ". Run `agentos config reload` from your own terminal (a restart alone "
            "does not apply owner-only settings)."
        )
    return PersistResult(
        path=target,
        backup_path=backup_path,
        restart_required=restart_required,
        warnings=warnings,
        held=tuple(held),
    )
