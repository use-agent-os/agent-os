"""Tools an operator-enabled plugin registers, held to the registry's own rules.

A plugin names a tool, describes it and supplies an async handler. Everything
that decides how the tool is scheduled or authorized is fixed here, the way an
MCP server's tools are registered: it runs alone, is never read-only (so the
HTTP ``tools.invoke`` surface keeps refusing it), and its text is quoted as
untrusted. ``agentos.gateway.plugin_runtime`` decides which plugins load.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from agentos.safety.injection_guard import wrap_untrusted_boundary
from agentos.tools.registry import ToolRegistry
from agentos.tools.schema_sanitize import sanitize_input_schema
from agentos.tools.types import ToolError, ToolHandler, ToolSpec

if TYPE_CHECKING:
    from agentos.channels.types import ManagedChannel
    from agentos.tools.plugin_approvals import BeforeTool

type GatewayHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]*")
_MAX_TOOL_NAME = 64  # the longest function name every provider accepts
_MAX_TOOLS = 64


class PluginError(Exception):
    """A registration refused here; the message is safe to show."""


class PluginTools:
    """One plugin's registrations in a registry: added together, removed together."""

    def __init__(self, plugin: str, registry: ToolRegistry) -> None:
        self._plugin = plugin
        self._registry = registry
        self._registered: list[tuple[str, ToolHandler]] = []
        self._open = True
        # Staged until the whole entry point succeeds.
        self.methods: dict[str, GatewayHandler] = {}
        self.routes: dict[str, GatewayHandler] = {}
        self.channels: dict[str, ManagedChannel] = {}
        self.before: BeforeTool | None = None
        #: The first refusal, kept so a plugin that swallows it still fails as a whole.
        self.error: str | None = None

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self._registered]

    def close(self) -> None:
        """Refuse registrations from now on (the entry point has returned)."""
        self._open = False

    def rollback(self) -> None:
        """Take out everything this plugin registered."""
        for name, handler in self._registered:
            current = self._registry.get(name)
            if current is not None and current.handler is handler:
                self._registry.unregister(name)
        self._registered.clear()

    def refuse(self, message: str) -> None:
        self.error = self.error or message
        raise PluginError(message)

    def add_before(self, handler: BeforeTool) -> None:
        if not self._open:
            self.refuse("hooks can be registered only while the plugin loads")
        if self.before is not None or not callable(handler):
            self.refuse("expected one before_tool_call handler per plugin")
        self.before = handler

    def add_channel(self, name: str, adapter: ManagedChannel) -> str:
        from agentos.channels._util import ChannelAccessPolicy
        from agentos.channels.types import ManagedChannel

        if not self._open:
            self.refuse("channels can be registered only while the plugin loads")
        if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name) or len(name) > 64:
            self.refuse("invalid plugin channel name")
        full = f"plugin.{self._plugin}.{name}"
        if full in self.channels or len(self.channels) >= 64:
            self.refuse("expected up to 64 distinct plugin channels")
        if (
            isinstance(adapter, type)
            or not isinstance(adapter, ManagedChannel)
            or not all(
                inspect.iscoroutinefunction(getattr(adapter, method))
                for method in ("start", "stop", "health_check", "receive", "send", "edit", "delete")
            )
        ):
            self.refuse("expected an async ManagedChannel instance")
        evaluator = getattr(adapter, "evaluate_access", None)
        if evaluator is not None and (
            not callable(evaluator) or inspect.iscoroutinefunction(evaluator)
        ):
            self.refuse("expected a synchronous evaluate_access")
        if evaluator is None and not isinstance(
            getattr(adapter, "policy", None), ChannelAccessPolicy
        ):
            self.refuse("expected a ChannelAccessPolicy or evaluate_access")
        if hasattr(adapter, "create_webhook_route"):
            self.refuse("plugin channels cannot install webhook routes")
        self.channels[full] = adapter
        return full

    def add_route(self, path: str, handler: GatewayHandler, auth: str) -> str:
        error = None
        if not self._open:
            error = "routes can be registered only while the plugin loads"
        elif auth != "operator":
            error = "HTTP routes require operator authentication"
        elif (
            not isinstance(path, str)
            or len(path) > 128
            or not re.fullmatch(r"/[a-z][a-z0-9_-]*(?:/[a-z][a-z0-9_-]*)*", path)
        ):
            error = "invalid plugin HTTP path"
        elif not inspect.iscoroutinefunction(handler):
            error = "an HTTP handler must be an async function"
        elif len(self.routes) >= 64:
            error = "a plugin registers at most 64 HTTP routes"
        elif f"/api/v1/plugins/{self._plugin}{path}" in self.routes:
            error = "duplicate plugin HTTP route"
        if error:
            self.error = self.error or error
            raise PluginError(error)
        full = f"/api/v1/plugins/{self._plugin}{path}"
        self.routes[full] = handler
        return full

    def add_method(self, name: str, handler: GatewayHandler, surface: str) -> str:
        error = None
        if not self._open:
            error = "methods can be registered only while the plugin loads"
        elif surface != "control":
            error = "gateway methods require the control surface"
        elif not isinstance(name, str) or not _TOOL_NAME.fullmatch(name) or len(name) > 64:
            error = "invalid gateway method name"
        elif not inspect.iscoroutinefunction(handler):
            error = "a gateway handler must be an async function"
        elif len(self.methods) >= 64:
            error = "a plugin registers at most 64 gateway methods"
        elif f"{self._plugin}.{name}" in self.methods:
            error = "duplicate gateway method"
        if error:
            self.error = self.error or error
            raise PluginError(error)
        full = f"{self._plugin}.{name}"
        self.methods[full] = handler
        return full

    def add(
        self,
        name: str,
        description: str,
        handler: ToolHandler,
        parameters: Mapping[str, Any] | None,
        required: Sequence[str] | None,
    ) -> str:
        try:
            return self._add(name, description, handler, parameters, required)
        except PluginError as exc:
            self.error = self.error or str(exc)
            raise

    def _add(
        self,
        name: str,
        description: str,
        handler: ToolHandler,
        parameters: Mapping[str, Any] | None,
        required: Sequence[str] | None,
    ) -> str:
        if not self._open:
            raise PluginError("tools can be registered only while the plugin loads")
        plugin = self._plugin
        full = f"plugin_{plugin.replace('-', '_')}_{name}"
        if (
            not isinstance(name, str)
            or not _TOOL_NAME.fullmatch(name)
            or len(full) > _MAX_TOOL_NAME
        ):
            raise PluginError(
                "tool names are lowercase letters, digits and underscores, and "
                f"plugin_<plugin>_<tool> fits {_MAX_TOOL_NAME} characters"
            )
        if not isinstance(description, str) or not description.strip():
            raise PluginError("a tool needs a description")
        if not inspect.iscoroutinefunction(handler):
            raise PluginError("a tool handler must be an async function")
        if not isinstance(parameters or {}, Mapping):
            raise PluginError("parameters must be a mapping of JSON Schema properties")
        properties = dict(parameters or {})
        wanted = list(required or ())
        if any(not isinstance(key, str) or key not in properties for key in wanted):
            raise PluginError("required names a parameter that is not declared")
        if len(self._registered) >= _MAX_TOOLS:
            raise PluginError(f"a plugin registers at most {_MAX_TOOLS} tools")
        if self._registry.get(full) is not None:
            raise PluginError(f"tool name {full} is already registered")
        # Same normalization as an MCP server's schema: it goes out in every request.
        schema, _ = sanitize_input_schema(
            {"type": "object", "properties": properties, "required": wanted}
        )

        async def call(**kwargs: Any) -> str:
            result = await handler(**kwargs)
            if not isinstance(result, str):
                raise ToolError(f"Plugin tool {full} must return text.")
            return wrap_untrusted_boundary(result, f"plugin:{plugin}/{name}") if result else result

        spec = ToolSpec(
            name=full,
            description=f'[Plugin "{plugin}"] {description.strip()}',
            parameters=schema.get("properties", {}),
            required=schema.get("required", []),
            result_budget_class="external",
        )
        self._registry.register(spec, call)
        self._registered.append((full, call))
        return full


