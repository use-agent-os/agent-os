"""Whether a setup proposal applies at once, decided at filing time by the gateway.

``propose_setup`` is called by the agent, but the answer here never comes from the agent:
it reads the :class:`~agentos.tools.types.ToolContext` the runtime built for the turn. A
proposal applies at once only when all of these hold:

1. the turn carries an :class:`~agentos.tools.types.OperatorOrigin`: the operator started it
   themself on a proved operator surface (desktop, console or CLI that proved the operator,
   or a direct message from a listed ``setup_approvers`` sender). The origin is recorded where
   the turn is admitted and is dropped from every turn the runtime derives (queued, wake,
   subagent, cron, goal continuation), so the envelope a turn runs in never decides this;
2. the session runs with unrestricted authority (:func:`~agentos.tools.authority.
   unrestricted_authority`): host exec without approval, no sandbox, no narrowing tool policy
   or ceiling. When that cannot be established the session counts as restricted;
3. ``[setup] auto_apply`` is ``"operator"`` or ``"all"``.

A proposal that must be decided in the console (``requiresConsole``: it widens session access
or changes the requesting agent's own access) is held to a stricter rule. With the default
``"operator"`` it always waits as a pending card (one click in the console or desktop app).
Only ``"all"`` applies it at once, and then only from a proved console, desktop or CLI turn,
never from a chat direct message. ``"never"`` turns every automatic apply off.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentos.tools.authority import unrestricted_authority
from agentos.tools.types import CallerKind, OperatorOrigin, ToolContext

#: Origin surface -> the caller kinds a turn from that surface can run in.
_SURFACE_CALLERS: dict[str, frozenset[CallerKind]] = {
    "console": frozenset({CallerKind.WEB}),
    "desktop": frozenset({CallerKind.WEB}),
    "cli": frozenset({CallerKind.CLI, CallerKind.WEB}),
    "channel_dm": frozenset({CallerKind.CHANNEL}),
}

#: Why a proposal waits, in fixed words the agent may pass on. Never built from input.
PENDING_REASONS: dict[str, str] = {
    "disabled": 'automatic apply is switched off ([setup] auto_apply = "never")',
    "no_context": "the gateway could not tell who started this turn",
    "not_operator": (
        "this request did not come straight from the gateway owner on a proved surface "
        "(a group chat, another agent, a scheduled or queued turn, or an unproved connection)"
    ),
    "caller_mismatch": "the turn does not match the gateway owner's surface it claims",
    "console_required": (
        "this change touches an agent's own access, routing or persona files, rewrites an "
        "existing agent's persona files, or widens session access, so it waits for one click "
        "in the console or desktop app"
    ),
    "restricted": "this session does not run with unrestricted authority",
}


@dataclass(frozen=True)
class AutoApplyDecision:
    """The outcome: apply at once, or wait for approval for the stable reason ``reason``."""

    apply: bool
    reason: str
    origin: OperatorOrigin | None = None
    #: Log-only detail of a ``restricted`` refusal (which rule failed); not shown to the agent.
    detail: str | None = None

    def pending_text(self) -> str:
        return PENDING_REASONS.get(self.reason, "it needs the gateway owner's approval")


def sandbox_enabled() -> bool:
    """Whether the process runs the sandbox. Unknown counts as on: unknown is restricted."""
    try:
        from agentos.sandbox.integration import get_runtime

        runtime = get_runtime()
        effective: Any = getattr(runtime, "effective", None) if runtime is not None else None
        return bool(getattr(effective, "sandbox_enabled", False))
    except Exception:  # noqa: BLE001 - cannot tell: treat the sandbox as on
        return True


def decide_auto_apply(
    ctx: ToolContext | None,
    *,
    mode: str,
    requires_console: bool,
    sandbox_on: bool | None = None,
) -> AutoApplyDecision:
    """Apply *ctx*'s proposal at once, or say why it waits. See the module docstring."""
    if mode not in ("operator", "all"):
        return AutoApplyDecision(False, "disabled")
    if ctx is None:
        return AutoApplyDecision(False, "no_context")
    origin = ctx.operator_origin
    if origin is None:
        return AutoApplyDecision(False, "not_operator")
    if ctx.caller_kind not in _SURFACE_CALLERS.get(origin.surface, frozenset()):
        return AutoApplyDecision(False, "caller_mismatch", origin)
    if requires_console and (mode != "all" or origin.surface == "channel_dm"):
        return AutoApplyDecision(False, "console_required", origin)
    why = unrestricted_authority(
        ctx, sandbox_enabled=sandbox_enabled() if sandbox_on is None else sandbox_on
    )
    if why is not None:
        return AutoApplyDecision(False, "restricted", origin, detail=why)
    return AutoApplyDecision(True, "operator", origin)


__all__ = ["PENDING_REASONS", "AutoApplyDecision", "decide_auto_apply", "sandbox_enabled"]
