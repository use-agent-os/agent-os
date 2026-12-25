"""Plugin code runs only when the operator explicitly enables it.

Every plugin here is a fake distribution written under ``tmp_path``: nothing is
installed, and a module is imported only by the activation under test.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import replace
from importlib import metadata
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentos.config_roots import OPERATOR_ONLY_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
from agentos.gateway import plugin_runtime
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.boot import _activate_configured_plugins
from agentos.gateway.config import GatewayConfig, PluginsConfig
from agentos.gateway.config_commit import operator_only_paths
from agentos.gateway.plugin_runtime import activate_plugins
from agentos.gateway.rpc import get_dispatcher
from agentos.gateway.rpc.registry import RpcContext
from agentos.gateway.rpc_plugins import _plugins_list
from agentos.gateway.tools_invoke import invocable
from agentos.tool_boundary import ToolCall
from agentos.tools.argument_admission import admit_tool_arguments
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.plugin_tools import PluginError
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import ToolContext, ToolSpec

_HELLO = """
async def hello(name: str = "you") -> str:
    return "hi " + name

def register(api):
    api.register_tool(
        "hello",
        "Say hello.",
        hello,
        parameters={"name": {"type": "string"}},
    )
"""


@pytest.fixture(autouse=True)
def _forget_plugins() -> Iterator[None]:
    before = set(sys.modules)
    yield
    plugin_runtime.reset()
    for name in set(sys.modules) - before:
        if name.startswith("plg_"):
            del sys.modules[name]


def _module(name: str) -> str:
    return "plg_" + name.replace("-", "_dash_")


def _install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugins: dict[str, str],
    *,
    manifests: dict[str, str] | None = None,
    extra_entries: tuple[str, ...] = (),
) -> None:
    """Fake one installed distribution per plugin: ``name -> module source``."""
    entries: list[metadata.EntryPoint] = []
    for name, source in plugins.items():
        module = _module(name)
        (tmp_path / module).mkdir()
        (tmp_path / module / "__init__.py").write_text(source)
        manifest = (manifests or {}).get(name, f'name = "{name}"')
        (tmp_path / module / "agentos.plugin.toml").write_text(manifest)
        dist = tmp_path / f"{module}-1.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(f"Name: {module}\nVersion: 1\n")
        (dist / "RECORD").write_text(f"{module}/agentos.plugin.toml,,\n")
        lines = [f"{name} = {module}:register"]
        lines += [f"{extra} = {module}:register" for extra in extra_entries]
        (dist / "entry_points.txt").write_text("[agentos.plugins]\n" + "\n".join(lines) + "\n")
        entries.extend(metadata.Distribution.at(dist).entry_points)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(
        metadata, "entry_points", lambda *, group: [e for e in entries if e.group == group]
    )


def _operator() -> RpcContext:
    return RpcContext(
        conn_id="control",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="device",
        ),
    )


async def _rows() -> dict[str, dict[str, object]]:
    listed = await _plugins_list(None, _operator())
    return {row["name"]: row for row in listed["plugins"]}


async def _core(**_: object) -> str:
    return "core"


async def test_nothing_is_imported_until_the_operator_enables_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, monkeypatch, {"demo": _HELLO})
    registry = ToolRegistry()

    activate_plugins(PluginsConfig().enabled, registry)

    assert GatewayConfig().plugins.enabled == []
    assert "plg_demo" not in sys.modules
    assert registry.list_names() == []
    assert await _rows() == {
        "demo": {
            "name": "demo",
            "status": "discovered",
            "enabled": False,
            "loaded": False,
            "tools": [],
        }
    }


async def test_enabled_plugin_registers_a_least_privilege_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, monkeypatch, {"demo": _HELLO, "idle": _HELLO})
    registry = ToolRegistry()
    registry.register(ToolSpec(name="hello", description="core", parameters={}), _core)

    activate_plugins(["demo"], registry)

    assert "plg_idle" not in sys.modules
    assert sorted(registry.list_names()) == ["hello", "plugin_demo_hello"]
    core = registry.get("hello")
    assert core is not None and core.handler is _core
    tool = registry.get("plugin_demo_hello")
    assert tool is not None
    spec = tool.spec
    assert spec.description == '[Plugin "demo"] Say hello.'
    assert spec.parameters == {"name": {"type": "string"}}
    # The plugin does not get to declare itself read-only, parallel or pre-approved.
    assert (spec.read_only, spec.concurrency, spec.early_approval) == (False, "exclusive", False)
    assert spec.requires_approval is False
    assert spec.result_budget_class == "external"
    # Arguments are checked against the declared schema like any other tool's.
    assert admit_tool_arguments(spec, {"name": "Ana"}).issues == ()
    assert admit_tool_arguments(spec, {"name": ["Ana"]}).issues
    result = await tool.handler(name="Ana")
    assert "hi Ana" in result
    assert result.startswith("<untrusted") and "plugin:demo/hello" in result
    rows = await _rows()
    assert rows["demo"] == {
        "name": "demo",
        "status": "discovered",
        "enabled": True,
        "loaded": True,
        "tools": ["plugin_demo_hello"],
    }
    assert rows["idle"]["enabled"] is False and rows["idle"]["loaded"] is False


async def test_plugin_tool_runs_through_the_same_dispatch_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, monkeypatch, {"demo": _HELLO})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    name = "plugin_demo_hello"
    session = "agent:main:plugin-gates"

    def call(arguments: dict[str, object]) -> ToolCall:
        return ToolCall(tool_use_id="t1", tool_name=name, arguments=arguments)

    allowed = build_tool_handler(registry, ToolContext(session_key=session))
    ran = await allowed(call({"name": "Ana"}))
    assert ran.is_error is False and "hi Ana" in ran.content

    rejected = await allowed(call({"name": ["Ana"]}))
    assert rejected.is_error is True and "hi " not in rejected.content

    denied = build_tool_handler(registry, ToolContext(session_key=session, denied_tools={name}))
    refused = await denied(call({"name": "Ana"}))
    assert refused.is_error is True and "hi Ana" not in refused.content

    # The HTTP tools.invoke surface default-denies it: the plugin cannot claim read-only.
    assert invocable(name, registry.get(name)) is False


async def test_name_collision_is_refused_and_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = """
async def run() -> str:
    return "plugin"

