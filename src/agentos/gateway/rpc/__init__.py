"""Gateway RPC package.

This package preserves the former flat RPC import surface verbatim: every existing

    from agentos.gateway.rpc import RpcContext, RpcDispatcher, get_dispatcher

still resolves, because the names are re-exported from
:mod:`agentos.gateway.rpc.registry`. The package additionally exposes
:class:`RpcRegistry` and :func:`get_registry` as the canonical names —
``RpcDispatcher``/``get_dispatcher`` are thin shims.

Sibling modules ``agentos.gateway.rpc_*`` live outside this package and
register their handlers when imported. The package-level
:func:`get_registry`/:func:`get_dispatcher` import every one of them (once)
and then audit and lock the registry, so whoever asks for the dispatcher
sees the full surface. Importing the package itself stays cheap and does not
import the handlers: they import this package, and helpers they share
(``idempotency``, ``channel_dispatch``, ...) do too, so loading them from the
package ``__init__`` made every one of those modules a circular-import hazard
whenever it was imported before the package. Handler modules register through
:mod:`agentos.gateway.rpc.registry` directly for the same reason.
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
    "load_handlers",
]


#: Modules whose import registers RPC handlers against the singleton. The
#: list intentionally omits the deprecated product RPC methods listed in
#: ``REMOVED_PRODUCT_METHODS`` in tests/test_gateway/test_rpc_extended.py.
#: These methods MUST NOT register handlers at boot — the release surface is
#: contracted to reject them with METHOD_NOT_FOUND.
_HANDLER_MODULES: tuple[str, ...] = (
    "agentos.gateway.download_grants",
    "agentos.gateway.rpc_acp",
    "agentos.gateway.rpc_agents",
    "agentos.gateway.rpc_approvals",
    "agentos.gateway.rpc_browser",
    "agentos.gateway.rpc_channels",
    "agentos.gateway.rpc_chat",
    "agentos.gateway.rpc_checkpoints",
    "agentos.gateway.rpc_commands",
    "agentos.gateway.rpc_config",
    "agentos.gateway.rpc_cron",
    "agentos.gateway.rpc_diagnostics",
    "agentos.gateway.rpc_doctor",
    "agentos.gateway.rpc_env",
    "agentos.gateway.rpc_flows",
    "agentos.gateway.rpc_gateway",
    "agentos.gateway.rpc_goals",
    "agentos.gateway.rpc_logs",
    "agentos.gateway.rpc_mcp",
    "agentos.gateway.rpc_memory",
    "agentos.gateway.rpc_models",
    "agentos.gateway.rpc_onboarding",
    "agentos.gateway.rpc_operator",
    "agentos.gateway.rpc_permissions",
    "agentos.gateway.rpc_plan",
    "agentos.gateway.rpc_projects",
    "agentos.gateway.rpc_push",
    "agentos.gateway.rpc_router",
    "agentos.gateway.rpc_secrets",
    "agentos.gateway.rpc_session_children",
    "agentos.gateway.rpc_sessions",
    "agentos.gateway.rpc_setup",
    "agentos.gateway.rpc_setup_channels",
    "agentos.gateway.rpc_skills",
    "agentos.gateway.rpc_system",
    "agentos.gateway.rpc_tools",
    "agentos.gateway.rpc_trading",
    "agentos.gateway.rpc_updates",
    "agentos.gateway.rpc_usage",
    "agentos.gateway.rpc_workspace",
)

_handlers_loaded = False


def load_handlers() -> None:
    """Import every RPC handler module, then audit and lock the registry.

    Idempotent. Fails fast if any registered handler crosses a
    connection-surface boundary.
    """
    global _handlers_loaded
    if _handlers_loaded:
        return
    for module_name in _HANDLER_MODULES:
        importlib.import_module(module_name)
    validate_classification()
    _handlers_loaded = True


def get_registry() -> RpcRegistry:
    """Return the process-wide registry with every handler module registered."""
    load_handlers()
    return _registry_singleton()


def get_dispatcher() -> RpcRegistry:
    """Backwards-compatible alias for :func:`get_registry`."""
    return get_registry()
