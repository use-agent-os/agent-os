"""ToolRegistry + @tool decorator."""

from __future__ import annotations

import copy
import functools
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import structlog

from agentos.provider.types import ToolDefinition, ToolInputSchema
from agentos.tools import visibility as visibility_policy
from agentos.tools.policy_runtime import ToolSurfaceCapabilities
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    RegisteredTool,
    ToolConcurrency,
    ToolConcurrencyKey,
    ToolContext,
    ToolHandler,
    ToolSpec,
)

if TYPE_CHECKING:
    from agentos.tools.plugin_approvals import BeforeTool

log = structlog.get_logger(__name__)

ToolProfile = visibility_policy.ToolProfile
resolve_profile = visibility_policy.resolve_profile


class ToolRegistry:
    """Central registry for all tools."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self.plugin_hooks: dict[str, BeforeTool] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        if spec.name in self._tools:
            log.warning("registry.tool_overwrite", name=spec.name, source="tools")
        self._tools[spec.name] = RegisteredTool(spec=spec, handler=handler)

    def get(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def list_names(self) -> list[str]:
        return list(self._tools.keys())

    def unregister(self, name: str) -> bool:
        """Remove a tool by name. Returns True if it existed."""
        return self._tools.pop(name, None) is not None

    def all_tools(self) -> list[RegisteredTool]:
        return list(self._tools.values())

    def _iter_visible_tools(
        self,
        ctx: ToolContext | None = None,
        *,
        sort: bool = False,
    ) -> list[RegisteredTool]:
        return visibility_policy.visible_registered_tools(self._tools.values(), ctx, sort=sort)

    def _is_visible(self, rt: RegisteredTool, ctx: ToolContext | None = None) -> bool:
        return visibility_policy.is_tool_visible(rt, ctx)

    def _default_context(self) -> ToolContext:
        return visibility_policy.default_tool_context()

    def _context_for_profile(self, profile: str | None) -> ToolContext:
        return visibility_policy.tool_context_for_profile(profile)

    def _effective_context(
        self,
        session_key: str | None = None,
        agent_id: str | None = None,
        caller_kind: CallerKind | str | None = None,
        interaction_mode: InteractionMode | str | None = None,
        tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    ) -> ToolContext:
        return visibility_policy.effective_tool_context(
            session_key=session_key,
            agent_id=agent_id,
            caller_kind=caller_kind,
            interaction_mode=interaction_mode,
            tool_surface_capabilities=tool_surface_capabilities,
        )

    @staticmethod
    def _schema_for(rt: RegisteredTool) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": rt.spec.parameters,
            "required": rt.spec.required,
        }

    @staticmethod
    def _parameters_for(rt: RegisteredTool, ctx: ToolContext) -> dict[str, Any]:
        raw_parameters = rt.spec.parameters
        if raw_parameters.get("type") == "object" and isinstance(
            raw_parameters.get("properties"), Mapping
        ):
            raw_parameters = raw_parameters["properties"]
        parameters = copy.deepcopy(raw_parameters)
        if rt.spec.name != "router_control":
            return parameters
        router_cfg = getattr(ctx, "router_control_config", None)
        if router_cfg is None:
            return parameters
        try:
            from agentos.router_control import build_router_control_targets

            target_ids = [
                target.target_id
                for target in build_router_control_targets(router_cfg)
                if target.target_type == "tier"
            ]
        except Exception:  # noqa: BLE001 - schema enrichment must not hide the tool
            return parameters
        if target_ids and "target_id" in parameters:
            parameters["target_id"]["enum"] = target_ids
        return parameters

    @staticmethod
    def _description_for(rt: RegisteredTool, ctx: ToolContext) -> str:
        description = rt.spec.description
        scratch_dir = getattr(ctx, "scratch_dir", None)
        if scratch_dir and rt.spec.name in {
            "exec_command",
            "write_file",
            "edit_file",
            "apply_patch",
            "execute_code",
        }:
            description = (
                f"{description} For temporary scripts, logs, debug output, and "
                f"candidate patches, use the configured scratch directory: {scratch_dir}."
            )
        if rt.spec.name == "browser":
            # Which browser the session drives (visible-and-attached vs headless)
            # changes when this tool is the right choice, and only the runtime
            # knows which one is active.
            try:
                from agentos.tools.builtin.browser import browser_mode_hint

                hint = browser_mode_hint()
            except Exception:  # noqa: BLE001 - schema enrichment must not hide the tool
                hint = ""
            if hint:
                description = f"{description} {hint}"
        return description

    def definition_for(
        self,
        rt: RegisteredTool,
        ctx: ToolContext | None = None,
        *,
        description: str | None = None,
    ) -> ToolDefinition:
        """Build the provider-facing definition of one registered tool."""
        active_ctx = ctx if ctx is not None else self._default_context()
        return ToolDefinition(
            name=rt.spec.name,
            description=(
                description if description is not None else self._description_for(rt, active_ctx)
            ),
            input_schema=ToolInputSchema(
                type="object",
                properties=self._parameters_for(rt, active_ctx),
                required=rt.spec.required,
            ),
            execution_timeout_seconds=rt.spec.execution_timeout_seconds,
            execution_timeout_argument=rt.spec.execution_timeout_argument,
            execution_timeout_padding=rt.spec.execution_timeout_padding,
        )

    def to_tool_definitions(self, ctx: ToolContext | None = None) -> list[ToolDefinition]:
        """Export tools as MCP-compatible ToolDefinition list.

        When *ctx* is provided, configured allow/deny policy and runtime
        capability determine visibility.

        When *ctx* is None, all tools are returned (backward compat for tests).

        This is every tool the context may use, deferred or not. What one
        provider request actually carries is :meth:`request_tool_definitions`.
        """
        active_ctx = ctx if ctx is not None else self._default_context()
        return [
            self.definition_for(rt, active_ctx)
            for rt in self._iter_visible_tools(active_ctx, sort=True)
        ]

    def deferred_tools(self, ctx: ToolContext | None = None) -> list[RegisteredTool]:
        """Tools *ctx* may use that a request leaves out until ``tool_search`` loads them.

        A tool is deferred when its spec sets ``defer_loading``, the context's
        policy lets it be seen, and nobody asked for it by name. A surface
        narrowed by an allowlist (an agent's ``tools.allow`` or profile, a cron
        job's surface) defers nothing: every tool on it was put there on
        purpose, and such a surface is already small. A tool surfaced for this
        call is loaded up front for the same reason. With ``tool_search``
        unregistered or denied there is no way to load anything, so nothing is
        deferred. Sorted by name, so the catalog ``tool_search`` describes is
        stable for the life of a session.
        """
        from agentos.tools.deferred import TOOL_SEARCH_NAME

        active_ctx = ctx if ctx is not None else self._default_context()
        if (
            TOOL_SEARCH_NAME not in self._tools
            or TOOL_SEARCH_NAME in active_ctx.denied_tools
            or active_ctx.allowed_tools is not None
        ):
            return []
        surfaced = active_ctx.surfaced_tools or set()
        return [
            rt
            for rt in self._iter_visible_tools(active_ctx, sort=True)
            if rt.spec.defer_loading and rt.spec.name not in surfaced
        ]

    def request_tool_definitions(
        self,
        ctx: ToolContext | None = None,
        *,
        loaded: Sequence[str] = (),
        defer_loading: bool = True,
    ) -> list[ToolDefinition]:
        """The tool list one provider request carries.

        Always-loaded tools come first, sorted by name; ``tool_search`` is among
        them whenever something is deferred. Deferred tools the session has
        loaded follow in the order they were loaded, which is also the order
        ``tool_search`` appends them mid-turn — so a load extends the list
        rather than reshuffling it, and the next turn sends the same prefix.

        ``defer_loading=False`` (or nothing to defer) returns
        :meth:`to_tool_definitions` minus ``tool_search``, which has nothing to
        offer then even if an allowlist wildcard made it visible.
        """
        from agentos.tools.deferred import TOOL_SEARCH_NAME, render_tool_search_description

        active_ctx = ctx if ctx is not None else self._default_context()
        deferred = (
            {rt.spec.name: rt for rt in self.deferred_tools(active_ctx)} if defer_loading else {}
        )
        if not deferred:
            return [
                definition
                for definition in self.to_tool_definitions(active_ctx)
                if definition.name != TOOL_SEARCH_NAME
            ]

        search_rt = self._tools[TOOL_SEARCH_NAME]
        upfront = [
            rt
            for rt in self._iter_visible_tools(active_ctx)
            if rt.spec.name not in deferred and rt.spec.name != TOOL_SEARCH_NAME
        ]
        upfront.append(search_rt)
        upfront.sort(key=lambda rt: rt.spec.name)
        definitions = [
            self.definition_for(
                rt,
                active_ctx,
                description=(
                    render_tool_search_description(search_rt, list(deferred.values()))
                    if rt is search_rt
                    else None
                ),
            )
            for rt in upfront
        ]
        seen: set[str] = set()
        for name in loaded:
            rt = deferred.get(name)
            if rt is None or name in seen:
                continue
            seen.add(name)
            definitions.append(self.definition_for(rt, active_ctx))
        return definitions

    async def list_tools(
        self,
        profile: str | None = None,
        *,
        session_key: str | None = None,
        agent_id: str | None = None,
        caller_kind: CallerKind | str | None = None,
        interaction_mode: InteractionMode | str | None = None,
        tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    ) -> list[dict[str, Any]]:
        has_runtime_context = any(
            value is not None for value in (session_key, agent_id, caller_kind, interaction_mode)
        )
        if has_runtime_context:
            ctx = self._effective_context(
                session_key=session_key,
                agent_id=agent_id,
                caller_kind=caller_kind,
                interaction_mode=interaction_mode,
                tool_surface_capabilities=tool_surface_capabilities,
            )
        else:
            ctx = self._context_for_profile(profile)
        return [
            {
                "name": rt.spec.name,
                "description": self._description_for(rt, ctx),
                "schema": {
                    "type": "object",
                    "properties": self._parameters_for(rt, ctx),
                    "required": rt.spec.required,
                },
                "source": "plugin" if "." in rt.spec.name else "builtin",
                "enabled": True,
            }
            for rt in self._iter_visible_tools(ctx, sort=True)
        ]

    async def effective_tools(
        self,
        session_key: str | None = None,
        agent_id: str | None = None,
        caller_kind: CallerKind | str | None = None,
        interaction_mode: InteractionMode | str | None = None,
        tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    ) -> list[dict[str, Any]]:
        ctx = self._effective_context(
            session_key=session_key,
            agent_id=agent_id,
            caller_kind=caller_kind,
            interaction_mode=interaction_mode,
            tool_surface_capabilities=tool_surface_capabilities,
        )
        return [
            {
                "name": rt.spec.name,
                "description": self._description_for(rt, ctx),
                "schema": {
                    "type": "object",
                    "properties": self._parameters_for(rt, ctx),
                    "required": rt.spec.required,
                },
            }
            for rt in self._iter_visible_tools(ctx, sort=True)
        ]


# Global default registry
_default_registry = ToolRegistry()


def get_default_registry() -> ToolRegistry:
    return _default_registry


def _tool_rpc_params(params: Mapping[str, Any] | None) -> Mapping[str, Any]:
    from agentos.tools.rpc_payload import tool_rpc_params

    return tool_rpc_params(params)


def _tool_surface_capabilities_for_runtime(
    *,
    tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    session_manager: object | None = None,
    task_runtime: object | None = None,
    scheduler: object | None = None,
    gateway_config: object | None = None,
    channel_manager: object | None = None,
    originating_envelope: object | None = None,
) -> ToolSurfaceCapabilities:
    from agentos.tools.rpc_payload import tool_surface_capabilities_for_runtime

    return tool_surface_capabilities_for_runtime(
        tool_surface_capabilities=tool_surface_capabilities,
        session_manager=session_manager,
        task_runtime=task_runtime,
        scheduler=scheduler,
        gateway_config=gateway_config,
        channel_manager=channel_manager,
        originating_envelope=originating_envelope,
    )


async def tools_catalog_payload(
    params: Mapping[str, Any] | None,
    *,
    tool_registry: ToolRegistry | None = None,
    tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    session_manager: object | None = None,
    task_runtime: object | None = None,
    scheduler: object | None = None,
    gateway_config: object | None = None,
    channel_manager: object | None = None,
    originating_envelope: object | None = None,
) -> dict[str, list[dict[str, Any]]]:
    from agentos.tools.rpc_payload import tools_catalog_payload as build_payload

    return await build_payload(
        params,
        tool_registry=tool_registry,
        tool_surface_capabilities=tool_surface_capabilities,
        session_manager=session_manager,
        task_runtime=task_runtime,
        scheduler=scheduler,
        gateway_config=gateway_config,
        channel_manager=channel_manager,
        originating_envelope=originating_envelope,
    )


async def tools_effective_payload(
    params: Mapping[str, Any] | None,
    *,
    tool_registry: ToolRegistry | None = None,
    tool_surface_capabilities: ToolSurfaceCapabilities | None = None,
    session_manager: object | None = None,
    task_runtime: object | None = None,
    scheduler: object | None = None,
    gateway_config: object | None = None,
    channel_manager: object | None = None,
    originating_envelope: object | None = None,
) -> dict[str, list[dict[str, Any]]]:
    from agentos.tools.rpc_payload import tools_effective_payload as build_payload

    return await build_payload(
        params,
        tool_registry=tool_registry,
        tool_surface_capabilities=tool_surface_capabilities,
        session_manager=session_manager,
        task_runtime=task_runtime,
        scheduler=scheduler,
        gateway_config=gateway_config,
        channel_manager=channel_manager,
        originating_envelope=originating_envelope,
    )


def tool(
    name: str,
    description: str,
    params: dict[str, Any] | None = None,
    required: list[str] | None = None,
    exposed_by_default: bool = True,
    execution_timeout_seconds: float | None = None,
    execution_timeout_argument: str | None = None,
    execution_timeout_padding: float = 0.0,
    result_budget_class: str | None = None,
    defer_loading: bool = False,
    registry: ToolRegistry | None = None,
    concurrency: ToolConcurrency = "exclusive",
    concurrency_key: ToolConcurrencyKey | None = None,
    read_only: bool = False,
    requires_approval: bool = False,
    early_approval: bool = False,
) -> Any:
    """Decorator to register an async function as a tool.

    ``defer_loading=True`` keeps the tool out of provider requests until the
    model loads it with ``tool_search`` (see :mod:`agentos.tools.deferred`).

    Usage::

        @tool(name="read_file", description="Read a file", params={...}, required=["path"])
        async def read_file(path: str) -> str: ...
    """

    def decorator(fn: ToolHandler) -> ToolHandler:
        spec = ToolSpec(
            name=name,
            description=description,
            parameters=params or {},
            required=required or [],
            exposed_by_default=exposed_by_default,
            execution_timeout_seconds=execution_timeout_seconds,
            execution_timeout_argument=execution_timeout_argument,
            execution_timeout_padding=execution_timeout_padding,
            defer_loading=defer_loading,
            result_budget_class=result_budget_class,
            concurrency=concurrency,
            concurrency_key=concurrency_key,
            read_only=read_only,
            requires_approval=requires_approval,
            early_approval=early_approval,
        )
        target = registry if registry is not None else _default_registry
        target.register(spec, fn)

        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> str:
            return await fn(*args, **kwargs)

        return wrapper

    return decorator
