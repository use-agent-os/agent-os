"""``learning.preferences.*``: the owner's review of learned preferences.

The console reads and decides what :mod:`agentos.learning.preferences` noticed
(catalog preferences, novel behaviors, ordered workflows, corrections). Both
methods are the gateway owner's alone: a connection the gateway recognizes as
an agent's (token, process, exec window, unbound) is refused, and so is one
that proved no operator standing. A paired device reads with its session and
signs every change (``rpc.device_classes``).

Every change carries ``confirmed: true`` (the owner confirmed it in the UI)
and the ``revision`` of the view it was decided on; a state that changed in
between is refused under the file lock, before anything is written. There is
no free-text field: ``edit`` picks one of the item's fixed ``variants``, and a
workflow's skill draft is only ever returned for download, never installed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher

_d = get_dispatcher()

_ITEM_ACTIONS = frozenset({"accept", "dismiss", "revoke", "edit"})
_STATE_ACTIONS = frozenset({"enable", "disable", "clear"})
_UPDATE_KEYS = frozenset({"action", "id", "variant", "confirmed", "revision"})


def _learner() -> Any:
    from agentos.learning.preferences import PreferenceLearner

    return PreferenceLearner()


def _require_owner(ctx: RpcContext) -> None:
    access = ctx.access
    if (
        agent_binding(ctx) is not None
        or access.surface != ConnectionSurface.CONTROL
        or not getattr(access, "operator_via", None)
    ):
        raise RpcHandlerError(
            "learning.operator_required",
            "Preference learning is reviewed by the gateway's owner only: this connection "
            "has not proved it is the owner's.",
        )


def _invalid(message: str) -> RpcHandlerError:
    return RpcHandlerError("learning.invalid_params", message)


def _update_params(params: Any) -> tuple[str, str | None, str | None, str]:
    if not isinstance(params, dict):
        raise _invalid("params must be an object")
    unknown = sorted(set(params) - _UPDATE_KEYS)
    if unknown:
        raise _invalid(f"unknown field(s): {', '.join(unknown)}")
    action = params.get("action")
    # Type check first: an unhashable value (list, object) would make the
    # frozenset membership test raise TypeError instead of a clean refusal.
    if not isinstance(action, str) or action not in _ITEM_ACTIONS | _STATE_ACTIONS:
        choices = ", ".join(sorted(_ITEM_ACTIONS | _STATE_ACTIONS))
        raise _invalid(f"action must be one of: {choices}")
    if params.get("confirmed") is not True:
        raise RpcHandlerError(
            "learning.confirmation_required",
            "Every change to preference learning needs the owner's explicit confirmation "
            "(confirmed: true).",
        )
    revision = params.get("revision")
    if not isinstance(revision, str) or not revision:
        raise _invalid("revision (from learning.preferences.list) is required")
    item_id = params.get("id")
    variant = params.get("variant")
    if action in _ITEM_ACTIONS:
        if not isinstance(item_id, str) or not item_id:
            raise _invalid(f"{action} needs the item's id")
    elif item_id is not None:
        raise _invalid(f"{action} takes no id")
    if action == "edit":
        if not isinstance(variant, str) or not variant:
            raise _invalid("edit needs a variant from the item's variants")
    elif variant is not None:
        raise _invalid(f"{action} takes no variant")
    return action, item_id, variant, revision


def _apply(action: str, item_id: str | None, variant: str | None, revision: str) -> dict:
    from agentos.learning.preferences import PreferenceConflictError, PreferenceError

    learner = _learner()
    try:
        if action == "enable":
            learner.enable(expected_revision=revision)
        elif action == "disable":
            learner.disable(expected_revision=revision)
        elif action == "clear":
            learner.clear(expected_revision=revision)
        else:
            assert item_id is not None
            known = {i.id for i in learner.items()}
            if item_id not in known:
                raise RpcHandlerError("learning.not_found", f"No preference {item_id!r}.")
            if action == "accept" and not learner.is_enabled():
                raise RpcHandlerError(
                    "learning.disabled", "Preference learning is off; turn it on first."
                )
            if action == "edit":
                learner.edit(item_id, str(variant), expected_revision=revision)
            else:
                getattr(learner, action)(item_id, expected_revision=revision)
    except PreferenceConflictError as exc:
        raise RpcHandlerError("learning.stale_revision", str(exc)) from exc
    except PreferenceError as exc:
        raise _invalid(str(exc)) from exc
    view: dict = learner.view()
    return view


@_d.method("learning.preferences.list")
async def _handle_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Whether learning is on, its revision, suggestions, accepted items and declines."""
    _require_owner(ctx)
    view: dict[str, Any] = await asyncio.to_thread(lambda: _learner().view())
    return view


@_d.method("learning.preferences.update")
async def _handle_update(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Enable, disable, clear, or decide one item; returns the new view."""
    _require_owner(ctx)
    action, item_id, variant, revision = _update_params(params)
    # File lock and fsync: off the event loop.
    view: dict[str, Any] = await asyncio.to_thread(_apply, action, item_id, variant, revision)
    return view
