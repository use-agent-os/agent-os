"""Model selector with fallback chain and config-driven provider resolution."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from agentos.cli_provider_models import cli_model_for

from .anthropic import AnthropicProvider
from .circuit_breaker import (
    BreakerState,
    ProviderBreakerStatus,
    ProviderCircuitBreaker,
)
from .failures import ProviderFailureKind
from .ollama import OllamaProvider
from .openai import OpenAIProvider
from .openai_responses import OpenAIResponsesProvider
from .protocol import LLMProvider, ProviderPlugin, resolve_failover_chain
from .registry import (
    UnknownProviderError,
    get_provider_spec,
    is_cli_provider,
    openrouter_url_refusal,
)
from .retry_after import DEFAULT_RETRY_AFTER_CAP_SECONDS


@dataclass
class ProviderConfig:
    """Runtime configuration for a single provider."""

    provider: str  # "anthropic" | "openai" | "ollama"
    model: str
    api_key: str = ""
    base_url: str = ""
    org_id: str = ""
    proxy: str = ""  # explicit HTTP proxy URL
    provider_routing: dict[str, str] = field(default_factory=dict)
    #: Provider whose credential ``api_key`` is, when not ``provider`` itself:
    #: a router tier naming another provider runs on the primary's key.
    credential_provider: str = ""


@dataclass
class SelectorConfig:
    """Full model selection config: primary + ordered fallback chain."""

    primary: ProviderConfig
    fallbacks: list[ProviderConfig] = field(default_factory=list)


class ProviderBuildError(Exception):
    """Raised when a provider cannot be instantiated."""


def _unsupported_runtime_message(provider: str) -> str:
    return f"Provider '{provider}' is registered but runtime support is not enabled in this wave"


def _missing_base_url_message(provider: str) -> str:
    return f"Provider '{provider}' requires an explicit base_url"


def _build_provider(cfg: ProviderConfig) -> LLMProvider:
    """Instantiate the correct provider class from a ProviderConfig."""
    try:
        spec = get_provider_spec(cfg.provider)
    except UnknownProviderError as exc:
        raise ProviderBuildError(str(exc)) from exc

    if not spec.runtime_supported:
        raise ProviderBuildError(_unsupported_runtime_message(cfg.provider))

    if spec.backend == "cli":
        # The CLI owns its login and its endpoint: a key, base URL or proxy
        # left in the config from another provider is not used, so there is
        # nothing to refuse either.
        from .cli import CliProvider

        return CliProvider(spec.provider_id, cfg.model)

    base_url = cfg.base_url or spec.default_base_url

    # A key (and the conversation) goes only where its provider serves it:
    # never another provider's to OpenRouter, as an OpenRouter base_url left
    # in place after the provider changed would. Checked before any client.
    refusal = openrouter_url_refusal(
        cfg.credential_provider or spec.provider_id, base_url, cfg.api_key
    )
    if refusal:
        raise ProviderBuildError(refusal)

    if not base_url and spec.provider_id in {"azure", "vllm"}:
        raise ProviderBuildError(_missing_base_url_message(cfg.provider))

    match spec.backend:
        case "anthropic":
            kwargs: dict = {"api_key": cfg.api_key, "model": cfg.model}
            if base_url:
                kwargs["base_url"] = base_url
            if cfg.proxy:
                kwargs["proxy"] = cfg.proxy
            return AnthropicProvider(**kwargs)

        case "openai_compat":
            kwargs = {
                "api_key": cfg.api_key,
                "model": cfg.model,
                "provider_kind": spec.provider_kind,
            }
            if base_url:
                kwargs["base_url"] = base_url
            if cfg.org_id:
                kwargs["org_id"] = cfg.org_id
            if cfg.proxy:
                kwargs["proxy"] = cfg.proxy
            if cfg.provider_routing:
                kwargs["provider_routing"] = cfg.provider_routing
            return OpenAIProvider(**kwargs)

        case "openai_responses":
            kwargs = {
                "api_key": cfg.api_key,
                "model": cfg.model,
            }
            if base_url:
                kwargs["base_url"] = base_url
            if cfg.org_id:
                kwargs["org_id"] = cfg.org_id
            if cfg.proxy:
                kwargs["proxy"] = cfg.proxy
            return OpenAIResponsesProvider(**kwargs)

        case "ollama":
            kwargs = {"model": cfg.model}
            if base_url:
                kwargs["base_url"] = base_url
            if cfg.proxy:
                kwargs["proxy"] = cfg.proxy
            return OllamaProvider(**kwargs)

        case _:
            raise ProviderBuildError(_unsupported_runtime_message(cfg.provider))


class ModelSelector:
    """Resolves a provider from primary config with fallback chain support.

    Usage::

        selector = ModelSelector(SelectorConfig(
            primary=ProviderConfig("anthropic", "claude-sonnet-4-6", api_key="..."),
            fallbacks=[ProviderConfig("ollama", "llama3")],
        ))
        provider = selector.resolve()  # returns primary
        # on failure, call selector.next_fallback() to get next in chain
    """

    def __init__(
        self,
        config: SelectorConfig,
        plugin: ProviderPlugin | None = None,
        breaker: ProviderCircuitBreaker | None = None,
    ) -> None:
        self._config = config
        self._chain: list[ProviderConfig] = [config.primary, *config.fallbacks]
        self._index = 0
        self._plugin = plugin
        # Breaker state has to outlive a single turn — ``clone()`` shares this
        # instance so every turn sees the failures the previous ones recorded.
        self._breaker = breaker if breaker is not None else ProviderCircuitBreaker()
        # Chain index this selector already holds breaker admission for. A turn
        # may call ``resolve()`` more than once (e.g. again after
        # ``override_model``); re-asking the breaker would find the half-open
        # probe this very turn was granted already in flight and wrongly skip
        # to the fallback, burning a probe per turn so the primary never
        # recovers.
        self._admitted_index: int | None = None

    @property
    def circuit_breaker(self) -> ProviderCircuitBreaker:
        """Shared per-provider health breaker (also shared with clones)."""
        return self._breaker

    def resolve(self) -> LLMProvider:
        """Return the current provider, skipping links whose breaker is open.

        This is the health-aware half of failover: during a provider outage a
        fresh turn starts on the first chain link the breaker still admits
        instead of paying the dead primary's timeout again.
        """
        self._index = self._first_admitted_index(self._index)
        return _build_provider(self._chain[self._index])

    def _first_admitted_index(self, start: int) -> int:
        """First index at or after ``start`` the breaker admits.

        Falls back to ``start`` when every remaining link is in cooldown —
        a provider in cooldown still beats no provider at all.
        """
        if self._admitted_index is not None and self._admitted_index >= start:
            return self._admitted_index
        for index in range(start, len(self._chain)):
            if self._breaker.allow(self._chain[index].provider):
                self._admitted_index = index
                return index
        self._admitted_index = start
        return start

    @property
    def primary_provider_id(self) -> str:
        """Configured provider id of the chain's primary link (``llm.provider``)."""
        return self._chain[0].provider

    @property
    def active_provider_id(self) -> str:
        """Configured provider id of the currently-active chain link.

        This is the operator-facing identity (e.g. ``"openrouter"``,
        ``"deepseek"``) — distinct from the wire-protocol backend class that
        serves it. OpenAI-compatible providers all run through
        ``OpenAIProvider``, whose ``provider_name`` is the generic ``"openai"``;
        surfacing that would mislabel an OpenRouter deployment as OpenAI.
        """
        return self._chain[self._index].provider

    def has_fallback(self) -> bool:
        """True if there is at least one more fallback available."""
        return self._index < len(self._chain) - 1

    def next_fallback(self) -> LLMProvider:
        """Advance to the next fallback and return it.

        Raises IndexError if no more fallbacks are available.
        """
        if not self.has_fallback():
            raise IndexError("No more provider fallbacks available")
        # Reactive failover needs a *strict* advance: the held admission belongs
        # to the link that just failed, so re-checking it would hand back the
        # same provider.
        self._admitted_index = None
        self._index = self._first_admitted_index(self._index + 1)
        return _build_provider(self._chain[self._index])

    def record_provider_failure(
        self,
        kind: ProviderFailureKind | None = None,
        reason: str = "",
        *,
        retry_after_seconds: float | None = None,
        retry_after_cap_seconds: float = DEFAULT_RETRY_AFTER_CAP_SECONDS,
    ) -> BreakerState:
        """Count a failure against the currently-active chain link.

        A rate limit with a short ``retry_after_seconds`` hint is exempt; see
        :func:`~agentos.provider.circuit_breaker.trips_breaker`.
        """
        return self._breaker.record_failure(
            self.active_provider_id,
            kind=kind,
            reason=reason,
            retry_after_seconds=retry_after_seconds,
            retry_after_cap_seconds=retry_after_cap_seconds,
        )

    def record_provider_success(self) -> None:
        """Clear the currently-active chain link's failure history."""
        self._breaker.record_success(self.active_provider_id)

    def circuit_breaker_status(self, provider: str) -> ProviderBreakerStatus:
        """Side-effect-free breaker snapshot for one provider id."""
        return self._breaker.status(provider)

    def circuit_breaker_snapshot(self) -> list[ProviderBreakerStatus]:
        """Side-effect-free breaker snapshot for every tracked provider."""
        return self._breaker.snapshot()

    def next_fallback_after_failure(self, primary_failure: Exception) -> LLMProvider:
        """Advance to the next fallback, consulting ``plugin.failover_hook``.

        When a plugin is registered its ``failover_hook`` return value
        replaces the static fallback chain from ``SelectorConfig``. An
        empty chain raises ``IndexError`` exactly like ``next_fallback``.
        """
        chain = resolve_failover_chain(primary_failure, self._config, self._plugin)
        if not chain:
            raise IndexError("No more provider fallbacks available")
        rebuilt = [self._chain[0], *chain]
        # Same strict-advance rule as ``next_fallback``: when ``resolve()``
        # already skipped an open primary the active link is 1+, so restarting
        # the search at 1 would re-pick the link this call is failing over from.
        start = max(1, self._index + 1)
        # If every post-failure link is in cooldown the loop falls back to
        # ``start``, so this must be clamped to a real index — otherwise a
        # fully-consumed chain surfaces as a bare ``IndexError: list index out
        # of range`` from ``_first_admitted_index`` instead of the same clear
        # error ``next_fallback`` raises. Check against the rebuilt chain
        # BEFORE assigning it, so the failure path leaves the selector's state
        # untouched.
        if start >= len(rebuilt):
            raise IndexError("No more provider fallbacks available")
        self._chain = rebuilt
        self._admitted_index = None
        self._index = self._first_admitted_index(start)
        return _build_provider(self._chain[self._index])

    def override_model(
        self,
        model: str,
        fallbacks: list[ProviderConfig] | None = None,
    ) -> None:
        """Update the model on the primary provider config (for runtime switching).

        When ``fallbacks`` is provided, the selector's fallback chain is also updated
        (e.g. candidate router tier models that can be tried if the primary fails).
        The override is local to this selector: ``self._config`` is the same
        ``SelectorConfig`` object every ``clone()`` of the base selector shares,
        so it is replaced with a private copy instead of mutated in place --
        otherwise one turn's tier fallbacks would leak into every later clone.
        """
        if model and is_cli_provider(self._chain[0].provider):
            # A subscription CLI runs only its own vendor's models: an agent or
            # session model written for another provider (``gpt-6.2-sol`` on
            # ``claude_cli``) keeps the configured model instead of failing.
            model = cli_model_for(self._chain[0].provider, model) or ""
        if model and model != self._chain[0].model:
            self._chain[0] = replace(self._chain[0], model=model)
        if fallbacks is not None:
            previous = self._chain
            self._config = replace(self._config, fallbacks=list(fallbacks))
            self._chain = [self._chain[0], *fallbacks]
            self._rebase_onto_chain(previous)

    def _rebase_onto_chain(self, previous: list[ProviderConfig]) -> None:
        """Re-point the held position at the rebuilt chain, or drop it.

        ``_index`` and ``_admitted_index`` were computed against ``previous``.
        The breaker admission held there (possibly this turn's half-open
        probe) is per *provider*, so it follows the active link's provider to
        wherever the new chain lists it first: re-asking the breaker would
        see that probe as already in flight and skip past it, which is what
        ``_admitted_index`` exists to prevent. The primary always qualifies --
        only its model can change. When the provider is gone from the chain
        the selector resets to the primary the way ``sync_primary`` does;
        keeping the old numbers would point past the end of a shorter chain
        (``IndexError`` on the next ``resolve()``) or vouch for a provider
        the breaker was never asked about (#1616).
        """
        provider = previous[self._index].provider
        for index, cfg in enumerate(self._chain):
            if cfg.provider == provider:
                self._index = index
                if self._admitted_index is not None:
                    self._admitted_index = index
                return
        self.reset()

    def sync_primary(self, cfg: ProviderConfig) -> None:
        """Replace the primary provider config for future resolves and clones."""
        self._config.primary = cfg
        self._chain[0] = cfg
        self.reset()

    def reset(self) -> None:
        """Reset to primary provider and drop any held breaker admission."""
        self._index = 0
        self._admitted_index = None

    def clone(self) -> ModelSelector:
        """Return an independent copy for concurrent use.

        The clone starts at index 0 with its own chain list, so mutations
        (override_model, next_fallback) don't affect the original. The circuit
        breaker is deliberately *shared*: provider health is a property of the
        outage, not of one turn.
        """
        return ModelSelector(self._config, plugin=self._plugin, breaker=self._breaker)

    async def list_models(self) -> list[dict]:
        """Aggregate models from all configured providers in the chain."""
        models: list[dict] = []
        for cfg in self._chain:
            try:
                provider = _build_provider(cfg)
                provider_models = await provider.list_models()
                models.extend(m.model_dump() for m in provider_models)
            except Exception:
                continue
        return models

    @property
    def current_config(self) -> ProviderConfig:
        return self._chain[self._index]


def build_provider(
    provider: str,
    model: str,
    api_key: str = "",
    base_url: str = "",
    org_id: str = "",
    credential_provider: str = "",
) -> LLMProvider:
    """Convenience factory: build a single provider directly."""
    return _build_provider(
        ProviderConfig(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
            org_id=org_id,
            credential_provider=credential_provider,
        )
    )
