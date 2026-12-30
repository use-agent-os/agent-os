"""Attempts of a spawned child run (subagent / ACP harness).

Every spawned child gets an attempt record on its session row's ``origin``
(:data:`ATTEMPT_ORIGIN_KEY`): a fresh ``id``, its ``number`` (1 for the first
spawn), the session that started the chain (``root``) and, for a retry, the
session it retries (``retry_of``). ``sessions_spawn(retry_of=...)`` starts the
next attempt in a new child session and marks the previous one superseded
(``superseded_by``); from then on only the new attempt reports to the parent.
A completion that still arrives from the superseded attempt (a run that ended
late, or its stop) is logged and ignored (:func:`stale_attempt`).

Completions carry a normalized ``outcome``: ``succeeded`` when the child did
the work -- even when what it found is bad news -- and ``failed`` when it
could not (it failed, timed out, was stopped or cut off). A completion
written before this field existed derives it from its ``status``
(:func:`completion_outcome`).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

#: ``origin`` key of a child session's attempt record.
ATTEMPT_ORIGIN_KEY = "attempt"
#: Envelope metadata key carrying the attempt id into each run of the child.
ATTEMPT_METADATA_KEY = "attempt_id"
#: Default ``[subagents] max_retries``: retries after the first attempt.
DEFAULT_MAX_RETRIES = 3

#: Refusal codes (the tool error starts with one of these).
RETRY_LIMIT_REACHED = "RETRY_LIMIT_REACHED"
RETRY_REFUSED = "RETRY_REFUSED"

#: Attempt ids superseded in this process: the fence still holds when a
#: whole-row write raced the persisted ``superseded_by`` mark away. After a
#: restart the retry's own row says it (:func:`retried_by`).
_SUPERSEDED: set[str] = set()
_SUPERSEDED_MAX = 4096

OUTCOME_SUCCEEDED = "succeeded"
OUTCOME_FAILED = "failed"
OUTCOMES = frozenset({OUTCOME_SUCCEEDED, OUTCOME_FAILED})


def attempt_of(origin: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The attempt record of a child session's *origin*, ``None`` before attempts."""
    if not isinstance(origin, Mapping):
        return None
    record = origin.get(ATTEMPT_ORIGIN_KEY)
    if not isinstance(record, Mapping):
        return None
    attempt_id = record.get("id")
    if not isinstance(attempt_id, str) or not attempt_id:
        return None
    return dict(record)


def attempt_number(origin: Mapping[str, Any] | None) -> int:
    """The attempt number of a child session (``1`` for a row without a record)."""
    record = attempt_of(origin)
    number = record.get("number") if record is not None else None
    if isinstance(number, int) and not isinstance(number, bool) and number >= 1:
        return number
    return 1


def first_attempt(*, requester: str | None = None) -> dict[str, Any]:
    """The attempt record of a fresh spawn."""
    record: dict[str, Any] = {"id": uuid.uuid4().hex, "number": 1}
    if requester:
        record["requester"] = requester
    return record


def next_attempt(
    previous_key: str,
    previous_origin: Mapping[str, Any] | None,
    *,
    requester: str | None = None,
) -> dict[str, Any]:
    """The attempt record of a retry of the child session *previous_key*."""
    previous = attempt_of(previous_origin) or {}
    root = previous.get("root")
    record: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "number": attempt_number(previous_origin) + 1,
        "root": root if isinstance(root, str) and root else previous_key,
        "retry_of": previous_key,
    }
    if requester:
        record["requester"] = requester
    return record


def note_superseded(attempt_id: str) -> None:
    """Remember in this process that the attempt *attempt_id* was replaced."""
    if not attempt_id:
        return
    if len(_SUPERSEDED) >= _SUPERSEDED_MAX:
        _SUPERSEDED.clear()
    _SUPERSEDED.add(attempt_id)


def forget_superseded(attempt_id: str) -> None:
    """The retry that replaced *attempt_id* did not start: it is current again."""
    _SUPERSEDED.discard(attempt_id)


# -- Completions held while a retry starts ----------------------------------
#
# Between the retry's claim (the previous attempt is marked superseded) and
# its spawn's outcome, a completion of the previous attempt is neither stale
# nor current: the spawn may still fail and make that attempt current again.
# Such a completion is held (:func:`hold_completion`). A retry that starts
# drops it (:func:`retry_started`); one whose spawn fails hands it back for
# delivery (:func:`retry_released`), after the attempt is current again.
# Each step runs without an ``await`` in between, so a completion that lands
# at the same moment as the outcome is either held and handed back, or sees
# the outcome and is delivered (released) or ignored (started) on the spot.
# The hold is in this process only: a restart before the outcome loses it
# (the spawn that would decide it is gone with the process).

HELD = "held"
RELEASED = "released"
STARTED = "started"

_PENDING_RETRIES: dict[str, list[Any]] = {}
#: Outcomes of retries whose spawn ended, oldest first: at :data:`_OUTCOMES_MAX`
#: the oldest goes. A retry still starting has no entry here (it is in
#: :data:`_PENDING_RETRIES`, which nothing evicts), so none is ever dropped.
_RETRY_OUTCOMES: dict[str, str] = {}
_OUTCOMES_MAX = 4096


def retry_pending(attempt_id: str) -> None:
    """A retry of *attempt_id* was claimed; its spawn has not ended yet."""
    if attempt_id:
        _PENDING_RETRIES.setdefault(attempt_id, [])
        _RETRY_OUTCOMES.pop(attempt_id, None)


