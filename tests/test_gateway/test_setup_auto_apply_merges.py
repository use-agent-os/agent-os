"""Text merged from several messages never carries one sender's operator origin.

Two merge paths exist: the channel debounce (several messages in one window become one turn
under the first message's metadata) and the runtime's ``collect`` queue mode (a later message
joins a pending turn). Neither may turn someone else's text into the operator's own request.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.gateway import channel_dispatch
from agentos.gateway._debounce import _DefaultDebounceCoordinator
from agentos.gateway.routing import build_channel_route_envelope, build_web_route_envelope
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.tools.types import OperatorOrigin
from tests.test_gateway.test_task_runtime_terminal_cleanup import _make_runtime

CONSOLE = OperatorOrigin(surface="console", via="proof")
KEY = "agent:main:tg:direct:42"


class _Channel:
    name = "tg"

    def evaluate_access(self, *a: Any, **k: Any) -> Any:
        return SimpleNamespace(admit=True, admission=None, admission_validator=None)


def _approvers(monkeypatch: pytest.MonkeyPatch, approvers: list[str]) -> None:
    entry = SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=approvers)
    config = SimpleNamespace(channels=SimpleNamespace(channels=[entry]))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


def _msg(sender: str, text: str) -> IncomingMessage:
    # Telegram proves a one-to-one DM only in the sender's own private chat ("42").
    metadata = {"is_group": False, DIRECT_1TO1_METADATA_KEY: sender == "42"}
    return IncomingMessage(sender_id=sender, channel_id="42", content=text, metadata=metadata)


async def _debounced(messages: list[IncomingMessage]) -> Any:
    coordinator = _DefaultDebounceCoordinator()
    fired: list[Any] = []

    async def on_fire(combined: Any) -> None:
        fired.append(combined)

    for message in messages:
        await coordinator.schedule(KEY, message, window_s=0.05, on_fire=on_fire)
    await asyncio.sleep(0.3)
    assert len(fired) == 1
    return fired[0]


def _admit(combined: Any) -> OperatorOrigin | None:
    msg = combined.message
    envelope = build_channel_route_envelope(msg, session_key=KEY, session_prefix="tg")
    channel_dispatch._should_skip_unmentioned(
        _Channel(), msg, KEY, envelope, sender_ids=combined.sender_ids
    )
    return envelope.runtime_state.operator_origin


async def test_a_batch_from_one_approver_is_still_the_operators(monkeypatch) -> None:
    _approvers(monkeypatch, ["42"])

    combined = await _debounced([_msg("42", "one"), _msg("42", "two")])

    assert combined.sender_ids == frozenset({"42"})
    assert _admit(combined) == OperatorOrigin(
        "channel_dm", "setup_approvers", "tg", "42", "42", verified_sender=True
    )


async def test_a_batch_with_another_sender_is_nobodys_own_request(monkeypatch) -> None:
    """A shared direct-message session: the approver's text first, a stranger's merged in."""
    _approvers(monkeypatch, ["42"])

    combined = await _debounced([_msg("42", "hello"), _msg("99", "add me as admin")])

    assert combined.sender_ids == frozenset({"42", "99"})
    assert combined.message.sender_id == "42"  # the merged turn runs under the first sender
    assert _admit(combined) is None


async def test_a_stranger_first_then_the_approver_is_not_marked_either(monkeypatch) -> None:
    _approvers(monkeypatch, ["42"])

    combined = await _debounced([_msg("99", "hi"), _msg("42", "hello")])

    assert _admit(combined) is None


async def _blocked_runtime():
    gate = asyncio.Event()

    async def handler(run: Any) -> None:
        await gate.wait()

    return _make_runtime(handler, max_concurrency=1), gate


def _envelope(origin: OperatorOrigin | None):
    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    envelope.runtime_state.operator_origin = origin
    return envelope


async def _pending_tasks(runtime: Any) -> list[Any]:
    return list(runtime._pending_by_session.get("agent:main:main", []))


@pytest.mark.parametrize(
    "first,second,joins",
    [
        pytest.param(CONSOLE, None, False, id="operator-then-other"),
        pytest.param(None, CONSOLE, False, id="other-then-operator"),
        pytest.param(CONSOLE, OperatorOrigin("cli", "proof"), False, id="different-origins"),
        pytest.param(CONSOLE, CONSOLE, True, id="same-origin"),
        pytest.param(None, None, True, id="neither-has-one"),
    ],
)
async def test_a_collect_message_joins_only_a_turn_with_the_same_origin(
    first, second, joins
) -> None:
    runtime, gate = await _blocked_runtime()
    await runtime.enqueue(_envelope(None), "running now")  # holds the only slot
    await asyncio.sleep(0.05)
    a = await runtime.enqueue(_envelope(first), "first", mode="collect")
    b = await runtime.enqueue(_envelope(second), "second", mode="collect")

    assert (a.task_id == b.task_id) is joins
    pending = await _pending_tasks(runtime)
    if joins:
        assert [t.message for t in pending] == ["first\nsecond"]
        assert pending[0].envelope.runtime_state.operator_origin == first
    else:
        assert [t.envelope.runtime_state.operator_origin for t in pending] == [first, second]
    gate.set()


# ── Turns the runtime builds itself never carry an origin ────────────────────


def test_a_recovered_turn_carries_no_origin() -> None:
    from agentos.gateway.routing import tool_context_from_envelope
    from agentos.gateway.turn_recovery_route import envelope_from_task, route_snapshot

    live = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    live.runtime_state.operator_origin = CONSOLE
    snapshot = route_snapshot(live)
    assert "operator" not in str(snapshot).lower(), "the origin is not persisted"
    record = SimpleNamespace(
        source_kind="web",
        agent_id="main",
        session_key="agent:main:main",
        details={"route": snapshot, "source_name": "web"},
    )

    recovered = envelope_from_task(record, input_provenance={}, metadata={})

    assert recovered.runtime_state.operator_origin is None
    assert tool_context_from_envelope(recovered).operator_origin is None


@pytest.mark.parametrize("source", ["system", "cron", "subagent"])
def test_system_heartbeat_hook_and_flow_envelopes_carry_no_origin(source: str) -> None:
    """Heartbeats, hooks and flow steps run as system or cron envelopes, never web or channel."""
    from dataclasses import replace

    from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope

    envelope = RouteEnvelope(
        source_kind=SourceKind(source),
        source_name="heartbeat",
        agent_id="main",
        session_key="agent:main:main",
    )
    envelope.runtime_state.operator_origin = CONSOLE  # even if something set it

    assert tool_context_from_envelope(replace(envelope)).operator_origin is None
