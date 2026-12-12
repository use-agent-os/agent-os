"""Which models a subscription CLI provider can run (``claude_cli`` / ``codex_cli``).

Every turn of a CLI provider runs ``--model <id>`` on the one CLI, so a model
named anywhere else -- an agent's ``model``, a session pin, a Pilot Router
tier -- has to be one that CLI takes. Model ids written for another provider
are common: an agent configured while the gateway ran on OpenRouter or Surplus
keeps ``anthropic/claude-haiku-5.5`` or ``gpt-6.2-sol`` after the switch.

A leaf module that imports nothing from ``agentos``: the gateway config (its
tier profiles), the turn runner, the router step and the provider selector
all read it.
"""

from __future__ import annotations

import re

CLAUDE_CLI = "claude_cli"
CODEX_CLI = "codex_cli"

#: Each CLI's own Pilot Router profile: tier -> the model it runs there.
#: ``gateway.config`` builds the ``claude_cli`` / ``codex_cli`` tier profiles
#: from this, and a tier left behind by a provider switch runs this model.
CLI_TIER_MODELS: dict[str, dict[str, str]] = {
    CLAUDE_CLI: {
        "c0": "haiku",
        "c1": "sonnet",
        "c2": "sonnet",
        "c3": "opus",
        "image_model": "sonnet",
    },
    CODEX_CLI: {
        "c0": "gpt-6-luna",
        "c1": "gpt-6.1-terra",
        "c2": "gpt-6.2-sol",
        "c3": "gpt-6.3-astra",
        "image_model": "gpt-6-luna",
    },
}

# Aliases Claude Code's ``--model`` resolves itself to the latest model.
_CLAUDE_ALIASES = frozenset(
    {"sonnet", "opus", "haiku", "fable", "default", "opusplan", "sonnet[1m]", "opus[1m]"}
)
# The vendor namespace aggregators put in front of a model id.
_VENDOR_PREFIXES = {CLAUDE_CLI: "anthropic/", CODEX_CLI: "openai/"}
# ``claude-haiku-5.5`` (catalog spelling) is ``claude-haiku-5-5`` to the API.
_DOTTED_VERSION = re.compile(r"(?<=\d)\.(?=\d)")
_CODEX_MODEL = re.compile(r"^(gpt-|o\d|codex-)")


def cli_model_for(provider_id: str, model: str) -> str | None:
    """*model* as the CLI's ``--model`` takes it, or ``None`` when it cannot run it.

    ``claude_cli`` runs its aliases (``sonnet``, ``opus``, ...) and ``claude-*``
    ids; ``anthropic/claude-opus-5.5`` becomes ``claude-opus-5-5``. ``codex_cli``
    runs OpenAI model ids (``gpt-*``, ``o<n>``, ``codex-*``), with any ``openai/``
    prefix dropped. Anything else -- another vendor's model, another
    aggregator's namespace -- is ``None``.
    """
    provider = str(provider_id or "").strip().lower()
    name = str(model or "").strip()
    prefix = _VENDOR_PREFIXES.get(provider)
    if not prefix or not name:
        return None
    if name.lower().startswith(prefix):
        name = name[len(prefix) :]
    if not name or "/" in name:
        return None
    lowered = name.lower()
    if provider == CLAUDE_CLI:
        if lowered in _CLAUDE_ALIASES:
            return lowered
        if lowered.startswith("claude-"):
            return _DOTTED_VERSION.sub("-", lowered)
        return None
    return name if _CODEX_MODEL.match(lowered) else None


def cli_tier_model(
    provider_id: str,
    *,
    tier_name: str,
    tier_provider: str,
    model: str,
    fallback_model: str = "",
) -> tuple[str, bool]:
    """The model a Pilot Router route runs on a CLI provider, and whether it was substituted.

    A route of this provider (or of none) keeps its model. A route of another
    provider keeps its model when the CLI can run it (a model pin, or
    ``anthropic/claude-opus-5.5`` on ``claude_cli``); otherwise -- tiers left
    behind by a provider switch -- the CLI's own profile model for the same
    tier runs, so c0 stays the fast tier and c3 the strongest. ``fallback_model``
    (``llm.model``) is the last resort.

    Returns ``(model, substituted)``; ``substituted`` is True when the route's
    model was replaced, not merely respelled.
    """
    provider = str(provider_id or "").strip().lower()
    owner = str(tier_provider or "").strip().lower()
    if not owner or owner == provider:
        return model, False
    runnable = cli_model_for(provider, model)
    if runnable:
        return runnable, False
    default = CLI_TIER_MODELS.get(provider, {}).get(tier_name)
    if default:
        return default, True
    return (fallback_model or model), bool(fallback_model)
