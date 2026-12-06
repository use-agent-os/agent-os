"""How a message joins a session that may be busy.

A send names a mode; what the task runtime is then asked to do depends on the
session's running turn and on who is sending:

* ``followup`` waits behind the running turn;
* ``collect`` merges into a queued message of the same standing;
* ``interrupt`` cancels what runs and queues the message;
* ``steer`` hands the message to the running turn at its next checkpoint,
  when that turn takes steering messages and the sender has the standing to
  join it. Otherwise it falls back: to ``interrupt``, or to ``followup`` when
  the sender is not the operator and the running turn is not of its standing.

The rules were written for the console's ``sessions.send`` RPC; they live here
so that every sender (RPC, tools) decides the same way.
"""

from __future__ import annotations

from typing import Any

#: ``steer_fallback`` of an explicit ``steer`` send that interrupted instead:
#: it carries attachments (they need a new turn's setup), or the session has
#: no running turn that takes steering messages (nothing runs, a turn still
#: starting, a coding-harness turn). ``operator_turn`` is the exception: the sender is not
#: the operator and the running turn has other standing than the sender's (the operator's,
#: or another ceiling), so the message queues behind it (``followup``).
STEER_FALLBACK_ATTACHMENTS = "attachments"
STEER_FALLBACK_NO_STEERABLE_TURN = "no_steerable_turn"
STEER_FALLBACK_OPERATOR_TURN = "operator_turn"


def steer_fallback_reason(
    task_runtime: Any,
    session_key: str,
    *,
    requested_mode: object,
    has_attachments: bool,
    sender: Any,
) -> str | None:
    """``None`` when a send joins the running turn as a steering message.

    A steering message is read under the running turn's authority. The operator's own
    connection (*sender*, a route envelope, carries an operator origin) steers any turn;
    any other sender only a turn of the same standing as its own
    (``TaskRuntime.running_turn_admits``: the rule for merging queued messages), never
    one the operator started, a goal or wake turn of the operator's, or a turn under
    another ceiling.

    Otherwise, for an explicit ``steer`` send, why it falls back to
    interrupt (a ``STEER_FALLBACK_*`` value); ``""`` for any other mode.
    A ``noMemoryCapture`` message does steer: the turn it joins then skips
    memory capture (``SteeringEvent.no_memory_capture``).
    """
    if requested_mode != "steer":
        return ""
    if has_attachments:
        return STEER_FALLBACK_ATTACHMENTS
    accepts = getattr(task_runtime, "accepts_steering", None)
    if not callable(accepts):
        return STEER_FALLBACK_NO_STEERABLE_TURN
    try:
        accepted = bool(accepts(session_key))
    except Exception:  # noqa: BLE001 - steering is an optimisation over interrupt
        accepted = False
    if not accepted:
        return STEER_FALLBACK_NO_STEERABLE_TURN
    if sender.runtime_state.operator_origin is None:
        admits = getattr(task_runtime, "running_turn_admits", None)
        if not callable(admits) or not admits(session_key, sender):
            return STEER_FALLBACK_OPERATOR_TURN
    return None


def resolve_runtime_mode(requested_mode: Any, steer_fallback: str | None) -> Any:
    """The mode to enqueue with, given :func:`steer_fallback_reason`'s answer.

    Any mode but ``steer`` is passed through as asked. ``steer`` stays
    ``steer`` when the running turn takes the message (*steer_fallback* is
    ``None``); with nothing to take it, it keeps its old meaning and replaces
    whatever runs (a coding-harness turn, a turn still starting) with this
    message. A sender that is not the operator must neither steer nor cancel
    the turn the operator started, so it waits its turn.
    """
    if requested_mode != "steer":
        return requested_mode
    if steer_fallback is None:
        return "steer"
    if steer_fallback == STEER_FALLBACK_OPERATOR_TURN:
        return "followup"
    return "interrupt"