def _resolve(attempt_id: str, outcome: str) -> list[Any]:
    held = _PENDING_RETRIES.pop(attempt_id, [])
    if attempt_id:
        _RETRY_OUTCOMES.pop(attempt_id, None)  # the newest again
        while len(_RETRY_OUTCOMES) >= _OUTCOMES_MAX:
            del _RETRY_OUTCOMES[next(iter(_RETRY_OUTCOMES))]
        _RETRY_OUTCOMES[attempt_id] = outcome
    return held


def retry_released(attempt_id: str) -> list[Any]:
    """The retry of *attempt_id* did not start: the completions held for it."""
    return _resolve(attempt_id, RELEASED)


def retry_started(attempt_id: str) -> list[Any]:
    """The retry of *attempt_id* started: the completions held for it, to drop."""
    return _resolve(attempt_id, STARTED)


def hold_completion(attempt_id: str, held: Any) -> str | None:
    """Hold *held* while a retry of *attempt_id* is starting.

    Returns :data:`HELD` when it was held, :data:`RELEASED` / :data:`STARTED`
    when that retry's outcome is already known, and ``None`` when no retry
    of *attempt_id* was claimed in this process.
    """
    pending = _PENDING_RETRIES.get(attempt_id)
    if pending is not None:
        pending.append(held)
        return HELD
    return _RETRY_OUTCOMES.get(attempt_id)


def retry_released_here(attempt_id: str) -> bool:
    """Whether the latest retry of *attempt_id* claimed in this process did not start.

    A row its failed spawn left can still name *attempt_id* as retried until
    the release marks it (:func:`retried_by`): this process knows better.
    """
    return bool(attempt_id) and _RETRY_OUTCOMES.get(attempt_id) == RELEASED


def retry_starting_here(attempt_id: str) -> bool:
    """Whether a retry of *attempt_id* claimed in this process is still starting.

    Its ``superseded_by`` mark is persisted before its row exists, so the
    mark alone -- with no successor row yet -- is not a stranded one.
    """
    return bool(attempt_id) and attempt_id in _PENDING_RETRIES


#: The ``superseded_by`` value of a failed spawn's own row, left behind when
#: its retry was released: that attempt is fenced for good, not stranded.
RELEASED_MARK = "released"


def unfinished_mark(record: Mapping[str, Any] | None) -> str | None:
    """The ``superseded_by`` mark of *record* when no successor was ever named.

    The claim persists the mark before the spawn's outcome; the finish names
    the successor session on the row. A mark without that name is either a
    retry still starting, a finish whose row write failed (the successor
    row exists), or a stranded mark -- the release's clearing write failed,
    or a restart came between the claim and the outcome, and no successor
    row exists. Only the last is released, and only once the successor
    lookup (:func:`retried_by`) and the in-process state say so. A failed
    spawn's own released row (:data:`RELEASED_MARK`) is never unfinished.
    """
    if record is None or record.get("released") or record.get("superseded_by_session"):
        return None
    mark = record.get("superseded_by")
    if not isinstance(mark, str) or not mark or mark == RELEASED_MARK:
        return None
    return mark


async def retried_by(storage: Any, session_key: str, spawned_by: Any) -> str | None:
    """The session that retries the child *session_key*, read from the retry's row.

    The previous attempt's ``superseded_by`` mark and this process's set can
    both be lost (a whole-row write that read the row before the mark; a
    restart); the retry's ``retry_of`` stays for as long as its row does.
    """
    find = getattr(storage, "find_retry_of", None)
    if not callable(find) or not isinstance(spawned_by, str) or not spawned_by:
        return None
    later = await find(session_key, spawned_by)
    return later if isinstance(later, str) and later else None


def stale_attempt(origin: Mapping[str, Any] | None, attempt_id: str | None) -> bool:
    """Whether a completion of the run tagged *attempt_id* is from an old attempt.

    Stale when the child session was superseded by a retry, or when the run
    carried an attempt id other than the row's current one. A run or a row
    without attempt ids (written before them) is never stale.
    """
    if attempt_id and attempt_id in _SUPERSEDED:
        return True
    record = attempt_of(origin)
    if record is None:
        return False
    if record.get("superseded_by") or record["id"] in _SUPERSEDED:
        return True
    return bool(attempt_id) and attempt_id != record.get("id")


def counts_in_group(origin: Mapping[str, Any] | None) -> bool:
    """Whether the spawn group this child was started in still counts its attempt.

    A replaced attempt does not. One whose retry is still starting does (it is
    current again should that spawn fail), and so does one whose retry this
    process saw fail, also when its row still carries the mark (the release's
    clearing write failed).
    """
    if not stale_attempt(origin, None):
        return True
    attempt_id = str((attempt_of(origin) or {}).get("id") or "")
    return retry_starting_here(attempt_id) or retry_released_here(attempt_id)


def completion_outcome(payload: Mapping[str, Any] | str | None) -> str:
    """``succeeded`` or ``failed`` for a completion payload (or a bare status).

    A payload's own ``outcome`` wins; one without it (written before the
    field existed) is ``succeeded`` only when its ``status`` is.
    """
    if isinstance(payload, Mapping):
        outcome = payload.get("outcome")
        if outcome in OUTCOMES:
            return str(outcome)
        status = payload.get("status")
    else:
        status = payload
    value = getattr(status, "value", status)
    return OUTCOME_SUCCEEDED if value == "succeeded" else OUTCOME_FAILED


def attempt_fields(origin: Mapping[str, Any] | None) -> dict[str, Any]:
    """The attempt fields of a completion payload (empty without a record)."""
    record = attempt_of(origin)
    if record is None:
        return {}
    fields: dict[str, Any] = {"attempt_id": record["id"], "attempt": attempt_number(origin)}
    retry_of = record.get("retry_of")
    if isinstance(retry_of, str) and retry_of:
        fields["retry_of"] = retry_of
    return fields
