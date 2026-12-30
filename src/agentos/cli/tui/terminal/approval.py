"""Approval prompt handling for TUI and chat turns."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from agentos.cli.tui.terminal.prompt import prompt_approval
from agentos.cli.ui import console, notice_panel
from agentos.engine.commands import Surface

#: Shown instead of a prompt when the gateway's row for an approval cannot be read.
GATEWAY_ROW_UNREADABLE = (
    "Could not read this approval from the gateway; answer it in the web console's Approvals."
)
#: Shown instead of a prompt for an approval another session raised.
OTHER_SESSIONS_APPROVAL = (
    "This approval belongs to another session; answer it in the web console's Approvals."
)
#: Shown instead of a prompt for a row that names no session, when this turn's
#: own tool call is not the one waiting on it.
NOT_ANSWERABLE_HERE = (
    "This approval cannot be answered here; answer it in the web console's Approvals."
)


def _belongs_to(row: dict[str, Any], session_key: str) -> bool:
    """Whether *row* was raised in *session_key* or a session under it (its audience)."""
    from agentos.session.keys import canonicalize_session_key

    mine = canonicalize_session_key(session_key)
    keys = [row.get("sessionKey"), *(row.get("audienceSessionKeys") or [])]
    return any(isinstance(k, str) and k and canonicalize_session_key(k) == mine for k in keys)


def _names_no_session(row: dict[str, Any]) -> bool:
    """Whether *row* records no requesting session (and so no audience) at all."""
    keys = [row.get("sessionKey"), *(row.get("audienceSessionKeys") or [])]
    return not any(isinstance(k, str) and k for k in keys)


def _notice(text: str, live: Any) -> None:
    live.stop()
    try:
        console.print()
        console.print(f"[yellow]{text}[/yellow]")
    finally:
        live.start()


async def _gateway_row(
    resolver: Callable[..., Awaitable[Any]], approval_id: str
) -> tuple[bool, dict[str, Any] | None]:
    """Whether *resolver* is a gateway client's, and the pending row as it shows it.

    The row is ``None`` when the lookup fails or the gateway does not list the id.
    """
    read = getattr(getattr(resolver, "__self__", None), "pending_approval", None)
    if not callable(read):
        return False, None
    try:
        row = await read(approval_id)
    except Exception:
        return True, None
    return True, row if isinstance(row, dict) else None


async def maybe_handle_approval(
    result: Any,
    live: Any,
    resolver: Callable[..., Awaitable[Any]],
    elevated_state: dict[str, str | None] | None = None,
    *,
    surface: Surface = Surface.CLI_GATEWAY,
    session_key: str | None = None,
    tool_name: str | None = None,
) -> None:
    """Prompt for approval or render a blocking notice for a tool result.

    With a gateway client, the prompt is the gateway's row for the id, and
    only one raised in *session_key* (or a session under it) is asked. A row
    that names no session is asked only as the approval this turn's own
    *tool_name* call is waiting on (the row's tool is that tool, and its gate
    raised the row); it is never called another session's.
    """
    payload: dict[str, Any]
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
        except (ValueError, TypeError):
            return
        if not isinstance(parsed, dict):
            return
        payload = parsed
    elif isinstance(result, dict):
        payload = result
    else:
        return

    if payload.get("status") == "blocked":
        live.stop()
        try:
            console.print()
            console.print(
                notice_panel(
                    str(payload.get("message", "")),
                    kind="block",
                    command=str(payload.get("command", "")).strip() or None,
                )
            )
        finally:
            live.start()
        return

    status = str(payload.get("status") or "")
    if status not in {"approval_required", "approval_pending"}:
        return
    approval_id = payload.get("approval_id")
    if not isinstance(approval_id, str) or not approval_id:
        return
    command = str(payload.get("command", "")).strip()
    warning = str(payload.get("warning") or payload.get("message") or "").strip()
    via_gateway, shown = await _gateway_row(resolver, approval_id)
    if via_gateway and shown is None:
        # No row to check the tool result's words against: ask nothing on them.
        _notice(GATEWAY_ROW_UNREADABLE, live)
        return
    # Only a tool's own gate words a warning; a requester's text is not one.
    gate = shown is not None and shown.get("warningSource") == "gate"
    if shown is not None and session_key and _names_no_session(shown):
        # Whose it is is unknown: only this turn's own call to the row's tool asks
        # it, and only when that tool's gate raised it, not a caller of the RPC.
        if not gate or not tool_name or shown.get("toolName") != tool_name:
            _notice(NOT_ANSWERABLE_HERE, live)
            return
    elif shown is not None and session_key and not _belongs_to(shown, session_key):
        # A tool result in this chat named another session's prompt.
        _notice(OTHER_SESSIONS_APPROVAL, live)
        return
    if shown is not None:
        # The gateway's row decides: its warning only from a gate, and its
        # command is what an approval runs, whatever the tool result says.
        warning = str(shown.get("warning") or "").strip() if gate else ""
        command = str(shown.get("command") or "").strip()

    live.stop()
    try:
        console.print()
        console.print(
            notice_panel(
                warning,
                kind="warn",
                title="Approval pending" if status == "approval_pending" else "Approval required",
                command=command or "(not shown)",
            )
        )
        console.print(
            "[dim]  [bold]o[/bold]nce    allow this call only[/dim]\n"
            "[dim]  [bold]a[/bold]lways  allow this intent for the session[/dim]\n"
            "[dim]  [bold]b[/bold]ypass  approve + skip future approvals "
            "(sensitive paths still blocked)[/dim]\n"
            "[dim]  [bold]d[/bold]eny    reject[/dim]"
        )
        answer = await prompt_approval("Decision [o/a/b/d]: ", surface=surface)

        flip_to_bypass = False
        if answer in ("b", "bypass"):
            approved, allow_always, label = True, True, "Approved + bypass mode"
            flip_to_bypass = True
        elif answer in ("a", "always"):
            approved, allow_always, label = True, True, "Always approved"
        elif answer in ("o", "y", "yes", "once", ""):
            approved, allow_always, label = True, False, "Approved (once)"
        else:
            approved, allow_always, label = False, False, "Denied"

        try:
            await resolver(approval_id, approved, allow_always=allow_always)
            color = "green" if approved else "red"
            if flip_to_bypass:
                if elevated_state is not None:
                    elevated_state["mode"] = "bypass"
                suffix = (
                    " — session now in [red]bypass[/red] mode. "
                    "Sensitive paths still blocked. Use /elevated off to revert."
                )
            elif allow_always:
                suffix = " — future similar intents auto-approve."
            else:
                suffix = ""
            console.print(f"[{color}]{label}[/{color}]{suffix}")
        except Exception as exc:  # pragma: no cover - RPC/queue transport errors
            console.print(f"[red]Failed to resolve approval:[/red] {exc}")
    finally:
        live.start()
