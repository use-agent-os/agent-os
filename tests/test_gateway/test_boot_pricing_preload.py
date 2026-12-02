"""Boot warms the price cache for every model the gateway prices on a turn.

The preload used to run only for ``llm.provider == "openrouter"`` with a key,
so every other provider paid for the price fetches on its first turn (#4158).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agentos.gateway.boot import _pricing_preload_models


def _config(*, provider: str, model: str | None, tiers: Any) -> Any:
    return SimpleNamespace(
        llm=SimpleNamespace(provider=provider, model=model),
        agentos_router=SimpleNamespace(tiers=tiers),
    )


def test_preload_covers_the_model_and_every_tier_for_any_provider() -> None:
    config = _config(
        provider="deepseek",
        model="deepseek-chat",
        tiers={
            "c0": {"model": "deepseek-chat"},
            "c1": {"provider": "openrouter", "model": "z-ai/glm-5.2"},
            "c2": {"provider": "opencap", "model": "claude-opus-5", "image_only": True},
            "c3": {"model": ""},
        },
    )

    assert _pricing_preload_models(config) == [
        ("deepseek-chat", "deepseek"),
        ("deepseek-chat", ""),
        ("z-ai/glm-5.2", "openrouter"),
        ("claude-opus-5", "opencap"),
    ]


def test_preload_tolerates_a_missing_router_and_model() -> None:
    config = SimpleNamespace(llm=SimpleNamespace(provider="ollama", model=None))

    assert _pricing_preload_models(config) == []