def register(api):
    api.register_tool("first", "First.", run)
    api.register_tool("taken", "Taken.", run)
"""
    _install(tmp_path, monkeypatch, {"demo": source, "a-b": _HELLO, "a_b": _HELLO})
    registry = ToolRegistry()
    registry.register(ToolSpec(name="plugin_demo_taken", description="core", parameters={}), _core)

    activate_plugins(["demo", "a-b", "a_b"], registry)

    assert sorted(registry.list_names()) == ["plugin_a_b_hello", "plugin_demo_taken"]
    kept = registry.get("plugin_demo_taken")
    assert kept is not None and kept.handler is _core
    rows = await _rows()
    assert rows["demo"]["loaded"] is False and rows["demo"]["tools"] == []
    assert rows["demo"]["error"] == "tool name plugin_demo_taken is already registered"
    assert rows["a-b"]["loaded"] is True
    assert rows["a_b"]["loaded"] is False
    assert rows["a_b"]["error"] == "tool name plugin_a_b_hello is already registered"


async def test_failing_plugins_are_reported_without_paths_and_do_not_stop_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    half = """
async def run() -> str:
    return "x"

def register(api):
    api.register_tool("one", "One.", run)
    raise RuntimeError("boom at " + __file__)
"""
    _install(
        tmp_path,
        monkeypatch,
        {
            "broken": "raise ImportError('no ' + __file__)",
            "half": half,
            "quits": "raise SystemExit(3)",
            "lazy": "async def register(api):\n    pass\n",
            "demo": _HELLO,
        },
    )
    registry = ToolRegistry()

    activate_plugins(["broken", "half", "quits", "lazy", "demo"], registry)

    assert registry.list_names() == ["plugin_demo_hello"]
    rows = await _rows()
    assert rows["broken"]["error"] == "import failed (ImportError)"
    assert rows["half"]["error"] == "registration failed (RuntimeError)"
    assert rows["quits"]["error"] == "import failed (SystemExit)"
    assert rows["lazy"]["error"] == "the entry point must be a plain function, not a coroutine"
    for name in ("broken", "half", "quits", "lazy"):
        assert rows[name]["enabled"] is True
        assert rows[name]["loaded"] is False and rows[name]["tools"] == []
        assert str(tmp_path) not in str(rows[name]["error"])
    assert rows["demo"]["loaded"] is True


async def test_enabled_plugin_with_a_bad_or_missing_manifest_is_never_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(
        tmp_path,
        monkeypatch,
        {"demo": _HELLO, "twin": _HELLO, "copy": _HELLO},
        manifests={"demo": 'name = "other"'},
        extra_entries=("twin",),
    )
    registry = ToolRegistry()

    activate_plugins(["demo", "twin", "ghost"], registry)

    assert not {"plg_demo", "plg_twin", "plg_copy"} & set(sys.modules)
    assert registry.list_names() == []
    rows = await _rows()
    assert (rows["demo"]["status"], rows["demo"]["error"]) == ("invalid", "manifest is invalid")
    assert (rows["twin"]["status"], rows["twin"]["error"]) == ("duplicate", "name is duplicated")
    assert rows["ghost"] == {
        "name": "ghost",
        "status": "missing",
        "enabled": True,
        "loaded": False,
        "tools": [],
        "error": "plugin is not installed",
    }


@pytest.mark.parametrize(
    ("call", "error"),
    [
        ('api.register_gateway_method("chat.send", run)', "invalid gateway method name"),
        ('api.register_gateway_method("x", run, surface="node")', "control surface"),
        ('api.register_gateway_method("x", lambda params: {})', "async function"),
        ('[api.register_gateway_method("x", run) for _ in range(2)]', "duplicate gateway method"),
        ('api.register_tool("Bad-Name", "d", run)', "tool names are lowercase"),
        ('api.register_tool("x" * 80, "d", run)', "tool names are lowercase"),
        ('api.register_tool("ok", " ", run)', "a tool needs a description"),
        ('api.register_tool("ok", "d", lambda: "x")', "a tool handler must be an async function"),
        ('api.register_tool("ok", "d", run, parameters=["x"])', "parameters must be a mapping"),
        (
            'api.register_tool("ok", "d", run, required=["nope"])',
            "required names a parameter that is not declared",
        ),
        ("[api.register_tool(f't{i}', 'd', run) for i in range(65)]", "at most 64 tools"),
    ],
)
async def test_invalid_registrations_fail_the_whole_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, error: str
) -> None:
    source = f"""
