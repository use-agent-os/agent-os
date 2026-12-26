"""Contract of the methods agentos.gateway.rpc_plugins registers."""

from typing import Any, Literal

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class Plugin(WireModel):
    name: str
    status: Literal["discovered", "duplicate", "invalid", "missing"]
    enabled: bool = False
    loaded: bool = False
    tools: list[str] = []
    methods: list[str] = []
    routes: list[str] = []
    channels: list[str] = []
    hooks: list[str] = []
    error: str | None = None


class PluginsResult(WireModel):
    plugins: list[Plugin]


class PluginCallParams(WireModel):
    method: str
    params: dict[str, Any] = {}


class PluginCallResult(WireModel):
    result: dict[str, Any]


SPECS = {
    "plugins.list": MethodSpec(params=NoParams, result=PluginsResult),
    "plugins.call": MethodSpec(params=PluginCallParams, result=PluginCallResult),
}
PENDING: frozenset[str] = frozenset()
