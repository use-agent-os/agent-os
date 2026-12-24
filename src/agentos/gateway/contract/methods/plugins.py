"""Contract of the methods agentos.gateway.rpc_plugins registers."""

from typing import Literal

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class Plugin(WireModel):
    name: str
    status: Literal["discovered", "duplicate", "invalid", "missing"]
    enabled: bool = False
    loaded: bool = False
    tools: list[str] = []
    error: str | None = None


class PluginsResult(WireModel):
    plugins: list[Plugin]


SPECS = {"plugins.list": MethodSpec(params=NoParams, result=PluginsResult)}
PENDING: frozenset[str] = frozenset()