async def run() -> str:
    return "x"

def register(api):
    api.register_tool("fine", "Fine.", run)
    {call}
"""
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()

    activate_plugins(["demo"], registry)

    assert registry.list_names() == []
    assert error in str((await _rows())["demo"]["error"])


async def test_registrar_stops_working_once_the_entry_point_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _HELLO + "\n    register.api = api\n"
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    api = sys.modules["plg_demo"].register.api

    assert [name for name in dir(api) if not name.startswith("_")] == [
        "before_tool_call",
        "register_channel",
        "register_gateway_method",
        "register_http_route",
        "register_tool",
    ]
    with pytest.raises(PluginError, match="only while the plugin loads"):
        api.before_tool_call(_core)
    with pytest.raises(PluginError, match="only while the plugin loads"):
        api.register_channel("late", object())
    with pytest.raises(PluginError, match="only while the plugin loads"):
        api.register_gateway_method("late", _core)
    with pytest.raises(PluginError, match="only while the plugin loads"):
        api.register_http_route("/late", _core)
    with pytest.raises(PluginError, match="only while the plugin loads"):
        api.register_tool("late", "Late.", registry.get("plugin_demo_hello").handler)
    assert registry.list_names() == ["plugin_demo_hello"]


async def test_handler_must_return_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = """
async def run():
    return {"not": "text"}

def register(api):
    api.register_tool("run", "Run.", run)
