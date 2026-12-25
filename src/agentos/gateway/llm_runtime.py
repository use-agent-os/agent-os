"""Runtime LLM provider credential resolution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentos.gateway.config import GatewayConfig
    from agentos.provider.selector import ModelSelector

OPENROUTER_DEFAULT_PROVIDER_ROUTING = {
    "anthropic/claude-haiku-5.5": "anthropic",
    "anthropic/claude-sonnet-5.6": "anthropic",
    "anthropic/claude-opus-5.6": "anthropic",
    # Prior tier defaults — kept pinned for configs written before the
    # current defaults; existing installs keep using these ids.
    "anthropic/claude-sonnet-5.5": "anthropic",
    "anthropic/claude-opus-5.5": "anthropic",
    "deepseek/deepseek-v4-flash": "deepseek",
    "minimax/minimax-m3": "minimax",
    "z-ai/glm-5.3": "z-ai",
    "z-ai/glm-5.2": "z-ai",
    "anthropic/claude-opus-5": "anthropic",
    "anthropic/claude-opus-4.8": "anthropic",
    "z-ai/glm-5.1": "z-ai",
    "anthropic/claude-opus-4.7": "anthropic",
    "moonshotai/kimi-k2.6": "moonshotai",
}


@dataclass(frozen=True)
class LlmRuntimeConfig:
    provider: str
    model: str
    api_key: str
    base_url: str
    proxy: str
    provider_routing: dict[str, str]
    api_key_from_env: bool = False
    base_url_from_env: bool = False


def provider_base_url_env_name(provider: str) -> str:
    from agentos.provider.registry import get_provider_spec

    spec = get_provider_spec(provider)
    if spec.env_key.endswith("_API_KEY"):
        return f"{spec.env_key.removesuffix('_API_KEY')}_BASE_URL"
    normalized = spec.provider_id.upper().replace("-", "_")
    return f"{normalized}_BASE_URL"


def _resolve_provider_routing(provider: str, configured: Any) -> dict[str, str]:
    routing = dict(configured or {})
    if provider != "openrouter":
        return routing
    return {**OPENROUTER_DEFAULT_PROVIDER_ROUTING, **routing}


def resolve_llm_runtime_config(config: Any) -> LlmRuntimeConfig:
    """Resolve provider credentials from provider-specific env before config."""
    from agentos.provider.registry import get_provider_spec

    llm = config.llm
    provider = str(llm.provider or "").strip().lower()
    spec = get_provider_spec(provider)
    runtime_secret_paths: set[str] = getattr(config, "_runtime_secret_paths", set())
    explicit_api_key = llm.api_key if "llm.api_key" not in runtime_secret_paths else ""
    api_key_env_name = "" if explicit_api_key else (getattr(llm, "api_key_env", "") or spec.env_key)
    base_url_env_name = provider_base_url_env_name(provider)
    env_api_key = os.environ.get(api_key_env_name, "") if api_key_env_name else ""
    env_base_url = os.environ.get(base_url_env_name, "")
    api_key = explicit_api_key or env_api_key or llm.api_key
    base_url = env_base_url or llm.base_url or spec.default_base_url
    proxy = os.environ.get("AGENTOS_LLM_PROXY", "") or getattr(llm, "proxy", "")

    llm.provider = provider
    llm.api_key = api_key
    llm.base_url = base_url
    llm.proxy = proxy
    if env_api_key and hasattr(config, "mark_runtime_secret"):
        config.mark_runtime_secret("llm.api_key")

    return LlmRuntimeConfig(
        provider=provider,
        model=llm.model,
        api_key=api_key,
        base_url=base_url,
        proxy=proxy,
        provider_routing=_resolve_provider_routing(
            provider,
            getattr(llm, "provider_routing", {}),
        ),
        api_key_from_env=bool(env_api_key),
        base_url_from_env=bool(env_base_url),
    )


def agent_llm_runtime(
    config: GatewayConfig, selector: ModelSelector | None, agent_id: str
) -> tuple[GatewayConfig, ModelSelector | None]:
    """Bind an explicit agent route without mutating the gateway or its fallback chain."""
    from agentos.agents.scope import resolve_agent_model, resolve_agent_provider

    provider = resolve_agent_provider(agent_id, config)
    if not provider:
        return config, selector

    from agentos.gateway.config import ProviderProfileConfig
    from agentos.provider.registry import get_provider_spec
    from agentos.provider.selector import ModelSelector, ProviderConfig, SelectorConfig

    model = resolve_agent_model(agent_id, config)
    # Only install-wide tuning survives a provider change. In particular, never
    # forward the active provider's key, URL, routing preferences or proxy.
    if provider == config.llm.provider:
        llm = config.llm.model_copy(update={"model": model})
    else:
        profile = config.provider_profiles.get(provider) or ProviderProfileConfig()
        llm = config.llm.model_copy(
            update={
                **profile.model_dump(exclude={"router"}),
                "provider": provider,
                "model": model,
                "api_key": "",
            }
        )

    scoped = config.model_copy(
        update={
            "llm": llm,
            "agentos_router": config.agentos_router.model_copy(update={"enabled": False}),
        }
    )
    # resolve_llm_runtime_config records env-sourced keys on the config.
    scoped.inherit_runtime_secrets(config)
    runtime = resolve_llm_runtime_config(scoped)
    spec = get_provider_spec(provider)
    if (spec.requires_api_key() and not runtime.api_key) or (
        spec.requires_base_url() and not runtime.base_url
    ):
        return scoped, None

    primary = ProviderConfig(
        provider=provider,
        model=runtime.model,
        api_key=runtime.api_key,
        base_url=runtime.base_url.removesuffix("/v1"),
        proxy=runtime.proxy,
        provider_routing=runtime.provider_routing,
    )
    return scoped, ModelSelector(
        SelectorConfig(primary=primary), breaker=getattr(selector, "circuit_breaker", None)
    )
