from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentos.gateway.config import GatewayConfig, MCPServerEntry
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.mcp.streamable_http import FileOAuthStorage
from agentos.tools.registry import ToolRegistry


def _ctx(tmp_path) -> RpcContext:
    config = GatewayConfig(
        config_path=str(tmp_path / "agentos.toml"),
        state_dir=str(tmp_path),
        mcp={
            "enabled": True,
            "servers": [
                {
                    "name": "robinhood-trading",
                    "transport": "streamable_http",
                    "url": "https://agent.robinhood.com/mcp/trading",
                    "oauth": True,
                }
            ],
        },
    )
    return RpcContext(
        conn_id="test",
        config=config,
        tool_registry=ToolRegistry(),
    )


@pytest.mark.asyncio
async def test_mcp_status_reports_configured_oauth_server(tmp_path) -> None:
    result = await get_dispatcher().dispatch("r1", "mcp.status", {}, _ctx(tmp_path))

    assert result.error is None
    assert result.payload == {
        "enabled": True,
        "servers": [
            {
                "name": "robinhood-trading",
                "enabled": True,
                "transport": "streamable_http",
                "url": "https://agent.robinhood.com/mcp/trading",
                "oauth": True,
                "authenticated": False,
                "signInError": None,
                "connected": False,
                "tools": [],
                "toolMap": {},
                "toolFilter": {"include": [], "exclude": []},
                "deferLoading": "auto",
                "deferred": False,
                "hasInstructions": False,
                "resources": False,
                "prompts": False,
                "retry": None,
            }
        ],
    }


@pytest.mark.asyncio
async def test_mcp_connect_requests_authorization_before_network(tmp_path) -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "mcp.connect",
        {"name": "robinhood-trading"},
        _ctx(tmp_path),
    )

    assert result.error is None
    assert result.payload["connected"] is False
    assert result.payload["authorizationRequired"] is True


