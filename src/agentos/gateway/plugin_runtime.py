"""Load the plugins the operator enabled and let each one register tools, routes and methods.

Discovery (``plugin_discovery``) never imports a plugin. This module does, for
the names in ``[plugins] enabled`` only, once at boot and after the core tools:
importing a plugin runs its code in this process with the gateway's authority.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable
from importlib import metadata
from typing import Any
from weakref import WeakKeyDictionary

import structlog

from agentos.channels.types import ManagedChannel
from agentos.gateway.plugin_discovery import PLUGIN_NAME, discover_plugins
from agentos.tools.plugin_tools import GatewayHandler, PluginError, PluginRegistrar, PluginTools
from agentos.tools.registry import ToolRegistry

log = structlog.get_logger(__name__)

_NOT_LOADABLE = {
    "missing": "plugin is not installed",
    "invalid": "manifest is invalid",
    "duplicate": "name is duplicated",
}

# Activation results for each enabled plugin, keyed by name.
_results: dict[str, dict[str, Any]] = {}

# Scope handlers to the service that loaded them, even when a standalone
# tool registry is built in the same process as a gateway.
_methods: WeakKeyDictionary[ToolRegistry, dict[str, GatewayHandler]] = WeakKeyDictionary()
_routes: WeakKeyDictionary[ToolRegistry, dict[str, GatewayHandler]] = WeakKeyDictionary()


_channels: WeakKeyDictionary[ToolRegistry, dict[str, ManagedChannel]] = WeakKeyDictionary()


def plugin_channels(registry: ToolRegistry | None) -> dict[str, ManagedChannel]:
    return dict(_channels.get(registry, {})) if isinstance(registry, ToolRegistry) else {}


def http_route(registry: ToolRegistry | None, path: str) -> GatewayHandler | None:
    return _routes.get(registry, {}).get(path) if registry is not None else None


def gateway_method(registry: ToolRegistry | None, name: str) -> GatewayHandler | None:
    return _methods.get(registry, {}).get(name) if registry is not None else None


def _load(entry: metadata.EntryPoint, tools: PluginTools) -> str | None:
    """Import *entry* and call it with a registrar; the error to report, if any."""
    try:
        register = entry.load()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - third-party import.
        log.warning("plugins.import_failed", plugin=entry.name, error=str(exc))
        return f"import failed ({type(exc).__name__[:64]})"
    try:
        outcome = register(PluginRegistrar(tools))
        if inspect.iscoroutine(outcome):
            outcome.close()
            raise PluginError("the entry point must be a plain function, not a coroutine")
    except PluginError as exc:
        return str(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - third-party code.
        log.warning("plugins.registration_failed", plugin=entry.name, error=str(exc))
        return f"registration failed ({type(exc).__name__[:64]})"
    finally:
        tools.close()
    return tools.error


def activate_plugins(
    enabled: Iterable[str], registry: ToolRegistry, *, reserved_channels: Iterable[str] = ()
) -> None:
    """Load each plugin in *enabled* into *registry*; all or nothing per plugin.

    A plugin that is not installed, has a bad or duplicated manifest, raises,
    or asks for a name that is taken registers nothing and is reported by
    :func:`plugin_rows`. Nothing is imported when *enabled* is empty.
    """
    _results.clear()
    _methods[registry] = {}
    _routes[registry] = {}
    _channels[registry] = {}
    registry.plugin_hooks.clear()
    reserved = set(reserved_channels)
    names = [name for name in dict.fromkeys(enabled) if PLUGIN_NAME.fullmatch(name)]
    if not names:
        return
    status = {row["name"]: row["status"] for row in discover_plugins()}
    entries = {entry.name: entry for entry in metadata.entry_points(group="agentos.plugins")}
    for name in names:
        tools = PluginTools(name, registry)
        error = _NOT_LOADABLE.get(status.get(name, "missing"))
        if error is None:
            error = _load(entries[name], tools)
            if error is None and reserved.intersection(tools.channels):
                error = "channel name reserved by gateway configuration"
        if error is None:
            _results[name] = {"loaded": True, "tools": tools.names}
            if tools.before is not None:
                registry.plugin_hooks[name] = tools.before
                _results[name]["hooks"] = ["before_tool_call"]
            if tools.channels:
                _channels[registry].update(tools.channels)
                _results[name]["channels"] = sorted(tools.channels)
            if tools.routes:
                _routes[registry].update(tools.routes)
                _results[name]["routes"] = sorted(tools.routes)
            if tools.methods:
                _methods[registry].update(tools.methods)
                _results[name]["methods"] = sorted(tools.methods)
            log.info(
                "plugins.loaded", plugin=name, tools=tools.names, methods=sorted(tools.methods)
            )
        else:
            tools.rollback()
            _results[name] = {"loaded": False, "tools": [], "error": error}
            log.warning("plugins.not_loaded", plugin=name, error=error)


def plugin_rows() -> list[dict[str, Any]]:
    """Installed plugins plus what this process did with the enabled ones."""
    rows: list[dict[str, Any]] = [dict(row) for row in discover_plugins()]
    known = {row["name"] for row in rows}
    rows += [{"name": name, "status": "missing"} for name in _results if name not in known]
    idle = {"loaded": False, "tools": []}
    return [
        {**row, "enabled": row["name"] in _results, **_results.get(row["name"], idle)}
        for row in sorted(rows, key=lambda row: row["name"])
    ]


def reset() -> None:
    """Forget what was loaded (tests)."""
    _methods.clear()
    _routes.clear()
    for registry in list(_channels):
        registry.plugin_hooks.clear()
    _channels.clear()
    _results.clear()