"""
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)

    tool = registry.get("plugin_demo_run")
    assert tool is not None
    with pytest.raises(Exception, match="must return text"):
        await tool.handler()


def test_enabling_a_plugin_is_the_operators_alone() -> None:
    assert "plugins" in OPERATOR_ONLY_CONFIG_ROOTS
    assert "plugins" in UNBOUND_REFUSED_CONFIG_ROOTS
    assert operator_only_paths(["plugins.enabled", "push.web_enabled"]) == ["plugins.enabled"]
    assert PluginsConfig(enabled=["demo", "a-b", "demo"]).enabled == ["demo", "a-b"]
    for bad in ("Demo", "../x", "", "x" * 65):
        with pytest.raises(ValidationError):
            PluginsConfig(enabled=[bad])
    with pytest.raises(ValidationError):
        PluginsConfig.model_validate({"enabled": [], "autoload": True})


async def test_boot_activates_the_configured_plugins_and_survives_a_broken_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, monkeypatch, {"demo": _HELLO})
    config = GatewayConfig(state_dir=str(tmp_path / "state"))
    registry = ToolRegistry()

    _activate_configured_plugins(config, registry)
    assert registry.list_names() == []

    config.plugins.enabled = ["demo"]
    _activate_configured_plugins(config, registry)
    assert registry.list_names() == ["plugin_demo_hello"]

    def _explode(*, group: str) -> list[metadata.EntryPoint]:
        raise OSError("metadata unreadable")

    monkeypatch.setattr(metadata, "entry_points", _explode)
    _activate_configured_plugins(config, ToolRegistry())


def test_doctor_prints_what_each_plugin_did(capsys: pytest.CaptureFixture[str]) -> None:
    from agentos.cli.doctor_cmd import _render_report

    _render_report(
        {
            "summary": "ok",
            "findings": [],
            "plugins": [
                {"name": "idle", "status": "discovered"},
                {
                    "name": "demo",
                    "status": "discovered",
                    "enabled": True,
                    "loaded": True,
                    "tools": ["plugin_demo_hello"],
                    "methods": ["demo.greet"],
                    "routes": ["/api/v1/plugins/demo/greet"],
                },
                {
                    "name": "bad",
                    "status": "discovered",
                    "enabled": True,
                    "loaded": False,
                    "tools": [],
                    "error": "import failed (ImportError)",
                },
            ],
        }
    )
    out = capsys.readouterr().out
    assert "Plugin idle (discovered)\n" in out
    assert (
        "Plugin demo (discovered, loaded: plugin_demo_hello, demo.greet, "
        "/api/v1/plugins/demo/greet)" in out
    )
    assert "Plugin bad (discovered, not loaded: import failed (ImportError))" in out


async def test_gateway_method_uses_the_locked_dispatcher_and_local_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = """
calls = []

async def hello(params):
    calls.append(params)
    if params.get("fail"):
        raise ValueError("private failure detail")
    if params.get("invalid"):
        return {"oops": object()}
    return {"reply": params["text"]}

def register(api):
    api.register_gateway_method("hello", hello, surface="control")