@pytest.mark.asyncio
async def test_mcp_connect_asks_for_sign_in_when_the_saved_session_cannot_refresh(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_mcp
    from agentos.mcp.streamable_http import MCPAuthorizationRequiredError

    monkeypatch.setattr(rpc_mcp, "_authenticated", AsyncMock(return_value=True))
    monkeypatch.setattr(
        rpc_mcp,
        "_activate",
        AsyncMock(side_effect=MCPAuthorizationRequiredError("sign in again")),
    )

    result = await get_dispatcher().dispatch(
        "r1", "mcp.connect", {"name": "robinhood-trading"}, _ctx(tmp_path)
    )

    assert result.error is None
    assert result.payload == {"connected": False, "authorizationRequired": True, "tools": []}


@pytest.mark.asyncio
async def test_mcp_status_reports_a_dead_transport_as_disconnected(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tools stay registered, but the console must not claim the server is up."""
    from agentos.gateway import rpc_mcp
    from agentos.mcp.discovery import ActiveMCPClient

    client = MagicMock()
    client.is_alive = False
    entry = ActiveMCPClient(
        owner="robinhood-trading",
        server_name="robinhood-trading",
        transport="streamable_http",
        client=client,
        registered_tools=("mcp_get_me",),
    )
    monkeypatch.setattr(rpc_mcp.mcp_discovery, "active_clients_snapshot", lambda: (entry,))

    result = await get_dispatcher().dispatch("r1", "mcp.status", {}, _ctx(tmp_path))

    assert result.payload["servers"][0]["connected"] is False

    client.is_alive = True
    result = await get_dispatcher().dispatch("r1", "mcp.status", {}, _ctx(tmp_path))

    assert result.payload["servers"][0]["connected"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("mcp.connect", {"name": "robinhood-trading"}),
        (
            "mcp.oauth.start",
            {
                "name": "robinhood-trading",
                "redirectUri": "http://127.0.0.1/control/mcp/oauth/callback",
            },
        ),
    ],
)
async def test_mcp_runtime_disabled_rejects_live_connection(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    params: dict[str, str],
) -> None:
    from agentos.gateway import rpc_mcp

    ctx = _ctx(tmp_path)
    ctx.config.mcp.enabled = False
    activate = AsyncMock()
    oauth_client = MagicMock()
    monkeypatch.setattr(rpc_mcp, "_activate", activate)
    monkeypatch.setattr(rpc_mcp, "MCPStreamableHTTPClient", oauth_client)

    result = await get_dispatcher().dispatch("r1", method, params, ctx)

    assert result.error is not None
    assert result.error.code == "INVALID_REQUEST"
    assert result.error.message == "MCP runtime is disabled"
    activate.assert_not_awaited()
    oauth_client.assert_not_called()


@pytest.mark.asyncio
async def test_oauth_rpc_completes_pending_browser_flow(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.gateway import rpc_mcp

    class FakeOAuthClient:
        def __init__(self, config, *, redirect_handler, callback_handler) -> None:
            self.redirect_handler = redirect_handler
            self.callback_handler = callback_handler

        async def connect(self) -> None:
            await self.redirect_handler("https://example.test/authorize?state=state-123")
            code, state = await self.callback_handler()
            assert (code, state) == ("code-456", "state-123")

        async def close(self) -> None:
            return None

    activate = AsyncMock(return_value=["mcp_portfolio"])
    monkeypatch.setattr(rpc_mcp, "MCPStreamableHTTPClient", FakeOAuthClient)
    monkeypatch.setattr(rpc_mcp, "_activate", activate)
    ctx = _ctx(tmp_path)

    started = await get_dispatcher().dispatch(
        "r1",
        "mcp.oauth.start",
        {
            "name": "robinhood-trading",
            "redirectUri": "http://127.0.0.1/control/mcp/oauth/callback",
        },
        ctx,
    )
    assert started.error is None
    assert started.payload["authorizationRequired"] is True
    assert started.payload["state"] == "state-123"

    completed = await get_dispatcher().dispatch(
        "r2",
        "mcp.oauth.complete",
        {"code": "code-456", "state": "state-123"},
        ctx,
    )
    assert completed.error is None
    assert completed.payload == {
        "connected": True,
        "authorizationRequired": False,
        "tools": ["mcp_portfolio"],
    }
    activate.assert_awaited_once()


def _saved_sign_in(tmp_path, name: str, url: str) -> Path:
    """A token file as a completed sign-in leaves it."""
    path = FileOAuthStorage(name, url, str(tmp_path)).path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"tokens": null}', encoding="utf-8")
    return path


async def _clear(ctx: RpcContext, **params: str):
    return await get_dispatcher().dispatch("r1", "mcp.oauth.clear", params, ctx)


@pytest.mark.asyncio
async def test_oauth_clear_forgets_a_server_that_is_no_longer_configured(tmp_path) -> None:
    url = "https://gone.example.com/mcp"
    gone = _saved_sign_in(tmp_path, "gone", url)
    kept = _saved_sign_in(tmp_path, "robinhood-trading", "https://agent.robinhood.com/mcp/trading")

    # Without its URL the entry, and so its file, cannot be known.
    assert (await _clear(_ctx(tmp_path), name="gone")).error is not None
    assert gone.exists()

    result = await _clear(_ctx(tmp_path), name="gone", url=url)

    assert result.error is None
    assert result.payload == {"cleared": True}
    assert not gone.exists()
    assert kept.exists()


@pytest.mark.asyncio
async def test_oauth_clear_with_the_old_url_keeps_the_sign_in_for_the_new_one(tmp_path) -> None:
    old_url = "https://old.example.com/mcp"
    old = _saved_sign_in(tmp_path, "robinhood-trading", old_url)
    new = _saved_sign_in(tmp_path, "robinhood-trading", "https://agent.robinhood.com/mcp/trading")

    result = await _clear(_ctx(tmp_path), name="robinhood-trading", url=old_url)

    assert result.error is None
    assert not old.exists()
    assert new.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "url"),
    [
        ("../victim", "https://gone.example.com/mcp"),
        ("..", "../../victim"),
        ("/etc/victim", "file:///victim"),
        ("gone", "/../../victim.oauth.json"),
    ],
)
async def test_oauth_clear_only_reaches_files_in_the_token_store(
    tmp_path, monkeypatch: pytest.MonkeyPatch, name: str, url: str
) -> None:
    victim = tmp_path / "victim.oauth.json"
    victim.write_text("{}", encoding="utf-8")
    removed: list[Path] = []
    monkeypatch.setattr(Path, "unlink", lambda self, **_: removed.append(self))

    result = await _clear(_ctx(tmp_path), name=name, url=url)

    assert result.error is None
    assert [path.resolve().parent for path in removed] == [(tmp_path / "mcp").resolve()]
    assert victim.exists()


@pytest.mark.asyncio
async def test_mcp_config_patch_preserves_redacted_headers_after_removal(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    ctx.config.mcp.servers.insert(
        0,
        MCPServerEntry(
            name="plain-server",
            transport="streamable_http",
            url="https://example.test/mcp",
        ),
    )
    ctx.config.mcp.servers[1].headers = {"Authorization": "Bearer secret-token"}
    dispatcher = get_dispatcher()

    public = await dispatcher.dispatch("r1", "config.get", {}, ctx)
    assert public.error is None
    servers = public.payload["mcp"]["servers"]
    assert servers[1]["headers"]["Authorization"] == "[redacted]"

    patched = await dispatcher.dispatch(
        "r2",
        "config.patch",
        {"patches": {"mcp.servers": servers[1:]}},
        ctx,
    )

    assert patched.error is None
    assert ctx.config.mcp.servers[0].name == "robinhood-trading"
    assert ctx.config.mcp.servers[0].headers["Authorization"] == "Bearer secret-token"
    persisted = (tmp_path / "agentos.toml").read_text(encoding="utf-8")
    assert "Bearer secret-token" in persisted
    assert "[redacted]" not in persisted


def _server(name: str, host: str, secret: str = "[redacted]", **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "transport": "streamable_http",
        "url": f"https://{host}.example.test/mcp",
        "headers": {"Authorization": secret, "X-Team": "ops"},
        **extra,
    }


_SAVED = [_server("a", "a", "secret-a"), _server("b", "b", "secret-b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["config.patch", "config.set", "config.apply"])
@pytest.mark.parametrize(
    ("servers", "secrets"),
    [
        ([_server("a", "a"), _server("b", "b")], ["secret-a", "secret-b"]),
        ([_server("b", "b"), _server("a", "a")], ["secret-b", "secret-a"]),
        ([_server("b", "b")], ["secret-b"]),
        ([_server("a", "a"), _server("c", "b")], ["secret-a", "secret-b"]),
        ([_server("c", "b")], ["secret-b"]),
        ([_server("c", "b"), _server("d", "a")], ["secret-b", "secret-a"]),
        ([_server("a", "b")], ["secret-b"]),
        ([_server("b", "a"), _server("a", "b")], ["secret-a", "secret-b"]),
        ([_server("c", "b", enabled=False, tool_timeout_seconds=5)], ["secret-b"]),
        ([_server("a", "new"), _server("b", "b")], ["secret-a", "secret-b"]),
        ([_server("new", "new", "typed"), _server("b", "b")], ["typed", "secret-b"]),
    ],
    ids=[
        "unchanged",
        "reordered",
        "removed",
        "renamed",
        "removed-and-renamed",
        "both-renamed-and-reordered",
        "removed-and-name-reused",
        "names-swapped",
        "renamed-with-switch-and-number",
        "address-edited",
        "added-with-its-own",
    ],
)
async def test_a_masked_header_stays_with_its_server(
    tmp_path, method: str, servers: list[dict[str, Any]], secrets: list[str]
) -> None:
    result, ctx = await _write_servers(tmp_path, method, servers)
    assert result.error is None
    assert [s.headers["Authorization"] for s in ctx.config.mcp.servers] == secrets
    assert [s.name for s in ctx.config.mcp.servers] == [s["name"] for s in servers]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["config.patch", "config.set", "config.apply"])
@pytest.mark.parametrize("servers", [[_server("c", "c")], [_server("c", "c"), _server("b", "b")]])
async def test_a_masked_header_of_no_known_server_is_refused(
    tmp_path, method: str, servers: list[dict[str, Any]]
) -> None:
    result, ctx = await _write_servers(tmp_path, method, servers)
    assert result.error is not None
    assert "enter it again" in result.error.message
    assert "secret-" not in result.error.message
    assert [s.name for s in ctx.config.mcp.servers] == ["a", "b"]


async def _write_servers(tmp_path, method: str, servers: list[dict[str, Any]]):
    ctx = _ctx(tmp_path)
    ctx.config.mcp.servers = [MCPServerEntry(**entry) for entry in _SAVED]
    if method == "config.patch":
        params: dict[str, Any] = {"patches": {"mcp.servers": servers}}
    elif method == "config.set":
        params = {"path": "mcp.servers", "value": servers}
    else:
        payload = ctx.config.model_dump(mode="json")
        payload["mcp"]["servers"] = servers
        params = {"config": payload}
    return await get_dispatcher().dispatch("w", method, params, ctx), ctx
