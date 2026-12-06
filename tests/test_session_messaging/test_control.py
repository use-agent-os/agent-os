"""Driving another session's running turn: what is asked for, and what is done.

Three things decide it, in this order: ``[session_access] control`` (may this
sender drive that session at all), the turn that is running there (the
operator's own is never touched), and standing (whose authority the message
would be read under, and who started the work).
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id
from agentos.session_messaging import queue_modes
from agentos.session_messaging.policy import AccessRules, Caller, KeyRules
from agentos.session_messaging.queue_modes import (
    FOLLOWUP,
    PREEMPT,
    STEER,
    Control,
    RunningTurn,
    decide_cancel,
    decide_mode,
)
from agentos.tools import authority as authority_mod
from agentos.tools.authority import authority_covers
from agentos.tools.types import ToolAuthority

ALLOWED = Control(allowed=True)
ANCESTOR = Control(allowed=True, ancestor=True)
REFUSED = Control(allowed=False, denial="control is off")


def _turn(**facts: Any) -> RunningTurn:
    base = {"task_id": "t-run", "steerable": True, "covered": True}
    return RunningTurn(**{**base, **facts})


# -- the mode a send is given ------------------------------------------------


def test_followup_is_never_changed() -> None:
    assert decide_mode(FOLLOWUP, _turn(), REFUSED) == (FOLLOWUP, None)
    assert decide_mode(FOLLOWUP, None, ALLOWED) == (FOLLOWUP, None)


@pytest.mark.parametrize("mode", [STEER, PREEMPT])
def test_a_session_with_no_running_turn_just_takes_the_message(mode: str) -> None:
    assert decide_mode(mode, None, ANCESTOR) == (FOLLOWUP, queue_modes.REASON_IDLE)


@pytest.mark.parametrize("mode", [STEER, PREEMPT])
def test_without_control_the_message_waits_its_turn(mode: str) -> None:
    assert decide_mode(mode, _turn(), REFUSED) == (FOLLOWUP, queue_modes.REASON_NOT_ALLOWED)


@pytest.mark.parametrize("mode", [STEER, PREEMPT])
def test_the_operators_own_turn_is_never_driven(mode: str) -> None:
    turn = _turn(owner_turn=True, same_standing=True)

    assert decide_mode(mode, turn, ANCESTOR) == (FOLLOWUP, queue_modes.REASON_OWNER_TURN)


def test_steer_joins_a_turn_the_senders_authority_covers() -> None:
    assert decide_mode(STEER, _turn(), ALLOWED) == (STEER, None)


def test_steer_into_a_turn_with_more_authority_waits_instead() -> None:
    turn = _turn(covered=False)

    assert decide_mode(STEER, turn, ANCESTOR) == (FOLLOWUP, queue_modes.REASON_NOT_COVERED)


def test_steer_into_a_turn_that_takes_no_steering_waits_instead() -> None:
    turn = _turn(steerable=False)

    assert decide_mode(STEER, turn, ANCESTOR) == (FOLLOWUP, queue_modes.REASON_NOT_STEERABLE)


def test_preempt_needs_the_senders_standing_over_the_turn() -> None:
    assert decide_mode(PREEMPT, _turn(), ANCESTOR) == (PREEMPT, None)
    assert decide_mode(PREEMPT, _turn(same_standing=True), ALLOWED) == (PREEMPT, None)
    # Allowed by policy, covered for steering, and still not its turn to stop.
    assert decide_mode(PREEMPT, _turn(), ALLOWED) == (FOLLOWUP, queue_modes.REASON_NO_STANDING)


def test_an_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="interrupt"):
        decide_mode("interrupt", _turn(), ANCESTOR)


# -- stopping a turn without sending anything ---------------------------------


def test_cancel_is_allowed_where_preempt_would_be() -> None:
    assert decide_cancel(_turn(), ANCESTOR) is None
    assert decide_cancel(_turn(same_standing=True), ALLOWED) is None


def test_cancel_is_refused_not_downgraded() -> None:
    assert decide_cancel(_turn(), REFUSED) == queue_modes.REASON_NOT_ALLOWED
    assert decide_cancel(_turn(owner_turn=True), ANCESTOR) == queue_modes.REASON_OWNER_TURN
    assert decide_cancel(_turn(), ALLOWED) == queue_modes.REASON_NO_STANDING
    assert decide_cancel(None, ANCESTOR) == queue_modes.REASON_IDLE


def test_every_reason_has_words_for_the_caller() -> None:
    reasons = [value for name, value in vars(queue_modes).items() if name.startswith("REASON_")]

    assert reasons
    for reason in reasons:
        assert queue_modes.explain(reason), reason


# -- whose authority a steering message is read under -----------------------------


def _ceiling(**fields: Any) -> ToolAuthority:
    base: dict[str, Any] = {
        "allowed_tools": frozenset({"read_file", "exec_command"}),
        "session_key": "agent:main:webchat:sender",
        "agent_id": "main",
    }
    return ToolAuthority(**{**base, **fields})


def test_a_turn_with_the_same_bounds_is_covered_whoever_created_it() -> None:
    sender = _ceiling()
    running = _ceiling(session_key="agent:main:subagent:child", agent_id="helper")

    assert authority_covers(sender, running)


def test_a_narrower_turn_is_covered() -> None:
    running = _ceiling(
        allowed_tools=frozenset({"read_file"}),
        denied_tools=frozenset({"exec_command"}),
        restricted=True,
        sandboxed=True,
        workspace_lockdown=True,
        write_deny_globs=("*.env",),
        browser_origin=True,
    )

    assert authority_covers(_ceiling(), running)


@pytest.mark.parametrize(
    ("sender", "running"),
    [
        ({"allowed_tools": frozenset({"read_file"})}, {}),
        ({}, {"allowed_tools": None}),
        ({"denied_tools": frozenset({"exec_command"})}, {}),
        ({"elevated": None}, {"elevated": "full"}),
        ({"restricted": True}, {}),
        ({"sandboxed": True}, {}),
        ({"workspace_lockdown": True}, {}),
        ({"write_deny_globs": ("*.env",)}, {}),
        ({"browser_origin": True}, {}),
    ],
    ids=[
        "more-tools",
        "every-tool",
        "a-denied-tool",
        "elevation",
        "unrestricted",
        "unsandboxed",
        "no-lockdown",
        "fewer-deny-globs",
        "no-browser-origin",
    ],
)
def test_a_turn_that_may_do_more_than_the_sender_is_not_covered(
    sender: dict[str, Any], running: dict[str, Any]
) -> None:
    assert not authority_covers(_ceiling(**sender), _ceiling(**running))


def test_a_turn_with_no_ceiling_is_never_covered() -> None:
    assert not authority_covers(_ceiling(), None)
    assert not authority_covers(None, None)


def test_a_sender_nothing_is_known_of_covers_no_turn() -> None:
    # Every tool call has a ceiling; none means no caller could be read.
    assert not authority_covers(None, _ceiling(restricted=True))
    assert not authority_covers(None, _ceiling())


@pytest.mark.parametrize("claim", sorted(authority_mod.CLAIM_FIELDS))
def test_a_turn_holding_a_claim_the_sender_does_not_hold_is_not_covered(claim: str) -> None:
    # A root, a job run, a harness grant, a chat unlock: each gives the turn
    # something its bounds do not show.
    running = _ceiling(**{claim: "tok-1"})

    assert not authority_covers(_ceiling(), running)
    assert not authority_covers(_ceiling(**{claim: "tok-2"}), running)
    assert authority_covers(_ceiling(**{claim: "tok-1"}), running)
    assert authority_covers(_ceiling(**{claim: "tok-1"}), _ceiling())


def test_every_field_of_a_ceiling_is_classified() -> None:
    # A new field must be placed: a bound (compared), who created the ceiling
    # (ignored), or a claim (must match). Left out, steering would ignore it.
    fields = {field.name for field in dataclasses.fields(ToolAuthority)}
    classified = (
        authority_mod.BOUND_FIELDS | authority_mod.IDENTITY_FIELDS | authority_mod.CLAIM_FIELDS
    )

    assert fields == classified
    assert not authority_mod.BOUND_FIELDS & authority_mod.IDENTITY_FIELDS
    assert not authority_mod.BOUND_FIELDS & authority_mod.CLAIM_FIELDS
    assert not authority_mod.IDENTITY_FIELDS & authority_mod.CLAIM_FIELDS


# -- [session_access] control ---------------------------------------------------------

PARENT = "agent:main:webchat:parent"
CHILD = "agent:main:subagent:child"
SIBLING = "agent:main:subagent:sibling"
GRANDCHILD = "agent:helper:subagent:grandchild"
OTHER = "agent:other:webchat:other"

KEYS = KeyRules(
    canonical=lambda key: canonicalize_session_key(key) if key else "",
    agent_of=parse_agent_id,
    normalize_agent=normalize_agent_id,
    max_spawn_depth=8,
)


class _Sessions:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {
            PARENT: {"session_key": PARENT, "agent_id": "main"},
            CHILD: {"session_key": CHILD, "agent_id": "main", "spawned_by": PARENT},
            SIBLING: {"session_key": SIBLING, "agent_id": "main", "spawned_by": PARENT},
            GRANDCHILD: {"session_key": GRANDCHILD, "agent_id": "helper", "spawned_by": CHILD},
            OTHER: {"session_key": OTHER, "agent_id": "other"},
        }

    async def get_session(self, key: str) -> Any:
        return self.rows.get(key)


class _Access:
    def __init__(self, control: str = "tree", pairs: list[list[str]] | None = None) -> None:
        self.visibility = "all"
        self.agent_to_agent = True
        self.allow_pairs: list[list[str]] = []
        self.control = control
        self.control_pairs = pairs or []


async def _control(access: Any, caller: Caller | None, target: str) -> Control:
    return await AccessRules(keys=KEYS, access=access).control(_Sessions(), caller, target)


async def test_by_default_a_session_drives_what_it_spawned_and_nothing_else() -> None:
    parent = Caller(session_key=PARENT, agent_id="main")

    assert await _control(_Access(), parent, CHILD) == Control(allowed=True, ancestor=True)
    assert await _control(_Access(), parent, GRANDCHILD) == Control(allowed=True, ancestor=True)
    refused = await _control(_Access(), parent, OTHER)
    assert not refused.allowed and not refused.ancestor and "control" in (refused.denial or "")


async def test_a_child_does_not_drive_its_parent_or_its_sibling() -> None:
    child = Caller(session_key=CHILD, agent_id="main")

    assert not (await _control(_Access(), child, PARENT)).allowed
    # The same parent spawned both: neither is the other's ancestor.
    sibling = await _control(_Access(), child, SIBLING)
    assert not sibling.allowed and not sibling.ancestor
    assert not (await _control(_Access(), child, OTHER)).allowed


#: Every kind of caller the rules tell apart; ``operator`` and ``console``
#: are an agent's tool call on the operator's own console.
CALLERS = {
    "agent": {},
    "operator": {"operator": True, "console": True},
    "console": {"console": True},
    "confined": {"confined": True},
    "api": {"api": True},
    "restricted": {"restricted": True},
}


@pytest.mark.parametrize("kind", sorted(CALLERS))
@pytest.mark.parametrize("mode", ["tree", "pairs", "none"])
async def test_a_session_does_not_drive_itself(kind: str, mode: str) -> None:
    caller = Caller(session_key=PARENT, agent_id="main", **CALLERS[kind])
    access = _Access(mode, [["*", "*"]])

    refused = await _control(access, caller, PARENT)

    assert not refused.allowed and "its own" in (refused.denial or "")


async def test_pairs_name_which_agents_may_drive_which() -> None:
    access = _Access("pairs", [["main", "other"]])
    main = Caller(session_key=PARENT, agent_id="main")

    assert await _control(access, main, OTHER) == Control(allowed=True, ancestor=False)
    # What it spawned stays its own to drive.
    assert await _control(access, main, CHILD) == Control(allowed=True, ancestor=True)
    # The pair is one-way.
    assert not (await _control(access, Caller(session_key=OTHER, agent_id="other"), PARENT)).allowed


async def test_a_wildcard_pair_matches_any_agent() -> None:
    access = _Access("pairs", [["*", "other"]])

    assert (await _control(access, Caller(session_key=CHILD, agent_id="main"), OTHER)).allowed


@pytest.mark.parametrize("kind", sorted(CALLERS))
@pytest.mark.parametrize("target", [CHILD, GRANDCHILD, OTHER])
async def test_none_stops_all_control_between_sessions(kind: str, target: str) -> None:
    caller = Caller(session_key=PARENT, agent_id="main", **CALLERS[kind])

    refused = await _control(_Access("none", [["*", "*"]]), caller, target)

    # Still its ancestor where it is; just not allowed to drive it.
    assert refused == Control(
        allowed=False, ancestor=target in (CHILD, GRANDCHILD), denial=refused.denial
    )
    assert "none" in (refused.denial or "")


@pytest.mark.parametrize("kind", ["operator", "console"])
async def test_an_agent_on_the_operators_console_is_asked_like_any_other(kind: str) -> None:
    """A tool call is a model's, whatever console it runs on: the rule binds it."""
    caller = Caller(session_key=PARENT, agent_id="main", **CALLERS[kind])

    assert not (await _control(_Access(), caller, OTHER)).allowed
    assert await _control(_Access(), caller, CHILD) == Control(allowed=True, ancestor=True)
    assert (await _control(_Access("pairs", [["main", "other"]]), caller, OTHER)).allowed


async def test_a_confined_or_api_caller_only_ever_drives_its_own_tree() -> None:
    access = _Access("pairs", [["*", "*"]])
    confined = Caller(session_key=PARENT, agent_id="main", confined=True)
    api = Caller(session_key=PARENT, agent_id="main", api=True)

    assert not (await _control(access, confined, OTHER)).allowed
    assert not (await _control(access, api, OTHER)).allowed
    assert (await _control(access, confined, CHILD)).allowed


async def test_no_caller_drives_nothing() -> None:
    assert not (await _control(_Access(), None, CHILD)).allowed
