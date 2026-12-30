"""Who may reach which session: ``decide`` answers without raising.

The full matrix of ``[session_access]`` is covered through the session tools
(``tests/test_tools/test_sessions_visibility.py``); these pin the pure entry
point every later sender asks.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.session_messaging import policy
from agentos.tools import session_access
from agentos.tools.types import CallerKind, ToolContext

MAIN = "agent:main:webchat:aaaa"
OTHER_MAIN = "agent:main:webchat:bbbb"
WRITER = "agent:writer:webchat:cccc"
CHILD = "agent:main:subagent:dddd"


class _Sessions:
    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.rows = rows

    async def get_session(self, session_key: str) -> dict[str, Any] | None:
        return self.rows.get(session_key)


def _sessions() -> _Sessions:
    return _Sessions(
        {
            MAIN: {"agent_id": "main"},
            OTHER_MAIN: {"agent_id": "main"},
            WRITER: {"agent_id": "writer"},
            CHILD: {"agent_id": "main", "spawned_by": MAIN},
        }
    )


def _access(
    visibility: str = "all",
    agent_to_agent: bool = True,
    allow_pairs: list[list[str]] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        visibility=visibility, agent_to_agent=agent_to_agent, allow_pairs=allow_pairs or []
    )


def _ctx(
    session_key: str = MAIN,
    agent_id: str = "main",
    caller_kind: CallerKind = CallerKind.AGENT,
) -> ToolContext:
    return ToolContext(session_key=session_key, agent_id=agent_id, caller_kind=caller_kind)


async def _decide(
    action: Any,
    sessions: _Sessions,
    ctx: ToolContext,
    session_key: str,
    *,
    access: Any,
    resolve_subagent_policy: policy.SubagentPolicyResolver | None = None,
) -> policy.Decision:
    """The decision for a tool context, the way the session tools ask for it."""
    return await session_access.rules(access, resolve_subagent_policy).decide(
        action, sessions, session_access.caller_of(ctx), session_key
    )


def _policy(allow_agents: list[str] | None = None) -> policy.SubagentPolicyResolver:
    async def _resolve(mgr: Any, agent_id: str) -> dict[str, Any]:
        return {} if allow_agents is None else {"allow_agents": allow_agents}

    return _resolve


async def test_default_settings_allow_reading_any_session() -> None:
    decision = await _decide("read", _sessions(), _ctx(), WRITER, access=_access())
    assert decision == policy.ALLOWED
    assert decision.reason is None


@pytest.mark.parametrize(
    ("visibility", "target", "allowed"),
    [
        ("self", MAIN, True),
        ("self", CHILD, False),
        ("tree", CHILD, True),
        ("tree", OTHER_MAIN, False),
        ("agent", OTHER_MAIN, True),
        ("agent", WRITER, False),
    ],
)
async def test_visibility_bounds_what_a_session_reads(
    visibility: str, target: str, allowed: bool
) -> None:
    decision = await _decide(
        "read", _sessions(), _ctx(), target, access=_access(visibility=visibility)
    )
    assert decision.allowed is allowed
    if not allowed:
        assert decision.reason == f"session_access.visibility is '{visibility}'"


async def test_agent_to_agent_off_refuses_another_agents_session() -> None:
    access = _access(agent_to_agent=False)
    refused = await _decide("read", _sessions(), _ctx(), WRITER, access=access)
    same_agent = await _decide("read", _sessions(), _ctx(), OTHER_MAIN, access=access)

    assert refused == policy.Decision(False, "session_access.agent_to_agent is false")
    assert same_agent.allowed


async def test_allow_pairs_is_directional() -> None:
    access = _access(allow_pairs=[["main", "writer"]])
    forward = await _decide("read", _sessions(), _ctx(), WRITER, access=access)
    backward = await _decide(
        "read", _sessions(), _ctx(WRITER, agent_id="writer"), MAIN, access=access
    )

    assert forward.allowed
    assert backward.allowed is False
    assert backward.reason == "session_access.allow_pairs does not list ['writer', 'main']"


async def test_the_operators_console_is_exempt() -> None:
    decision = await _decide(
        "read",
        _sessions(),
        _ctx(caller_kind=CallerKind.WEB),
        WRITER,
        access=_access(visibility="self"),
    )
    assert decision.allowed


async def test_send_is_allowed_under_the_defaults() -> None:
    decision = await _decide(
        "send",
        _sessions(),
        _ctx(),
        OTHER_MAIN,
        access=_access(),
        resolve_subagent_policy=_policy(),
    )
    assert decision == policy.ALLOWED


async def test_send_is_refused_where_reading_is() -> None:
    decision = await _decide(
        "send",
        _sessions(),
        _ctx(),
        OTHER_MAIN,
        access=_access(visibility="tree"),
        resolve_subagent_policy=_policy(),
    )
    assert decision.allowed is False
    assert decision.reason == (
        f"sessions_send cannot reach '{OTHER_MAIN}' from here: session_access.visibility is 'tree'"
    )


async def test_send_to_another_agent_needs_allow_agents_when_it_is_set() -> None:
    refused = await _decide(
        "send",
        _sessions(),
        _ctx(),
        WRITER,
        access=_access(),
        resolve_subagent_policy=_policy(["researcher"]),
    )
    allowed = await _decide(
        "send",
        _sessions(),
        _ctx(),
        WRITER,
        access=_access(),
        resolve_subagent_policy=_policy(["writer"]),
    )

    assert refused.allowed is False
    assert refused.reason is not None and "allow_agents=['researcher']" in refused.reason
    assert allowed.allowed


async def test_a_subagent_sends_only_within_its_own_tree() -> None:
    ctx = _ctx(CHILD, caller_kind=CallerKind.SUBAGENT)
    outside = await _decide(
        "send", _sessions(), ctx, OTHER_MAIN, access=_access(), resolve_subagent_policy=_policy()
    )
    own = await _decide(
        "send", _sessions(), ctx, CHILD, access=_access(), resolve_subagent_policy=_policy()
    )

    assert outside == policy.Decision(False, policy.SEND_SCOPE_REFUSAL)
    assert own.allowed


async def test_a_send_decision_needs_the_subagent_policy() -> None:
    with pytest.raises(ValueError, match="resolve_subagent_policy"):
        await _decide("send", _sessions(), _ctx(), WRITER, access=_access())


@pytest.mark.parametrize("lifecycle", ["archived", "closed"])
async def test_a_session_that_is_not_open_takes_no_message_but_can_be_read(
    lifecycle: str,
) -> None:
    sessions = _sessions()
    sessions.rows[OTHER_MAIN] = {"agent_id": "main", "status": "done", "lifecycle": lifecycle}

    send = await _decide(
        "send", sessions, _ctx(), OTHER_MAIN, access=_access(), resolve_subagent_policy=_policy()
    )
    read = await _decide("read", sessions, _ctx(), OTHER_MAIN, access=_access())

    assert send == policy.Decision(
        False, f"Session '{OTHER_MAIN}' is {lifecycle} and takes no new messages"
    )
    assert read.allowed


@pytest.mark.parametrize("status", ["running", "done", "failed", "killed", "timeout"])
def test_how_the_last_run_ended_does_not_close_a_session(status: str) -> None:
    assert policy.lifecycle_denial(MAIN, {"status": status, "lifecycle": "open"}) is None
    # A row from before the column is open.
    assert policy.lifecycle_denial(MAIN, {"status": status}) is None


async def test_an_unknown_action_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown session action"):
        await _decide(
            "control",  # type: ignore[arg-type]
            _sessions(),
            _ctx(),
            WRITER,
            access=_access(),
        )


async def test_a_caller_need_not_be_a_tool_context() -> None:
    """The rules take any caller described to them, e.g. one that is not a tool."""
    rules = policy.AccessRules(
        keys=session_access.KEYS, access=_access(visibility="tree"), resolve_subagent_policy=None
    )
    caller = policy.Caller(session_key=MAIN, agent_id="main")

    assert (await rules.decide("read", _sessions(), caller, CHILD)).allowed
    assert (await rules.decide("read", _sessions(), caller, OTHER_MAIN)).allowed is False
    assert (await rules.decide("read", _sessions(), None, OTHER_MAIN)).allowed
    operator = policy.Caller(session_key=MAIN, agent_id="main", operator=True)
    assert (await rules.decide("read", _sessions(), operator, OTHER_MAIN)).allowed


async def test_decide_send_refuses_a_replaced_attempt_but_not_a_released_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The superseded check in ``decide`` itself (the "Also" note of #4293).

    A mark this process knows was released -- its clearing row write failed --
    does not refuse; any other mark does, including a later claim's.
    """
    monkeypatch.setattr(policy, "_RELEASED_MARKS", set(), raising=False)
    sessions = _sessions()
    sessions.rows[CHILD] = {
        "agent_id": "main",
        "spawned_by": MAIN,
        "lifecycle": "open",
        "origin": {"attempt": {"id": "attempt-1", "number": 1, "superseded_by": "attempt-2"}},
    }
    refused = await _decide(
        "send", sessions, _ctx(), CHILD, access=_access(), resolve_subagent_policy=_policy()
    )
    assert refused == policy.Decision(
        False, f"Session '{CHILD}' was replaced by a retry and takes no new messages"
    )
    note = getattr(policy, "note_released_mark", None)
    assert callable(note), "no released-mark registry for the message refusal"
    note("attempt-1", "attempt-2")
    allowed = await _decide(
        "send", sessions, _ctx(), CHILD, access=_access(), resolve_subagent_policy=_policy()
    )
    assert allowed.allowed
    sessions.rows[CHILD]["origin"]["attempt"]["superseded_by"] = "attempt-3"
    refused_again = await _decide(
        "send", sessions, _ctx(), CHILD, access=_access(), resolve_subagent_policy=_policy()
    )
    assert not refused_again.allowed
