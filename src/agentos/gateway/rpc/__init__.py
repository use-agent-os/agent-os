"""Gateway RPC package.

This package preserves the former flat RPC import surface verbatim: every existing

    from agentos.gateway.rpc import RpcContext, RpcDispatcher, get_dispatcher

still resolves, because the names are re-exported from
:mod:`agentos.gateway.rpc.registry`. The package additionally exposes
:class:`RpcRegistry` and :func:`get_registry` as the canonical names —
``RpcDispatcher``/``get_dispatcher`` are thin shims.

Sibling modules ``agentos.gateway.rpc_*`` live outside this package and
register their handlers when imported. The package-level
:func:`get_registry`/:func:`get_dispatcher` import every one of them (once),
then audit and lock the registry, so whoever asks for the dispatcher sees the
full surface. Importing the package does not import the handlers: a handler,
or a helper one imports (``idempotency``, ``session_read_access``, ...),
imported first would otherwise re-enter its own half-loaded module through
this ``__init__``. Handler modules register through
:mod:`agentos.gateway.rpc.registry` for the same reason: calling the
package's :func:`get_dispatcher` while being imported locks the registry
before their own handlers are in.
"""

from __future__ import annotations

import importlib

from agentos.gateway.rpc.registry import (
    AudienceDriftError,
    RpcContext,
    RpcDispatcher,
    RpcHandlerError,
    RpcHandlerFn,
    RpcMethodEntry,
    RpcRegistry,
    RpcUnavailableError,
    require_params_dict,
    validate_classification,
)
from agentos.gateway.rpc.registry import get_registry as _registry_singleton

__all__ = [
    "RpcContext",
    "AudienceDriftError",
    "RpcDispatcher",
    "RpcHandlerError",
    "RpcHandlerFn",
    "RpcMethodEntry",
    "RpcRegistry",
    "RpcUnavailableError",
    "get_dispatcher",
    "get_registry",
    "require_params_dict",
    "validate_classification",
]


#: Modules whose import registers RPC handlers against the singleton. The
#: list intentionally omits the deprecated product RPC methods listed in
#: ``REMOVED_PRODUCT_METHODS`` in tests/test_gateway/test_rpc_extended.py.
#: These methods MUST NOT register handlers at boot — the release surface is
#: contracted to reject them with METHOD_NOT_FOUND.
_HANDLER_MODULES: tuple[str, ...] = (
    "agentos.gateway.download_grants",
    "agentos.gateway.rpc_acp",
    "agentos.gateway.rpc_nodes",
    "agentos.gateway.rpc_activity",
    "agentos.gateway.rpc_plugins",
    "agentos.gateway.rpc_agents",
    "agentos.gateway.rpc_approvals",
    "agentos.gateway.rpc_browser",
    "agentos.gateway.rpc_channels",
    "agentos.gateway.rpc_chat",
    "agentos.gateway.rpc_chat_unlock",
    "agentos.gateway.rpc_checkpoints",
    "agentos.gateway.rpc_commands",
    "agentos.gateway.rpc_config",
    "agentos.gateway.rpc_cron",
    "agentos.gateway.rpc_devices",
    "agentos.gateway.rpc_diagnostics",
    "agentos.gateway.rpc_doctor",
    "agentos.gateway.rpc_env",
    "agentos.gateway.rpc_flows",
    "agentos.gateway.rpc_gateway",
    "agentos.gateway.rpc_goals",
    "agentos.gateway.rpc_learning",
    "agentos.gateway.rpc_logs",
    "agentos.gateway.rpc_mcp",
    "agentos.gateway.rpc_memory",
    "agentos.gateway.rpc_models",
    "agentos.gateway.rpc_onboarding",
    "agentos.gateway.rpc_operator",
    "agentos.gateway.rpc_permissions",
    "agentos.gateway.rpc_push",
    "agentos.gateway.rpc_router",
    "agentos.gateway.rpc_secrets",
    "agentos.gateway.rpc_session_children",
    "agentos.gateway.rpc_sessions",
    "agentos.gateway.rpc_setup",
    "agentos.gateway.rpc_setup_channels",
    "agentos.gateway.rpc_skills",
    "agentos.gateway.rpc_system",
    "agentos.gateway.rpc_tasks",
    "agentos.gateway.rpc_tools",
    "agentos.gateway.rpc_trading",
    "agentos.gateway.rpc_updates",
    "agentos.gateway.rpc_usage",
    "agentos.gateway.rpc_work",
    "agentos.gateway.rpc_work_change",
    "agentos.gateway.rpc_workspace",
)

_handlers_loaded = False
_loading: str | None = None
_load_error: Exception | None = None


def _load_handlers() -> None:
    """Import every RPC handler module, then audit and lock the registry.

    Idempotent. Fails fast if any registered handler crosses a
    connection-surface boundary, if a module imported during the load asks
    for the dispatcher (it would lock the registry half-filled), or if a
    handler module fails to import: that error is raised again on every later
    call, so a caller that caught it cannot go on to serve a partial registry.
    """
    global _handlers_loaded, _loading, _load_error
    if _handlers_loaded:
        return
    if _load_error is not None:
        raise RuntimeError("RPC handlers failed to load earlier") from _load_error
    if _loading is not None:
        raise RuntimeError(
            f"get_dispatcher() called while RPC handlers are loading: {_loading}"
            " (handler modules register through agentos.gateway.rpc.registry)"
        )
    try:
        for module_name in _HANDLER_MODULES:
            _loading = module_name
            importlib.import_module(module_name)
        _loading = "registry audit"
        validate_classification()
    except Exception as exc:
        _load_error = exc
        raise
    finally:
        _loading = None
    _handlers_loaded = True


def get_registry() -> RpcRegistry:
    """Return the process-wide registry with every handler module registered."""
    _load_handlers()
    return _registry_singleton()


def get_dispatcher() -> RpcRegistry:
    """Backwards-compatible alias for :func:`get_registry`."""
    return get_registry()
