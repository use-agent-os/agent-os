"""The CLI providers as seen by the rest of AgentOS: registry, onboarding,
config, failure classification and diagnostics."""

from __future__ import annotations

from typing import Any

import pytest
from cli_provider_helpers import FAKE_ARGV

from agentos.gateway.config import GatewayConfig
from agentos.health.evaluator import evaluate_provider
from agentos.onboarding.provider_specs import get_provider_setup_spec, provider_catalog_payload
from agentos.provider.cli import CliProvider, configure_cli_providers, settings_for
from agentos.provider.cli.doctor import diagnose_cli
from agentos.provider.failures import (
    ProviderFailureKind,
    ProviderRecoveryAction,
    classify_provider_error,
    decide_recovery_action,
)
from agentos.provider.protocol import LLMProvider, provider_metadata
from agentos.provider.registry import (
    get_provider_spec,
    is_cli_provider,
    is_local_provider,
)
from agentos.provider.selector import ModelSelector, ProviderConfig, SelectorConfig, build_provider

CLI_IDS = ("claude_cli", "codex_cli")


@pytest.fixture(autouse=True)
def _default_settings() -> Any:
    yield
    configure_cli_providers(None)


@pytest.mark.parametrize("provider_id", CLI_IDS)
def test_registry_spec_needs_only_a_model(provider_id: str) -> None:
    spec = get_provider_spec(provider_id)

    assert spec.backend == "cli"
    assert spec.runtime_supported is True
    assert spec.required_fields == frozenset({"model"})
    assert spec.env_key == "" and spec.default_base_url == ""
    assert spec.requires_api_key() is False
    assert spec.requires_base_url() is False
    assert is_cli_provider(provider_id)
    # One configured model and no per-token price: routed like a local provider.
    assert is_local_provider(provider_id)
    assert not is_cli_provider("openrouter")


@pytest.mark.parametrize("provider_id", CLI_IDS)
def test_selector_builds_a_cli_provider_without_a_key(provider_id: str) -> None:
    provider = build_provider(provider_id, "some-model")

    assert isinstance(provider, CliProvider)
    assert isinstance(provider, LLMProvider)
    meta = provider_metadata(provider)
    assert (meta.provider_name, meta.provider_kind, meta.model) == (
        provider_id,
        provider_id,
        "some-model",
    )
    # A base URL or key left over from another provider is simply not used.
    stray = build_provider(
        provider_id, "m", api_key="sk-x", base_url="https://openrouter.ai/api/v1"
    )
    assert isinstance(stray, CliProvider)

    selector = ModelSelector(
        SelectorConfig(
            primary=ProviderConfig(provider=provider_id, model="m"),
            fallbacks=[ProviderConfig(provider="ollama", model="llama3")],
        )
    )
    assert isinstance(selector.resolve(), CliProvider)
    assert selector.has_fallback()


async def test_list_models_names_the_cli_models() -> None:
    claude = await build_provider("claude_cli", "sonnet").list_models()
    codex = await build_provider("codex_cli", "x").list_models()

    assert {"sonnet", "opus", "haiku"} <= {m.model_id for m in claude}
    assert all(m.provider == "claude_cli" for m in claude)
    assert codex and all(m.provider == "codex_cli" for m in codex)


def test_onboarding_offers_both_with_a_login_instead_of_a_key() -> None:
    claude = get_provider_setup_spec("claude_cli")
    codex = get_provider_setup_spec("codex_cli")

    assert claude.label == "Claude Code (subscription)"
    assert codex.label == "Codex CLI (ChatGPT subscription)"
    for spec, login in ((claude, "claude auth login"), (codex, "codex login")):
        assert spec.runtime_supported is True
        assert spec.requires_api_key is False and spec.requires_base_url is False
        assert spec.deployment == "local"
        assert spec.default_direct_model
        assert any(login in need for need in spec.what_you_need)
        fields = {field.name: field for field in spec.fields}
        assert fields["model"].required is True
        assert fields["api_key"].required is False
    offered = {row["providerId"] for row in provider_catalog_payload()}
    assert set(CLI_IDS) <= offered


def test_cli_error_codes_map_onto_recovery_actions() -> None:
    def kind(code: str) -> ProviderFailureKind:
        return classify_provider_error("claude_cli", None, code, "whatever the text says")

    assert kind("cli_not_logged_in") is ProviderFailureKind.AUTH_INVALID
    assert kind("cli_usage_limit") is ProviderFailureKind.RATE_LIMITED
    assert kind("cli_binary_missing") is ProviderFailureKind.UNSUPPORTED_FEATURE
    assert kind("cli_model_not_found") is ProviderFailureKind.MODEL_NOT_FOUND
    assert kind("cli_overloaded") is ProviderFailureKind.PROVIDER_OVERLOADED
    assert kind("cli_timeout") is ProviderFailureKind.TRANSPORT_TRANSIENT
    assert kind("cli_protocol_error") is ProviderFailureKind.MALFORMED_RESPONSE
    # A spent limit or a missing CLI moves on to the fallback provider; a CLI
    # that is not logged in is a configuration error, like a bad API key.
    assert (
        decide_recovery_action(kind("cli_usage_limit")) is ProviderRecoveryAction.FALLBACK_PROVIDER
    )
    assert (
        decide_recovery_action(kind("cli_binary_missing"))
        is ProviderRecoveryAction.FALLBACK_PROVIDER
    )
    assert decide_recovery_action(kind("cli_not_logged_in")) is ProviderRecoveryAction.FAIL_CONFIG
    assert decide_recovery_action(kind("cli_timeout")) is ProviderRecoveryAction.RETRY_THEN_FALLBACK
    # The generic code is classified by its message, like any provider error.
    overflow = classify_provider_error("codex_cli", None, "cli_error", "prompt is too long")
    assert overflow is ProviderFailureKind.CONTEXT_OVERFLOW