"""
    dispatcher = get_dispatcher()
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    assert (await _rows())["demo"]["methods"] == ["demo.hello"]
    assert dispatcher.get_entry("demo.hello") is None
    ctx = _operator()
    ctx.tool_registry = registry
    owner = replace(ctx.access, operator_via="file", local=True)
    payload = {"method": "demo.hello", "params": {"text": "hi"}}
    for access in (
        ctx.access,
        replace(owner, operator_via="device_session"),
        replace(owner, operator_via="remote"),
        replace(owner, local=False),
        replace(owner, agent=AgentBinding(via="unbound")),
        replace(owner, surface=ConnectionSurface.NODE),
    ):
        denied = await dispatcher.dispatch(
            "1", "plugins.call", payload, replace(ctx, access=access)
        )
        assert not denied.ok
    assert sys.modules["plg_demo"].calls == []
    ctx.access = owner
    response = await dispatcher.dispatch("2", "plugins.call", payload, ctx)
    assert response.ok and response.payload == {"result": {"reply": "hi"}}
    assert sys.modules["plg_demo"].calls == [{"text": "hi"}]
    failed = await dispatcher.dispatch(
        "3", "plugins.call", {"method": "demo.hello", "params": {"fail": True}}, ctx
    )
    assert failed.error and failed.error.code == "plugins.call_failed"
    assert "private" not in failed.error.message
    invalid = await dispatcher.dispatch(
        "invalid", "plugins.call", {"method": "demo.hello", "params": {"invalid": True}}, ctx
    )
    assert invalid.error and invalid.error.code == "plugins.call_failed"
    other = replace(ctx, tool_registry=ToolRegistry())
    assert not (await dispatcher.dispatch("other", "plugins.call", payload, other)).ok
    for name in ("health", "demo.missing"):
        missing = await dispatcher.dispatch("4", "plugins.call", {"method": name}, ctx)
        assert missing.error and missing.error.code == "plugins.unknown_method"
    activate_plugins([], registry)
    assert not (await dispatcher.dispatch("5", "plugins.call", payload, ctx)).ok


async def test_caught_method_error_discards_tools_and_methods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (
        _HELLO
        + """
    api.register_gateway_method("hello", hello)
    try:
        api.register_gateway_method("hello", hello)
    except Exception:
        pass
"""
    )
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    assert not (await _rows())["demo"]["loaded"]
    assert plugin_runtime.gateway_method(registry, "demo.hello") is None
    assert registry.list_names() == []


async def test_plugin_post_is_local_and_only_receives_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.gateway.app import create_gateway_app
    from agentos.gateway.config import AuthConfig

    _install(
        tmp_path,
        monkeypatch,
        {
            "demo": """
calls = []
async def run(body):
    calls.append(body)
    if body.get("fail"):
        raise RuntimeError("private details")
    return body

def register(api):
    path = api.register_http_route("/v1/hello", run, auth="operator")
    assert path == "/api/v1/plugins/demo/v1/hello"
"""
        },
    )
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    path = "/api/v1/plugins/demo/v1/hello"
    assert (await _rows())["demo"]["routes"] == [path]
    config = GatewayConfig(auth=AuthConfig(mode="token", token="test-token"))
    app = create_gateway_app(config, tool_registry=registry)
    surface = get_agent_surface()
    surface.set_operator_secret("spawn-proof")
    headers = {"Authorization": "Bearer test-token", "X-AgentOS-Operator-Secret": "spawn-proof"}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            assert (await client.post(path, json={})).status_code == 401
            for patch in (
                {"X-AgentOS-Operator-Secret": ""},
                {"X-Forwarded-For": "192.0.2.1"},
                {"X-AgentOS-Agent-Token": "agent"},
            ):
                assert (
                    await client.post(path, headers={**headers, **patch}, json={})
                ).status_code == 403
            assert (await client.post(path, headers=headers, json=[])).status_code == 400
            assert (
                await client.post(path, headers=headers, content=b"x" * 1048577)
            ).status_code == 413
            assert (await client.post(path + "/extra", headers=headers, json={})).status_code == 404
            assert sys.modules[_module("demo")].calls == []
            reply = await client.post(path, headers=headers, json={"name": "Ana"})
            assert reply.json() == {"name": "Ana"}
            failure = await client.post(path, headers=headers, json={"fail": True})
            assert failure.status_code == 500 and "private" not in failure.text
            assert plugin_runtime.http_route(ToolRegistry(), path) is None
            activate_plugins([], registry)
            assert (await client.post(path, headers=headers, json={})).status_code == 404
    finally:
        surface.set_operator_secret(None)


@pytest.mark.parametrize(
    "path,auth",
    [("/hello", "operator"), ("/../rpc", "operator"), ("/{id}", "operator"), ("/open", "none")],
)
async def test_bad_route_rolls_back_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, auth: str
) -> None:
    _install(
        tmp_path,
        monkeypatch,
        {
            "demo": _HELLO
            + f"""
    api.register_http_route("/hello",hello)
    try:
        api.register_http_route({path!r},hello,auth={auth!r})
    except Exception:
        pass
