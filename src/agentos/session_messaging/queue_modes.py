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

A message from *another session* (``sessions_send``, ``subagents steer``) has
three modes of its own, decided by :func:`decide_mode`:

* ``followup`` waits behind the running turn and what is queued;
* ``steer`` joins the running turn at its next checkpoint;
* ``preempt`` stops the running turn, and only that one, and runs next: what
  other senders queued keeps its place.

``steer`` and ``preempt`` drive a turn someone else started, so they need more
than being allowed to send: ``[session_access] control`` (:class:`Control`),
a running turn that is not a person's own, and standing over it. A send
that lacks any of these is not refused: it becomes a ``followup`` and says
why. Stopping a turn without sending anything (:func:`decide_cancel`) is
refused instead. The console's ``interrupt`` is not offered to sessions: it
cancels everything queued, other senders' messages included.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .envelope import FOLLOWUP, PREEMPT, STEER

__all__ = [
    "FOLLOWUP",
    "PREEMPT",
    "STEER",
    "Control",
    "RunningTurn",
    "decide_cancel",
    "decide_mode",
    "explain",
    "resolve_runtime_mode",
    "steer_fallback_reason",
]

#: Why a send was not given the mode it asked for (``mode_reason``).
REASON_IDLE = "no_running_turn"
REASON_NOT_ALLOWED = "control_not_allowed"
REASON_OWNER_TURN = "operator_turn"
REASON_NOT_STEERABLE = "no_steerable_turn"
REASON_NOT_COVERED = "authority_not_covered"
REASON_NO_STANDING = "no_standing"
#: Set by the task runtime (``TaskHandle.mode_reason``), not decided here.
REASON_TURN_CHANGED = "running_turn_changed"

_EXPLAINED = {
    REASON_IDLE: "no turn is running there",
    REASON_NOT_ALLOWED: "[session_access] control does not let this session drive that one",
    REASON_OWNER_TURN: "the running turn is a person's own (typed, sent in a chat, or "
    "scheduled), not one a session or the runtime started",
    REASON_NOT_STEERABLE: "the running turn takes no steering messages (it is still starting, "
    "or it is a coding-harness turn)",
    REASON_NOT_COVERED: "the running turn may do more than this session, and a steering message "
    "would be acted on with its authority",
    REASON_NO_STANDING: "this session neither started that session nor shares the running "
    "turn's authority",
    REASON_TURN_CHANGED: "the turn this message was to stop had ended, or was not the one "
    "running there, when it was queued; nothing else was stopped in its place",
}


def explain(reason: str | None) -> str:
    """*reason* in words for the calling agent (``""`` for none or an unknown one)."""
    return _EXPLAINED.get(reason or "", "")


@dataclass(frozen=True, slots=True)
class Control:
    """What ``[session_access]`` says of one sender driving one session."""

    #: ``control`` lets the sender steer, preempt or cancel there.
    allowed: bool
    #: The sender's session spawned the target, at any depth.
    ancestor: bool = False
    #: The sender may steer there and nothing more: a peer of the same spawn
    #: group. Stopping a peer's turn is its parent's to do.
    steer_only: bool = False
    #: Why not, in words; ``None`` when allowed.
    denial: str | None = None


@dataclass(frozen=True, slots=True)
class RunningTurn:
    """The turn holding a session, as one sender stands to it. The runtime fills it in."""

    task_id: str
    #: It takes steering messages (an agent turn past its start).
    steerable: bool = False
    #: A person's own turn: its input is not derived (not another session's
    #: message, a subagent's task, a wake or other text the runtime queued).
    #: Typed on a console, sent in a chat channel or through the API, or
    #: scheduled. Nobody drives it.
    owner_turn: bool = False
    #: The sender's authority covers the turn's (``tools.authority.authority_covers``).
    covered: bool = False
    #: The turn runs under the very ceiling the sender has.
    same_standing: bool = False


def _drive_refusal(turn: RunningTurn | None, control: Control) -> str | None:
    if turn is None:
        return REASON_IDLE
    if not control.allowed:
        return REASON_NOT_ALLOWED
    if turn.owner_turn:
        return REASON_OWNER_TURN
    return None


def decide_mode(
    requested: str, turn: RunningTurn | None, control: Control
) -> tuple[str, str | None]:
    """The mode a message between sessions is sent with, and why it is not *requested*.

    ``(applied, reason)``: *reason* is ``None`` when the send gets the mode it
    asked for. A session with no running turn takes any message as its next
    turn, so ``steer`` and ``preempt`` are ``followup`` there.
    """
    if requested == FOLLOWUP:
        return FOLLOWUP, None
    if requested not in (STEER, PREEMPT):
        raise ValueError(
            f"mode must be one of followup, steer, preempt (got {requested!r}); "
            "interrupt is the console's"
        )
    refusal = _drive_refusal(turn, control)
    if refusal is not None or turn is None:
        return FOLLOWUP, refusal
    if requested == STEER:
        if not turn.steerable:
            return FOLLOWUP, REASON_NOT_STEERABLE
        if not turn.covered:
            return FOLLOWUP, REASON_NOT_COVERED
        return STEER, None
    if control.steer_only or not (control.ancestor or turn.same_standing):
        return FOLLOWUP, REASON_NO_STANDING
    return PREEMPT, None


def decide_cancel(turn: RunningTurn | None, control: Control) -> str | None:
    """Why the sender may not stop the running turn; ``None`` when it may.

    The rule of ``preempt``. Nothing is sent, so there is nothing to fall back
    to: the caller refuses.
    """
    refusal = _drive_refusal(turn, control)
    if refusal is not None or turn is None:
        return refusal
    if control.steer_only or not (control.ancestor or turn.same_standing):
        return REASON_NO_STANDING
    return None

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