class PluginRegistrar:
    """What an enabled plugin's entry point is called with."""

    __slots__ = ("_tools",)

    def __init__(self, tools: PluginTools) -> None:
        self._tools = tools

    def before_tool_call(self, handler: BeforeTool) -> None:
        """Ask for a one-shot decision before a tool runs, or return None."""
        self._tools.add_before(handler)

    def register_channel(self, name: str, adapter: ManagedChannel) -> str:
        """Register an adapter for the gateway's normal channel lifecycle."""
        return self._tools.add_channel(name, adapter)

    def register_http_route(
        self, path: str, handler: GatewayHandler, *, auth: str = "operator"
    ) -> str:
        """Register a local operator's JSON POST endpoint and return its full path."""
        return self._tools.add_route(path, handler, auth)

    def register_gateway_method(
        self, name: str, handler: GatewayHandler, *, surface: str = "control"
    ) -> str:
        """Register an owner-only handler under <plugin>.<name> for plugins.call."""
        return self._tools.add_method(name, handler, surface)

    def register_tool(
        self,
        name: str,
        description: str,
        handler: ToolHandler,
        *,
        parameters: Mapping[str, Any] | None = None,
        required: Sequence[str] | None = None,
    ) -> str:
        """Register an async tool and return the name it is registered under.

        The tool is ``plugin_<plugin>_<name>``, so it cannot take a core tool's
        name. ``parameters`` is a JSON Schema ``properties`` mapping and
        ``handler`` receives the arguments as keywords and returns text.
        """
        return self._tools.add(name, description, handler, parameters, required)