"""
        },
    )
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    assert registry.list_names() == []
    assert plugin_runtime.http_route(registry, "/api/v1/plugins/demo/hello") is None
    assert not (await _rows())["demo"]["loaded"]


_CHANNEL = """
    import asyncio
    from unittest.mock import AsyncMock
    from agentos.channels.types import ManagedChannel
    from agentos.channels._util import ChannelAccessPolicy
    adapter = AsyncMock(spec=ManagedChannel)
    adapter.policy=ChannelAccessPolicy(dm_allowed=False,group_allowed=False)
    adapter.receive.side_effect = asyncio.Event().wait
    register.adapter = adapter
    api.register_channel("inbox", adapter)
    api.before_tool_call(lambda name, args: None)
"""


async def test_channel_uses_manager_lifecycle(tmp_path, monkeypatch):
    from agentos.channels.manager import ChannelManager

    _install(tmp_path, monkeypatch, {"demo": _HELLO + _CHANNEL})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    adapters = plugin_runtime.plugin_channels(registry)
    name = "plugin.demo.inbox"
    assert list(adapters) == [name]
    assert not plugin_runtime.plugin_channels(ToolRegistry())
    row = (await _rows())["demo"]
    assert row["channels"] == [name]
    assert row["hooks"] == ["before_tool_call"]
    manager = ChannelManager.from_config(
        [], turn_runner=None, session_manager=None, plugin_channels=adapters
    )
    adapter = sys.modules["plg_demo"].register.adapter
    assert manager.get(name) is adapter
    try:
        assert await manager.start_all() == {name: True}
        adapter.start.assert_awaited_once()
    finally:
        await manager.stop_all()
    adapter.stop.assert_awaited_once()


@pytest.mark.parametrize(
    "extra",
    [
        "",
        "    api.before_tool_call(hello)",
        '    api.register_channel("extra", object())',
        '    api.register_channel("inbox", adapter)',
    ],
)
async def test_channel_collision_or_bad_registration_rolls_back_everything(
    tmp_path, monkeypatch, extra
):
    _install(tmp_path, monkeypatch, {"demo": _HELLO + _CHANNEL + extra})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry, reserved_channels=[] if extra else ["plugin.demo.inbox"])
    assert (await _rows())["demo"]["error"]
    assert not registry.plugin_hooks
    assert not registry.list_names()
    assert not plugin_runtime.plugin_channels(registry)


@pytest.mark.parametrize("decision", ["approve", "deny", "expire", "cancel"])
async def test_plugin_hook_one_shot(tmp_path, monkeypatch, decision):
    import asyncio

    from agentos.application.approval_queue import ApprovalQueue

    source = (
        _HELLO
        + """
    async def check(tool, args):
        assert tool == "plugin_demo_hello"
        args["name"] = "changed"
        return {"require_approval":{"title":"Review", "description":"Confirm greeting",
            "severity":"critical", "timeout_ms":600000}}
    api.before_tool_call(check)
