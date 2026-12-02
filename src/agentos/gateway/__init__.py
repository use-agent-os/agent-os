"""agentos.gateway — ASGI Gateway with WebSocket support, middleware, and RPC."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentos.gateway.app import create_gateway_app
    from agentos.gateway.boot import (
        GatewayServer,
        ServiceContainer,
        build_services,
        build_turn_runner_from_services,
        start_gateway_server,
    )
    from agentos.gateway.config import GatewayConfig
    from agentos.gateway.control_ui import create_control_ui_routes
    from agentos.gateway.protocol import (
        PROTOCOL_VERSION,
        ConnectParams,
        ErrorShape,
        EventFrame,
        HelloOk,
        PingFrame,
        PongFrame,
        ReqFrame,
        ResFrame,
        make_error_res,
        make_event,
        make_ok_res,
    )
    from agentos.gateway.rpc import RpcContext, RpcDispatcher, get_dispatcher
    from agentos.gateway.websocket import ConnectionRegistry, WsConnection, get_registry

# Public name -> defining submodule, resolved on first access (PEP 562).
# Importing the package used to build the whole gateway app, so any
# `import agentos.gateway.<module>` (the CLI reads `gateway.config` on most
# commands) paid ~0.5 s for Starlette, the engine, tools and the session store.
_LAZY_EXPORTS: dict[str, str] = {
    "create_gateway_app": "agentos.gateway.app",
    "GatewayServer": "agentos.gateway.boot",
    "ServiceContainer": "agentos.gateway.boot",
    "build_services": "agentos.gateway.boot",
    "build_turn_runner_from_services": "agentos.gateway.boot",
    "start_gateway_server": "agentos.gateway.boot",
    "GatewayConfig": "agentos.gateway.config",
    "create_control_ui_routes": "agentos.gateway.control_ui",
    "PROTOCOL_VERSION": "agentos.gateway.protocol",
    "ConnectParams": "agentos.gateway.protocol",
    "ErrorShape": "agentos.gateway.protocol",
    "EventFrame": "agentos.gateway.protocol",
    "HelloOk": "agentos.gateway.protocol",
    "PingFrame": "agentos.gateway.protocol",
    "PongFrame": "agentos.gateway.protocol",
    "ReqFrame": "agentos.gateway.protocol",
    "ResFrame": "agentos.gateway.protocol",
    "make_error_res": "agentos.gateway.protocol",
    "make_event": "agentos.gateway.protocol",
    "make_ok_res": "agentos.gateway.protocol",
    "RpcContext": "agentos.gateway.rpc",
    "RpcDispatcher": "agentos.gateway.rpc",
    "get_dispatcher": "agentos.gateway.rpc",
    "ConnectionRegistry": "agentos.gateway.websocket",
    "WsConnection": "agentos.gateway.websocket",
    "get_registry": "agentos.gateway.websocket",
}


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    # App factory
    "create_gateway_app",
    # Boot
    "GatewayServer",
    "ServiceContainer",
    "build_services",
    "build_turn_runner_from_services",
    "start_gateway_server",
    # Config
    "GatewayConfig",
    # Control UI
    "create_control_ui_routes",
    # Protocol frames
    "PROTOCOL_VERSION",
    "ReqFrame",
    "ResFrame",
    "EventFrame",
    "PingFrame",
    "PongFrame",
    "ConnectParams",
    "HelloOk",
    "ErrorShape",
    "make_ok_res",
    "make_error_res",
    "make_event",
    # RPC
    "RpcContext",
    "RpcDispatcher",
    "get_dispatcher",
    # WebSocket
    "WsConnection",
    "ConnectionRegistry",
    "get_registry",
]
