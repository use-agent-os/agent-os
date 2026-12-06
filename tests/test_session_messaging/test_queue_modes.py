"""How a message joins a busy session: one rule for every sender.

``steer`` joins the running turn only when that turn takes steering messages
and the sender has the standing; otherwise it interrupts, except that a sender
who is not the operator queues behind a turn of other standing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.session_messaging.queue_modes import (
    STEER_FALLBACK_ATTACHMENTS,
    STEER_FALLBACK_NO_STEERABLE_TURN,
    STEER_FALLBACK_OPERATOR_TURN,
    resolve_runtime_mode,
    steer_fallback_reason,
)

KEY = "agent:main:webchat:aaaa"


def _sender(*, operator: bool) -> SimpleNamespace:
    return SimpleNamespace(
        runtime_state=SimpleNamespace(operator_origin=object() if operator else None)
    )


class _Runtime:
    def __init__(self, *, accepts: bool = True, admits: bool = True) -> None:
        self._accepts = accepts
        self._admits = admits

    def accepts_steering(self, session_key: str) -> bool:
        return self._accepts

    def running_turn_admits(self, session_key: str, sender: Any) -> bool:
        return self._admits


def _reason(runtime: Any, *, mode: str = "steer", attachments: bool = False, operator: bool) -> Any:
    return steer_fallback_reason(
        runtime,
        KEY,
        requested_mode=mode,
        has_attachments=attachments,
        sender=_sender(operator=operator),
    )


@pytest.mark.parametrize("mode", ["followup", "collect", "interrupt", None])
def test_only_a_steer_send_has_a_fallback(mode: Any) -> None:
    assert _reason(_Runtime(), mode=mode, operator=True) == ""
    assert resolve_runtime_mode(mode, "") == mode


def test_the_operator_steers_a_turn_that_takes_steering() -> None:
    reason = _reason(_Runtime(admits=False), operator=True)
    assert reason is None
    assert resolve_runtime_mode("steer", reason) == "steer"


def test_another_sender_steers_a_turn_of_its_own_standing() -> None:
    reason = _reason(_Runtime(admits=True), operator=False)
    assert reason is None
    assert resolve_runtime_mode("steer", reason) == "steer"


def test_another_sender_queues_behind_a_turn_of_other_standing() -> None:
    reason = _reason(_Runtime(admits=False), operator=False)
    assert reason == STEER_FALLBACK_OPERATOR_TURN
    assert resolve_runtime_mode("steer", reason) == "followup"


def test_attachments_need_a_new_turn() -> None:
    reason = _reason(_Runtime(), attachments=True, operator=True)
    assert reason == STEER_FALLBACK_ATTACHMENTS
    assert resolve_runtime_mode("steer", reason) == "interrupt"


def test_nothing_steerable_running_interrupts() -> None:
    reason = _reason(_Runtime(accepts=False), operator=True)
    assert reason == STEER_FALLBACK_NO_STEERABLE_TURN
    assert resolve_runtime_mode("steer", reason) == "interrupt"


def test_a_runtime_without_steering_interrupts() -> None:
    assert _reason(object(), operator=True) == STEER_FALLBACK_NO_STEERABLE_TURN


def test_a_failing_steering_probe_interrupts() -> None:
    class _Broken(_Runtime):
        def accepts_steering(self, session_key: str) -> bool:
            raise RuntimeError("probe failed")

    assert _reason(_Broken(), operator=True) == STEER_FALLBACK_NO_STEERABLE_TURN


def test_a_runtime_that_cannot_compare_standing_never_lets_another_sender_steer() -> None:
    class _NoAdmits:
        def accepts_steering(self, session_key: str) -> bool:
            return True

    assert _reason(_NoAdmits(), operator=False) == STEER_FALLBACK_OPERATOR_TURN
    assert _reason(_NoAdmits(), operator=True) is None
