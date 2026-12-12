"""Which model a turn runs on a subscription CLI provider.

A CLI provider runs ``--model <id>`` on one CLI, but model ids reach it from
everywhere: an agent's ``model`` and a session pin (bare ids, often written
for the provider the gateway ran on before), Pilot Router tiers (often left
behind by a provider switch), the chat bar's model pick. Before this, an
agent's ``gpt-6.2-sol`` went to ``claude --model``, and every route collapsed
to ``llm.model``, so neither agent models nor the router nor the chat bar's
pick changed what ran.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agentos.cli_provider_models import cli_model_for, cli_tier_model
from agentos.engine.pipeline import TurnContext
from agentos.engine.runtime import _derive_router_tier_fallbacks
from agentos.engine.turn_runner.prompt_assembler_stage import _explicit_model_for_primary
from agentos.gateway.config import GatewayConfig, _router_tier_profile_defaults
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.onboarding.mutations import _reconcile_router_profile_for_provider
from agentos.onboarding.provider_specs import get_provider_setup_spec
from agentos.provider.selector import ModelSelector, ProviderConfig, SelectorConfig
from agentos.router_control import RouterControlHoldStore


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("claude_cli", "sonnet", "sonnet"),
        ("claude_cli", "Opus", "opus"),
        ("claude_cli", "claude-haiku-5.5", "claude-haiku-5-5"),
        ("claude_cli", "anthropic/claude-opus-5.5", "claude-opus-5-5"),
        ("claude_cli", "claude-sonnet-4-6", "claude-sonnet-4-6"),
        ("claude_cli", "gpt-6.2-sol", None),
        ("claude_cli", "openai/gpt-6-luna", None),
        ("claude_cli", "", None),
        ("codex_cli", "gpt-6.2-sol", "gpt-6.2-sol"),
        ("codex_cli", "openai/gpt-6-luna", "gpt-6-luna"),
        ("codex_cli", "o4-mini", "o4-mini"),
        ("codex_cli", "claude-haiku-5.5", None),
        ("codex_cli", "sonnet", None),
        ("openrouter", "sonnet", None),
    ],
)
def test_cli_model_for(provider: str, model: str, expected: str | None) -> None:
    assert cli_model_for(provider, model) == expected


def test_cli_tier_model_keeps_the_cli_own_tiers_verbatim() -> None:
    assert cli_tier_model(
        "claude_cli", tier_name="c1", tier_provider="claude_cli", model="my-alias"
    ) == ("my-alias", False)


def test_cli_tier_model_maps_a_foreign_tier_to_the_profile_tier() -> None:
    assert cli_tier_model(
        "claude_cli", tier_name="c3", tier_provider="surplus", model="gpt-6.2-sol"
    ) == ("opus", True)
    assert cli_tier_model(
        "codex_cli", tier_name="c0", tier_provider="surplus", model="claude-haiku-5.5"
    ) == ("gpt-6-luna", True)


def test_cli_tier_model_falls_back_to_llm_model_for_an_unknown_tier() -> None:
    assert cli_tier_model(
        "claude_cli",
        tier_name="c9",
        tier_provider="surplus",
        model="gpt-6-luna",
        fallback_model="sonnet",
    ) == ("sonnet", True)


# --- Tier profiles ----------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "c0", "c3"),
    [("claude_cli", "haiku", "opus"), ("codex_cli", "gpt-6-luna", "gpt-6.3-astra")],
)
def test_cli_providers_have_a_router_tier_profile(provider: str, c0: str, c3: str) -> None:
    tiers = _router_tier_profile_defaults(provider)

    assert tiers["c0"]["model"] == c0
    assert tiers["c3"]["model"] == c3
    assert all(tier["provider"] == provider for tier in tiers.values())
    assert tiers["image_model"]["image_only"] is True
    assert tiers["image_model"]["supports_image"] is True


def test_a_hand_edited_cli_config_with_default_tiers_gets_the_cli_profile() -> None:
    config = GatewayConfig(llm={"provider": "claude_cli", "model": "sonnet", "api_key": ""})

    assert config.agentos_router.tier_profile == "claude_cli"
    assert config.agentos_router.tiers["c3"]["model"] == "opus"


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
def test_switching_to_a_cli_provider_adopts_its_tier_profile(provider: str) -> None:
    # Before: a CLI was pinned like a local server, every tier on one model.
    config = GatewayConfig(llm={"provider": "openrouter", "api_key": "sk-or-x"})
    config.llm.provider = provider

    _reconcile_router_profile_for_provider(
        config, provider, model="m", old_provider="openrouter", old_model=""
    )

    assert config.agentos_router.enabled is True
    assert config.agentos_router.tier_profile == provider
    assert {tier["provider"] for tier in config.agentos_router.tiers.values()} == {provider}


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
def test_cli_onboarding_spec_offers_the_router_and_still_requires_a_model(
    provider: str,
) -> None:
    spec = get_provider_setup_spec(provider)
    fields = {field.name: field for field in spec.fields}

    assert spec.router_supported is True
    # With the router off every turn runs llm.model: it cannot be blank.
    assert fields["model"].required is True


# --- Explicit models: agent model, session pin -------------------------------


def _selector(provider: str, model: str) -> ModelSelector:
    return ModelSelector(SelectorConfig(primary=ProviderConfig(provider=provider, model=model)))


def test_selector_respells_a_claude_model_for_claude_cli() -> None:
    selector = _selector("claude_cli", "sonnet")

    selector.override_model("claude-haiku-5.5")

    assert selector.current_config.model == "claude-haiku-5-5"


def test_selector_keeps_the_configured_model_for_one_the_cli_cannot_run() -> None:
    selector = _selector("claude_cli", "sonnet")

    selector.override_model("gpt-6.2-sol")

    assert selector.current_config.model == "sonnet"


def test_selector_leaves_other_providers_alone() -> None:
    selector = _selector("openrouter", "openai/gpt-6-luna")

    selector.override_model("gpt-6.2-sol")

    assert selector.current_config.model == "gpt-6.2-sol"


def test_explicit_model_for_a_cli_primary() -> None:
    claude = _selector("claude_cli", "sonnet")
    codex = _selector("codex_cli", "gpt-6-luna")

    assert _explicit_model_for_primary("opus", claude) == "opus"
    assert _explicit_model_for_primary("claude-haiku-5.5", claude) == "claude-haiku-5-5"
    # Dropped: the router or llm.model picks instead of the turn failing.
    assert _explicit_model_for_primary("gpt-6.2-sol", claude) == ""
    assert _explicit_model_for_primary("claude-haiku-5.5", codex) == ""
    assert _explicit_model_for_primary("gpt-6.2-sol", codex) == "gpt-6.2-sol"
    assert _explicit_model_for_primary("gpt-6.2-sol", _selector("surplus", "x")) == "gpt-6.2-sol"
    assert _explicit_model_for_primary(None, claude) == ""


def test_router_failover_stays_on_the_cli() -> None:
    # Leftover Surplus tiers used to become Surplus fallbacks with no key.
    config = GatewayConfig(
        llm={"provider": "claude_cli", "model": "sonnet", "api_key": ""},
        agentos_router={
            "enabled": True,
            "tiers": {
                "c0": {"provider": "surplus", "model": "gpt-6-luna"},
                "c1": {"provider": "surplus", "model": "gpt-6-luna"},
                "c3": {"provider": "surplus", "model": "gpt-6.2-sol"},
            },
        },
    )
    turn = TurnContext(
        message="hi",
        session_key="s",
        config=config,
        provider=None,
        model="sonnet",
        tool_defs=[],
        system_prompt="",
        metadata={"routing_applied": True, "routed_tier": "c1"},
    )

    fallbacks = _derive_router_tier_fallbacks(turn, _selector("claude_cli", "sonnet"))

    assert fallbacks is not None
    assert {cfg.provider for cfg in fallbacks} == {"claude_cli"}
    # c1 fails over to c0, then c3: each as the CLI runs that tier.
    assert [cfg.model for cfg in fallbacks] == ["haiku", "opus"]


# --- RPC: models.list, router.hold.get ---------------------------------------


def _rpc_ctx(provider: str, *, router_tiers: dict | None = None) -> RpcContext:
    ctx = RpcContext(conn_id="test")
    ctx.config = SimpleNamespace(llm=SimpleNamespace(provider=provider, model="sonnet"))
    ctx.model_catalog = SimpleNamespace(list_models=lambda: [])
    if router_tiers is not None:
        ctx.turn_runner = SimpleNamespace(
            router_control_hold_store=RouterControlHoldStore(),
            router_control_config=SimpleNamespace(
                enabled=True, default_tier="c1", tiers=router_tiers
            ),
        )
    return ctx


def _call(method: str, params: dict, ctx: RpcContext):
    result = asyncio.run(get_dispatcher().dispatch("r1", method, params, ctx))
    assert result.error is None, result.error
    return result.payload


@pytest.mark.parametrize(
    ("provider", "expected"),
    [("claude_cli", {"sonnet", "opus", "haiku", "fable"}), ("codex_cli", {"gpt-6.2-sol"})],
)
def test_models_list_offers_a_cli_models_before_it_is_the_active_provider(
    provider: str, expected: set[str]
) -> None:
    # The provider form asks for the provider being picked, not the running one.
    models = _call("models.list", {"provider": provider}, _rpc_ctx("openrouter"))

    assert expected <= {m["id"] for m in models}
    assert {m["provider"] for m in models} == {provider}


def test_router_hold_get_names_the_models_a_cli_runs() -> None:
    ctx = _rpc_ctx(
        "claude_cli",
        router_tiers={
            "c0": {"provider": "surplus", "model": "gpt-6-luna"},
            "c3": {"provider": "claude_cli", "model": "opus"},
            "image_model": {
                "provider": "surplus",
                "model": "gpt-6-luna",
                "supports_image": True,
                "image_only": True,
            },
        },
    )

    payload = _call("router.hold.get", {"key": "agent:main:main"}, ctx)

    tiers = {tier["tier"]: tier for tier in payload["tiers"]}
    assert tiers["c0"]["model"] == "haiku"
    assert tiers["c0"]["provider"] == "claude_cli"
    assert tiers["c3"]["model"] == "opus"
    assert payload["imageTiers"][0]["model"] == "sonnet"


def test_a_chat_bar_model_pin_validates_against_the_cli_models() -> None:
    ctx = _rpc_ctx("claude_cli", router_tiers={"c1": {"provider": "surplus", "model": "x"}})

    payload = _call("router.hold.set", {"key": "agent:main:main", "model": "opus"}, ctx)

    assert payload["model"] == "opus"