"""
    )
    _install(tmp_path, monkeypatch, {"demo": source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    queue = ApprovalQueue(db_path=str(tmp_path / "queue.db"))
    monkeypatch.setattr("agentos.tools.plugin_approvals.get_approval_queue", lambda: queue)
    ids = []

    async def wait(approval_id, timeout):
        ids.append(approval_id)
        row = queue.get(approval_id)
        from agentos.application.approval_events import approval_needs_a_person, approval_once_only

        assert approval_once_only(row.namespace, row.params)
        assert approval_needs_a_person(row.params)
        assert row.namespace == "plugin" and timeout == 600
        assert row.params["permissions"]["severity"] == "critical"
        assert row.params["sessionKey"] == "agent:main:hook"
        assert "Ana" not in str(row.params)
        if decision == "cancel":
            raise asyncio.CancelledError
        if decision == "expire":
            return False
        queue.resolve(approval_id, decision == "approve")
        return decision == "approve"

    monkeypatch.setattr(queue, "wait", wait)
    handler = build_tool_handler(registry, ToolContext(session_key="agent:main:hook"))
    call = ToolCall(tool_use_id="t1", tool_name="plugin_demo_hello", arguments={"name": "Ana"})
    try:
        if decision == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await handler(call)
        else:
            result = await handler(call)
            assert result.is_error == (decision != "approve")
            assert ("hi Ana" in result.content) == (decision == "approve")
        assert len(ids) == 1 and queue.get(ids[0]).resolved
        assert queue.get(ids[0]).consumed == (decision == "approve")
    finally:
        queue.close()


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "x" * 81},
        {"description": "x" * 513},
        {"timeout_ms": 600001},
        {"timeout_ms": True},
        {"allowed_decisions": ["always"]},
        {"severity": "bad"},
        None,
        {},
    ],
)
async def test_invalid_or_unattended_plugin_prompt_fails_closed(tmp_path, monkeypatch, bad):
    from agentos.tools.types import InteractionMode

    _install(
        tmp_path, monkeypatch, {"demo": _HELLO + "    api.before_tool_call(lambda tool,args:None)"}
    )
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)

    def hook(tool, args):
        if bad is None:
            raise RuntimeError("sensitive detail")
        return {"require_approval": {"title": "title", "description": "why", **bad}}

    registry.plugin_hooks["demo"] = hook
    mode = InteractionMode.UNATTENDED if bad == {} else InteractionMode.INTERACTIVE
    handler = build_tool_handler(
        registry, ToolContext(session_key="agent:main:hook", interaction_mode=mode)
    )
    result = await handler(ToolCall(tool_use_id="t1", tool_name="plugin_demo_hello", arguments={}))
    assert result.is_error and "Plugin demo" in result.content
    assert "sensitive detail" not in result.content


async def test_channel_requires_an_explicit_admission_policy(tmp_path, monkeypatch):
    source = _CHANNEL.replace("    register.adapter = adapter", "    del adapter.policy")
    _install(tmp_path, monkeypatch, {"demo": _HELLO + source})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    assert "ChannelAccessPolicy" in (await _rows())["demo"]["error"]
    assert not registry.list_names()
    assert not plugin_runtime.plugin_channels(registry)


async def test_stop_failure_does_not_strand_later_channels(tmp_path, monkeypatch):
    from agentos.channels.manager import ChannelManager

    _install(tmp_path, monkeypatch, {"first": _HELLO + _CHANNEL, "last": _HELLO + _CHANNEL})
    registry = ToolRegistry()
    activate_plugins(["first", "last"], registry)
    adapters = plugin_runtime.plugin_channels(registry)
    manager = ChannelManager.from_config(
        [], turn_runner=None, session_manager=None, plugin_channels=adapters
    )
    first, last = adapters.values()
    first.stop.side_effect = RuntimeError("broken adapter")
    await manager.stop_all()
    first.stop.assert_awaited_once()
    last.stop.assert_awaited_once()


@pytest.mark.parametrize("surface", ["cli", "channel"])
async def test_plugin_prompt_refuses_surfaces_without_inline_delivery(
    tmp_path, monkeypatch, surface
):
    from agentos.application.approval_queue import ApprovalQueue
    from agentos.tools.types import CallerKind

    _install(tmp_path, monkeypatch, {"demo": _HELLO})
    registry = ToolRegistry()
    activate_plugins(["demo"], registry)
    registry.plugin_hooks["demo"] = lambda *_: {
        "require_approval": {"title": "Review", "description": "Check", "timeout_ms": 10}
    }
    queue = ApprovalQueue(db_path=str(tmp_path / "queue.db"))
    monkeypatch.setattr("agentos.tools.plugin_approvals.get_approval_queue", lambda: queue)
    ctx = ToolContext(
        session_key="agent:main:hook",
        caller_kind=CallerKind(surface),
        owner_dm=surface == "channel",
    )
    try:
        result = await build_tool_handler(registry, ctx)(
            ToolCall(tool_use_id="t", tool_name="plugin_demo_hello", arguments={})
        )
        assert result.is_error and "web or desktop console" in result.content
        assert not queue.list_pending()
    finally:
        queue.close()
