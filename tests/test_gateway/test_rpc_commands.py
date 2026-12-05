from __future__ import annotations

import asyncio

from agentos.gateway.rpc import RpcContext, get_dispatcher


async def _list_for_surface(surface: str) -> dict:
    result = await get_dispatcher().dispatch(
        "r1",
        "commands.list_for_surface",
        {"surface": surface},
        RpcContext(conn_id="test"),
    )
    assert result.error is None, result.error
    assert result.payload is not None
    return result.payload


def test_commands_list_for_surface_accepts_legacy_web_alias() -> None:
    payload = asyncio.run(_list_for_surface("web"))

    assert payload["surface"] == "web_chat"


def test_web_catalog_includes_usage_rpc_execution() -> None:
    payload = asyncio.run(_list_for_surface("web"))
    usage = next(cmd for cmd in payload["commands"] if cmd["name"] == "/usage")

    assert usage["rpc_method"] == "usage.status"
    assert usage["execution"] == {
        "kind": "rpc",
        "action": "usage.status",
        "rpc_method": "usage.status",
    }


def test_cli_gateway_catalog_serializes_argument_choices() -> None:
    payload = asyncio.run(_list_for_surface("cli_gateway"))
    permissions = next(cmd for cmd in payload["commands"] if cmd["name"] == "/permissions")

    assert permissions["argument_choices"] == [
        {"value": "ask", "description": "Every file change and command asks first."},
        {
            "value": "auto",
            "description": "Ordinary work runs; risky commands and protected files ask.",
        },
        {
            "value": "bypass",
            "description": "Nothing asks except moving money (console only).",
        },
        {
            "value": "default",
            "description": "Clear the session override; permissions.mode applies.",
        },
        {"value": "status", "description": "Show this session's permission mode."},
    ]


def test_channel_catalog_serialization_omits_rpc_params() -> None:
    payload = asyncio.run(_list_for_surface("channel"))

    assert payload["surface"] == "channel"
    assert all("rpc_params" not in cmd for cmd in payload["commands"])
    assert all("rpc_params" not in cmd.get("execution", {}) for cmd in payload["commands"])


def test_web_catalog_includes_model_rpc_execution() -> None:
    payload = asyncio.run(_list_for_surface("web"))
    model = next(cmd for cmd in payload["commands"] if cmd["name"] == "/model")

    assert model["rpc_method"] == "models.list"
    assert model["execution"] == {
        "kind": "rpc",
        "action": "models.list",
        "rpc_method": "models.list",
    }
