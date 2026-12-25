"""One-use plugin prompts for admitted calls, after policy and argument rewriting."""

from __future__ import annotations

import copy
import inspect
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentos.gateway.approval_queue import get_approval_queue
from agentos.tools.batch_slot import wait_outside_tool_slot
from agentos.tools.types import CallerKind, InteractionMode, SafeToolError, ToolContext

type Decision = dict[str, Any] | None
type BeforeTool = Callable[[str, dict[str, Any]], Decision | Awaitable[Decision]]


class _Prompt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=512)
    severity: Literal["info", "warning", "critical"] = "warning"
    allowed_decisions: list[Literal["approve", "deny"]] = Field(
        default=["approve", "deny"], min_length=1, max_length=2
    )
    timeout_ms: int = Field(default=300_000, ge=1, le=600_000)


async def check_plugin_approvals(
    hooks: dict[str, BeforeTool], tool: str, arguments: dict[str, Any], ctx: ToolContext | None
) -> None:
    for plugin, hook in tuple(hooks.items()):
        try:
            decision = hook(tool, copy.deepcopy(arguments))
            if inspect.isawaitable(decision):
                decision = await decision
            if decision is None:
                continue
            if not isinstance(decision, dict) or set(decision) != {"require_approval"}:
                raise ValueError
            prompt = _Prompt.model_validate(decision["require_approval"])
        except (Exception, SystemExit):
            raise SafeToolError(f"Plugin {plugin} failed to check this call.") from None
        if ctx is None or ctx.interaction_mode != InteractionMode.INTERACTIVE:
            raise SafeToolError(f"Plugin {plugin} requires an interactive approval.")
        if ctx.caller_kind in {CallerKind.CLI, CallerKind.CHANNEL}:
            raise SafeToolError(
                f"Plugin {plugin} needs approval. Retry in the web or desktop console."
            )
        if set(prompt.allowed_decisions) != {"approve", "deny"}:
            raise SafeToolError(f"Plugin {plugin} must allow both approval and denial.")
        queue = get_approval_queue()
        if queue.get_settings().mode == "auto-deny":
            raise SafeToolError("Plugin approval denied by settings.")
        timeout = prompt.timeout_ms / 1000
        approval_id = queue.request(
            "plugin",
            {
                "source": "plugin_hook",
                "pluginId": plugin,
                "toolName": tool,
                "sessionKey": ctx.session_key or "",
                "agent": ctx.agent_id,
                "displayTitle": f"{plugin} · {tool}: {prompt.title}",
                "warning": prompt.description,
                "permissions": prompt.model_dump(),
            },
            ttl=timeout,
        )
        try:
            approved = await wait_outside_tool_slot(
                queue.wait(approval_id, timeout=timeout), pause_timeout=True
            )
            if not approved:
                raise SafeToolError(f"Plugin {plugin} approval denied or expired.")
            queue.consume(approval_id)
        finally:
            if not queue.get(approval_id).resolved:
                queue.resolve(approval_id, False, decision="cancelled")
