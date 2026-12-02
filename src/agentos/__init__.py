"""AgentOS — multi-channel LLM gateway and agent runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    __version__: str


def _resolve_installed_version() -> str:
    # importlib.metadata scans every installed distribution, so it is only
    # loaded when something asks for the version, not on every
    # ``import agentos``.
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as _resolve_version

    # The distribution is published as "use-agent-os" (PyPI); "agentos" covers
    # environments installed before the rename.
    for dist_name in ("use-agent-os", "agentos"):
        try:
            return _resolve_version(dist_name)
        except PackageNotFoundError:
            continue
    # Editable/source checkouts without installed distribution metadata fall
    # back to a sentinel rather than a hardcoded semver that silently goes
    # stale (the bug this module exists to prevent).
    return "0.0.0+unknown"  # pragma: no cover - source tree without dist metadata


def __getattr__(name: str) -> str:
    if name == "__version__":
        value = _resolve_installed_version()
        globals()["__version__"] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["__version__"]
