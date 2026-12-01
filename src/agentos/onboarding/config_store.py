"""Config persistence: load/validate/atomic write with backup + 0600 mode."""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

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


@contextlib.contextmanager
def config_write_lock(path: str | Path) -> Iterator[None]:
    """Hold an exclusive cross-process lock for a write to the config at *path*.

    The lock is a sibling ``<name>.lock`` file, never the config itself, which
    ``persist_config`` replaces. Not reentrant: take it once per write.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_name(target.name + ".lock").open("a+b") as lock_file:
        if os.name == "nt":  # pragma: no cover - exercised on Windows CI.
            import msvcrt

            if lock_file.seek(0, os.SEEK_END) == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)  # type: ignore[attr-defined]
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]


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


def persist_config(
    config: GatewayConfig,
    *,
    path: str | Path | None = None,
    backup: bool = True,
    restart_required: bool = False,
) -> PersistResult:
    payload = _config_to_toml_dict(config)
    # Re-validate to catch any invariant breakage that survived model_dump.
    GatewayConfig.model_validate(payload)

    target = _resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    from agentos.gateway.config_approval import read_file_payload, record_write

    try:
        before = read_file_payload(target)
    except (OSError, ValueError):
        # An unreadable file approves nothing this write did not set itself.
        before = {}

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