def test_config_section_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    config = GatewayConfig()
    assert config.cli_providers.claude_cli.command == ""
    assert config.cli_providers.codex_cli.allow_api_key_env is False
    assert config.cli_providers.claude_cli.tool_wait_timeout_s == 1800.0
    assert settings_for("claude_cli").reseed_max_chars == 12_000

    config = GatewayConfig(
        cli_providers={
            "claude_cli": {
                "command": "/opt/claude/bin/claude",
                "extra_args": ["--debug"],
                "fresh_timeout_s": 90,
                "allow_api_key_env": True,
            },
            "codex_cli": {"tool_wait_timeout_s": 60, "reseed_max_chars": 0},
        }
    )
    configure_cli_providers(config.cli_providers)

    claude = settings_for("claude_cli")
    assert claude.command == "/opt/claude/bin/claude"
    assert claude.extra_args == ("--debug",)
    assert claude.fresh_timeout_s == 90.0 and claude.allow_api_key_env is True
    codex = settings_for("codex_cli")
    assert codex.tool_wait_timeout_s == 60.0 and codex.reseed_max_chars == 0
    assert codex.command == ""

    with pytest.raises(ValueError):
        GatewayConfig(cli_providers={"claude_cli": {"fresh_timeout_s": 0}})

    monkeypatch.setenv("AGENTOS_CLI_PROVIDERS_CODEX_CLI__COMMAND", "/usr/local/bin/codex")
    from agentos.gateway.config import CliProvidersConfig

    assert CliProvidersConfig().codex_cli.command == "/usr/local/bin/codex"


@pytest.mark.parametrize("provider_id", CLI_IDS)
async def test_diagnosis_reports_version_and_login_by_exit_code(
    provider_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if provider_id == "codex_cli":
        monkeypatch.setenv("FAKE_CLI_DIALECT", "codex")

    ok = await diagnose_cli(provider_id, argv_prefix=FAKE_ARGV)
    assert ok.found is True and ok.logged_in is True
    assert "9.9.9" in ok.version
    payload = ok.to_payload()
    # The status command's output (it names the account) is never captured.
    assert "example.invalid" not in str(payload)
    assert payload["loginHint"] in {"claude auth login", "codex login"}

    monkeypatch.setenv("FAKE_CLI_LOGGED_OUT", "1")
    logged_out = await diagnose_cli(provider_id, argv_prefix=FAKE_ARGV)
    assert logged_out.found is True and logged_out.logged_in is False


async def test_diagnosis_of_a_missing_binary() -> None:
    from agentos.provider.cli import CliProviderSettings

    class _Section:
        claude_cli = CliProviderSettings(command="agentos-test-no-such-cli-binary")
        codex_cli = None

    configure_cli_providers(_Section())

    missing = await diagnose_cli("claude_cli")

    assert missing.found is False and missing.logged_in is None
    assert missing.command == "agentos-test-no-such-cli-binary"


def _status_row(cli: dict[str, Any]) -> dict[str, Any]:
    return {
        "activeProvider": "claude_cli",
        "providers": [
            {
                "providerId": "claude_cli",
                "active": True,
                "configured": True,
                "buildable": True,
                "model": "sonnet",
                "requiresApiKey": False,
                "cli": cli,
            }
        ],
    }


def test_doctor_findings_for_the_cli() -> None:
    def ids(cli: dict[str, Any]) -> list[str]:
        return [finding.id for finding in evaluate_provider(_status_row(cli))]

    healthy = {"command": "claude", "found": True, "version": "2.1", "loggedIn": True}
    assert ids(healthy) == ["provider.active.ready"]
    # A status check that could not run is not reported as a logout.
    assert "provider.cli.not_logged_in" not in ids({**healthy, "loggedIn": None})

    missing = evaluate_provider(_status_row({"command": "claude", "found": False}))
    finding = next(f for f in missing if f.id == "provider.cli.binary_missing")
    assert finding.severity == "error"
    assert "claude" in finding.detail

    logged_out = evaluate_provider(
        _status_row({**healthy, "loggedIn": False, "loginHint": "claude auth login"})
    )
    finding = next(f for f in logged_out if f.id == "provider.cli.not_logged_in")
    assert finding.severity == "error"
    assert finding.fix_steps[0].command == "claude auth login"
