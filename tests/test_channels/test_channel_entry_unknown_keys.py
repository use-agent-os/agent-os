"""A key a channel entry does not have is ignored, and the gateway says so."""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from agentos.channels import registry
from agentos.gateway.config import GatewayConfig


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_warned_unknown_keys", set())


def _telegram(**extra: object) -> dict[str, object]:
    return {"name": "tg", "type": "telegram", "token": "123:abc", **extra}


def _warnings(logs: list[dict]) -> list[dict]:
    return [entry for entry in logs if entry["event"] == "channels.entry_unknown_keys"]


def test_an_unknown_key_in_a_channel_entry_warns_once_and_is_not_applied() -> None:
    raw = {"channels": {"channels": [_telegram(allowed_user_ids=["4242"], setup_approver="1")]}}

    with capture_logs() as logs:
        config = GatewayConfig(**raw)
        GatewayConfig(**raw)  # read again: no second warning

    (warning,) = _warnings(logs)
    assert warning["log_level"] == "warning"
    assert warning["channel"] == "tg"
    assert warning["channel_type"] == "telegram"
    assert warning["keys"] == ["allowed_user_ids", "setup_approver"]
    assert not hasattr(config.channels.channels[0], "allowed_user_ids")


def test_a_valid_entry_does_not_warn() -> None:
    with capture_logs() as logs:
        GatewayConfig(channels={"channels": [_telegram(setup_approvers=["4242"])]})
        GatewayConfig(
            channels={
                "channels": [
                    {
                        "name": "sl",
                        "type": "slack",
                        "token": "xoxb-1",
                        "signing_secret": "s",
                        "allowed_user_ids": ["U1"],
                    }
                ]
            }
        )

    assert _warnings(logs) == []
