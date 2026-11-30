"""``setup_approvers``: parsed per channel entry, operator-only, and checked by doctor."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.config_roots import OPERATOR_ONLY_ENTRY_FIELDS
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import ChannelsConfig, GatewayConfig
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides
from agentos.health.evaluator import setup_approver_findings, valid_setup_approver_id

RECOGNIZED = ("token", "process", "window")

TELEGRAM = {"name": "tg", "type": "telegram", "token": "t"}
SLACK = {"name": "sl", "type": "slack", "token": "t", "allowed_user_ids": ["U0ONE"]}
EMAIL = {
    "name": "mail",
    "type": "email",
    "imap_host": "imap.example.com",
    "imap_username": "me",
    "smtp_host": "smtp.example.com",
    "from_address": "me@example.com",
    "allowed_senders": ["boss@example.com"],
}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return cfg


def _ctx(config: GatewayConfig, via: str | None) -> Any:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )
    return SimpleNamespace(config=config, access=access, provider_selector=None)


def _with(config: GatewayConfig, *entries: dict[str, Any]) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    candidate.channels = ChannelsConfig.model_validate({"channels": list(entries)})
    return candidate


# ── Parsing ──────────────────────────────────────────────────────────────────


def test_the_default_is_empty_so_channel_approval_is_off() -> None:
    channels = ChannelsConfig.model_validate({"channels": [TELEGRAM, SLACK, EMAIL]})

    assert [entry.setup_approvers for entry in channels.channels] == [[], [], []]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["111", "222"], ["111", "222"]),
        ("111, 222 ,,333", ["111", "222", "333"]),
        ([" 111 ", "111", 222], ["111", "222"]),
        (None, []),
        ("", []),
    ],
)
def test_approvers_are_trimmed_deduplicated_and_stringified(raw: Any, expected: list[str]) -> None:
    [entry] = ChannelsConfig.model_validate(
        {"channels": [{**TELEGRAM, "setup_approvers": raw}]}
    ).channels

    assert entry.setup_approvers == expected


def test_email_approvers_are_case_folded_and_other_platforms_are_exact() -> None:
    email, slack = ChannelsConfig.model_validate(
        {
            "channels": [
                {**EMAIL, "setup_approvers": ["Boss@Example.COM"]},
                {**SLACK, "setup_approvers": ["U0ONE"]},
            ]
        }
    ).channels

    assert email.setup_approvers == ["boss@example.com"]
    assert slack.setup_approvers == ["U0ONE"]


# ── Protection ───────────────────────────────────────────────────────────────

EDITS = [
    (TELEGRAM, ["999"]),
    (SLACK, ["U0ONE"]),
    (EMAIL, ["boss@example.com"]),
]


def test_the_field_is_declared_operator_only() -> None:
    assert "setup_approvers" in OPERATOR_ONLY_ENTRY_FIELDS["channels.channels"]


@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize(("entry", "approvers"), EDITS)
def test_an_agent_cannot_add_itself_as_an_approver(
    config: GatewayConfig, via: str, entry: dict[str, Any], approvers: list[str]
) -> None:
    config.channels = _with(config, entry).channels
    persist_config(config)

    with pytest.raises(ValueError, match=rf"channels\.channels\.{entry['name']}\.setup_approvers"):
        commit_config(_ctx(config, via), _with(config, {**entry, "setup_approvers": approvers}))
    assert config.channels.channels[0].setup_approvers == []
    # A new entry that already carries approvers is the same change.
    with pytest.raises(ValueError, match="user's to change"):
        commit_config(
            _ctx(config, via),
            _with(config, {**entry, "name": "other", "setup_approvers": approvers}),
        )


@pytest.mark.parametrize("via", RECOGNIZED)
def test_an_agent_cannot_remove_or_swap_an_approver_either(config: GatewayConfig, via: str) -> None:
    config.channels = _with(config, {**TELEGRAM, "setup_approvers": ["111"]}).channels
    persist_config(config)

    for approvers in ([], ["222"], ["111", "222"]):
        with pytest.raises(ValueError, match="setup_approvers"):
            commit_config(
                _ctx(config, via), _with(config, {**TELEGRAM, "setup_approvers": approvers})
            )
    assert config.channels.channels[0].setup_approvers == ["111"]
    # Unrelated edits to the same entry stay allowed.
    commit_config(
        _ctx(config, via), _with(config, {**TELEGRAM, "setup_approvers": ["111"], "enabled": False})
    )


@pytest.mark.parametrize(("entry", "approvers"), EDITS)
def test_the_operator_can_set_approvers(
    config: GatewayConfig, entry: dict[str, Any], approvers: list[str]
) -> None:
    commit_config(_ctx(config, None), _with(config, {**entry, "setup_approvers": approvers}))

    assert config.channels.channels[0].setup_approvers == approvers


@pytest.mark.parametrize(("entry", "approvers"), EDITS)
def test_a_console_that_proved_nothing_cannot_name_approvers(
    config: GatewayConfig, entry: dict[str, Any], approvers: list[str]
) -> None:
    """An unbound writer could otherwise add itself and approve what an agent proposed."""
    config.channels = _with(config, entry).channels
    persist_config(config)
    before = list(config.channels.channels[0].setup_approvers)
    with pytest.raises(ValueError, match="setup_approvers"):
        commit_config(
            _ctx(config, "unbound"), _with(config, {**entry, "setup_approvers": approvers})
        )
    assert config.channels.channels[0].setup_approvers == before


# ── Doctor ───────────────────────────────────────────────────────────────────


def _entry(**fields: Any) -> dict[str, Any]:
    model = ChannelsConfig.model_validate({"channels": [fields]}).channels[0]
    return model.model_dump(mode="python")


def _ids(findings: list[Any]) -> list[str]:
    return [finding.id for finding in findings]


def _paired(*pairs: tuple[str, str]) -> Any:
    return lambda channel, sender: (channel, sender) in pairs


def test_doctor_is_quiet_for_an_admitted_approver_on_a_channel_with_buttons() -> None:
    entries = [
        _entry(**{**SLACK, "setup_approvers": ["U0ONE"]}),
        _entry(**{**TELEGRAM, "setup_approvers": ["111"]}),
    ]

    assert setup_approver_findings(entries, paired=_paired(("tg", "111"))) == []


def test_doctor_flags_an_approver_the_channel_does_not_admit() -> None:
    entries = [_entry(**{**SLACK, "setup_approvers": ["U0ONE", "U0STRANGER"]})]

    [finding] = setup_approver_findings(entries, paired=_paired())

    assert finding.id == "channel.sl.setup_approver_not_admitted"
    assert finding.severity == "warn"
    assert finding.evidence["notAdmitted"] == ["U0STRANGER"]


def test_a_telegram_approver_must_hold_a_pairing_grant() -> None:
    entries = [_entry(**{**TELEGRAM, "setup_approvers": ["111"]})]

    assert _ids(setup_approver_findings(entries, paired=_paired())) == [
        "channel.tg.setup_approver_not_admitted"
    ]


def test_a_paired_slack_approver_counts_as_admitted_when_pairing_is_on() -> None:
    entries = [_entry(**{**SLACK, "pairing_enabled": True, "setup_approvers": ["U0NEW"]})]

    assert setup_approver_findings(entries, paired=_paired(("sl", "U0NEW"))) == []


def test_doctor_notes_that_email_has_no_buttons() -> None:
    entries = [_entry(**{**EMAIL, "setup_approvers": ["boss@example.com"]})]

    [finding] = setup_approver_findings(entries, paired=_paired())

    assert finding.id == "channel.mail.setup_approvers_no_buttons"
    assert finding.severity == "info"
    assert "/approve-setup" in finding.detail and "console" in finding.detail


def test_doctor_flags_an_email_approver_that_is_not_an_allowed_sender() -> None:
    entries = [_entry(**{**EMAIL, "setup_approvers": ["stranger@example.com"]})]

    assert _ids(setup_approver_findings(entries, paired=_paired())) == [
        "channel.mail.setup_approvers_no_buttons",
        "channel.mail.setup_approver_not_admitted",
    ]


def test_doctor_flags_approvers_on_a_channel_type_that_cannot_approve() -> None:
    entries = [{"name": "ws", "type": "websocket", "enabled": True, "setup_approvers": ["1"]}]

    [finding] = setup_approver_findings(entries, paired=_paired())

    assert finding.id == "channel.ws.setup_approvers_unsupported"
    assert finding.severity == "warn"


def test_doctor_flags_an_approver_that_is_a_chat_id_not_a_user_id() -> None:
    entries = [_entry(**{**TELEGRAM, "setup_approvers": ["-1001234567890"]})]

    assert "channel.tg.setup_approver_invalid_id" in _ids(
        setup_approver_findings(entries, paired=_paired())
    )


def test_doctor_ignores_disabled_channels_and_empty_lists() -> None:
    entries = [
        _entry(**{**SLACK, "enabled": False, "setup_approvers": ["U0STRANGER"]}),
        _entry(**SLACK),
    ]

    assert setup_approver_findings(entries, paired=_paired()) == []


@pytest.mark.parametrize(
    ("kind", "value", "ok"),
    [
        ("telegram", "123456", True),
        ("telegram", "-100123", False),
        ("telegram", "@bob", False),
        ("slack", "U0ABC123", True),
        ("slack", "W0ABC123", True),
        ("slack", "C0ABC123", False),
        ("slack", "G0ABC123", False),
        ("discord", "222000000000000001", True),
        ("discord", "12", False),
        ("email", "a@b.co", True),
        ("email", "not-an-address", False),
        ("terminal", "1", False),
    ],
)
def test_approver_ids_must_look_like_user_ids(kind: str, value: str, ok: bool) -> None:
    assert valid_setup_approver_id(kind, value) is ok


def test_an_unreadable_pairing_store_is_not_a_reason_to_warn() -> None:
    entries = [_entry(**{**TELEGRAM, "setup_approvers": ["111"]})]

    def unreadable(channel: str, sender: str) -> None:
        return None  # the store could not be read: neither paired nor refused

    assert setup_approver_findings(entries, paired=unreadable) == []


def test_an_approver_in_the_allowlist_with_stray_spaces_is_admitted() -> None:
    entry = _entry(**{**SLACK, "setup_approvers": ["U0ONE"]})
    entry["allowed_user_ids"] = [" U0ONE "]

    assert setup_approver_findings([entry], paired=_paired()) == []


def test_slack_approvers_are_upper_cased_and_email_ones_lower_cased() -> None:
    slack = _entry(**{**SLACK, "setup_approvers": "u0one, U0TWO ,u0one"})
    email = _entry(**{**EMAIL, "setup_approvers": ["Boss@Example.com"]})

    assert slack["setup_approvers"] == ["U0ONE", "U0TWO"]
    assert email["setup_approvers"] == ["boss@example.com"]
